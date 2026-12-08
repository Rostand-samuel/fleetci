#!/usr/bin/env python3
import argparse
import hmac
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [controller] %(levelname)s %(message)s")

STATE_PATH = os.environ.get("CTRL_STATE_PATH", "/var/lib/fleetci-ctrl/state.json")
EVENTS_LOG = os.environ.get("CTRL_EVENTS_LOG", "/var/log/fleetci-events.jsonl")
PROM_URL = os.environ.get("PROM_URL", "http://127.0.0.1:9090")
PORT = int(os.environ.get("CTRL_PORT", "9000"))
NODE_TOKENS_FILE = os.environ.get("CTRL_NODE_TOKENS_FILE", "")

STATE_LOCK = threading.Lock()


def load_node_tokens() -> dict:
    if not NODE_TOKENS_FILE or not os.path.exists(NODE_TOKENS_FILE):
        return {}
    with open(NODE_TOKENS_FILE, "r") as f:
        return json.load(f)


def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, "r") as f:
            return json.load(f)
    return {
        "stable": {"version": "", "image": "", "fault_mode": ""},
        "canary": {"version": "", "image": "", "fault_mode": ""},
        "fleet": {"version": "", "image": "", "fault_mode": ""},
    }


def save_state(state: dict) -> None:
    state_dir = os.path.dirname(STATE_PATH) or "."
    os.makedirs(state_dir, exist_ok=True)
    tmp_path = f"{STATE_PATH}.tmp.{os.getpid()}"
    with open(tmp_path, "w") as f:
        json.dump(state, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, STATE_PATH)


def log_event(event: dict) -> None:
    events_dir = os.path.dirname(EVENTS_LOG) or "."
    os.makedirs(events_dir, exist_ok=True)
    event["ts"] = time.time()
    with open(EVENTS_LOG, "a") as f:
        f.write(json.dumps(event) + "\n")


def prom_query(expr: str) -> float | None:
    url = f"{PROM_URL}/api/v1/query?query={urllib.parse.quote(expr)}"
    with urllib.request.urlopen(url, timeout=4) as r:
        data = json.loads(r.read().decode("utf-8"))
    res = data.get("data", {}).get("result", [])
    if not res:
        return None
    val = float(res[0]["value"][1])
    if val != val:
        return None
    return val


def check_canary_slo(p99_max: float, err_max: float, mem_max_bytes: float) -> tuple[bool, str]:
    err_rate = prom_query(
        'sum(rate(edge_http_requests_total{group="canary",status=~"5.."}[30s])) / '
        'clamp_min(sum(rate(edge_http_requests_total{group="canary"}[30s])), 0.001)'
    )
    if err_rate is not None and err_rate > err_max:
        return False, f"error_rate={err_rate:.3f} > {err_max}"

    p99 = prom_query(
        'histogram_quantile(0.99, sum(rate(edge_http_request_duration_seconds_bucket{group="canary"}[30s])) by (le))'
    )
    if p99 is not None and p99 > p99_max:
        return False, f"p99={p99:.3f}s > {p99_max}s"

    mem = prom_query('max(container_memory_working_set_bytes{group="canary",name=~"edge-app-.*"})')
    if mem is not None and mem > mem_max_bytes:
        return False, f"mem={mem / (1024*1024):.1f}MiB > {mem_max_bytes / (1024*1024):.1f}MiB"

    return True, "ok"


def wait_canary_version(version: str, timeout_s: int = 90) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        v = prom_query(f'fleetci_agent_info{{group="canary",version="{version}"}}')
        if v == 1.0:
            return True
        time.sleep(2)
    return False


def run_rollout(version: str, image: str, fault_mode: str, observe_s: int,
                p99_max: float, err_max: float, mem_mb: int, commit_ts: float | None) -> None:
    t_start = commit_ts or time.time()
    with STATE_LOCK:
        state = load_state()
        previous_stable = dict(state["stable"])
        target = {"version": version, "image": image, "fault_mode": fault_mode}
        state["canary"] = target
        save_state(state)

    logging.info("Phase 1: Deploying %s to CANARY", version)
    log_event({"event": "canary_start", "version": version, "fault_mode": fault_mode})

    if not wait_canary_version(version):
        logging.error("Canary failed to converge to %s, aborting", version)
        return

    logging.info("Phase 2: Observing CANARY for %ds (p99<=%.3fs, err<=%.2f, mem<=%dMiB)",
                 observe_s, p99_max, err_max, mem_mb)
    deadline = time.time() + observe_s
    while time.time() < deadline:
        ok, reason = check_canary_slo(p99_max, err_max, mem_mb * 1024 * 1024)
        if not ok:
            t_viol = time.time()
            logging.error("SLO VIOLATION on canary (%s) -> Triggering ROLLBACK to %s",
                          reason, previous_stable["version"])
            log_event({"event": "slo_violation", "version": version, "reason": reason})

            with STATE_LOCK:
                state = load_state()
                state["canary"] = previous_stable
                save_state(state)

            if previous_stable["version"]:
                wait_canary_version(previous_stable["version"], timeout_s=60)
            rollback_s = time.time() - t_viol
            logging.info("ROLLBACK complete in %.2fs", rollback_s)
            log_event({"event": "rollback_complete", "restored": previous_stable["version"], "rollback_seconds": rollback_s})
            return
        time.sleep(4)

    logging.info("Phase 3: Canary healthy -> Promoting %s to FLEET", version)
    with STATE_LOCK:
        state = load_state()
        state["fleet"] = target
        state["stable"] = target
        save_state(state)

    lead_time = time.time() - t_start
    logging.info("FLEET promotion complete (commit/start -> deploy = %.2fs)", lead_time)
    log_event({"event": "fleet_promoted", "version": version, "commit_to_deploy_seconds": lead_time})


class StateHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/state/"):
            group = self.path.split("/state/")[-1]
            tokens = load_node_tokens()
            if tokens:
                node_id = self.headers.get("X-Node-ID", "")
                node_token = self.headers.get("X-Node-Token", "")
                entry = tokens.get(node_id)
                expected_token = entry["token"] if isinstance(entry, dict) else entry
                expected_group = entry.get("group") if isinstance(entry, dict) else None
                if not expected_token or not hmac.compare_digest(node_token, expected_token):
                    logging.warning("Rejected unauthenticated state request from node=%r (%s)", node_id, self.client_address[0])
                    log_event({"event": "node_auth_failed", "node": node_id, "remote": self.client_address[0]})
                    self.send_response(401)
                    self.end_headers()
                    return
                if expected_group and expected_group != group:
                    logging.warning("Rejected unauthorized group=%s for node=%s", group, node_id)
                    log_event({"event": "node_group_forbidden", "node": node_id, "requested_group": group})
                    self.send_response(403)
                    self.end_headers()
                    return
            with STATE_LOCK:
                state = load_state()
            payload = state.get(group)
            if payload is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve")

    ro = sub.add_parser("rollout")
    ro.add_argument("--version", required=True)
    ro.add_argument("--image", required=True)
    ro.add_argument("--fault-mode", default="")
    ro.add_argument("--observe", type=int, default=45)
    ro.add_argument("--p99-max", type=float, default=0.15)
    ro.add_argument("--err-max", type=float, default=0.02)
    ro.add_argument("--mem-mb", type=int, default=80)
    ro.add_argument("--commit-ts", type=float, default=None)

    args = parser.parse_args()
    if args.cmd == "serve":
        logging.info("Control plane serving desired state on :%d", PORT)
        HTTPServer(("0.0.0.0", PORT), StateHandler).serve_forever()
    elif args.cmd == "rollout":
        run_rollout(args.version, args.image, args.fault_mode, args.observe,
                    args.p99_max, args.err_max, args.mem_mb, args.commit_ts)

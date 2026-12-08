#!/usr/bin/env python3
import json
import logging
import os
import platform
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [agent] %(levelname)s %(message)s")

CONTROL_URL = os.environ.get("CONTROL_URL", "http://192.168.56.10:9000")
NODE_GROUP = os.environ.get("NODE_GROUP", "fleet")  # "canary" or "fleet"
NODE_NAME = os.environ.get("NODE_NAME", platform.node())
COSIGN_PUB = os.environ.get("COSIGN_PUB", "/etc/fleetci/cosign.pub")
SECRET_PATH = os.environ.get("SECRET_PATH", "/etc/fleetci/secrets/api_key")
NODE_TOKEN_FILE = os.environ.get("NODE_TOKEN_FILE", "/etc/fleetci/secrets/node_token")
STATE_FILE = os.environ.get("STATE_FILE", "/var/lib/fleetci/current.json")
NGINX_UPSTREAM = os.environ.get("NGINX_UPSTREAM", "/etc/nginx/conf.d/edge-upstream.conf")
NET_IFACE = os.environ.get("NET_IFACE", "ens33")
DOCKER_PLATFORM = os.environ.get("DOCKER_PLATFORM", "")
POLL_SEC = int(os.environ.get("POLL_SEC", "5"))
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9105"))

METRICS = {
    "pull_bytes_total": 0,
    "reconcile_errors_total": 0,
    "signature_failures_total": 0,
    "rollbacks_or_updates_total": 0,
    "last_switch_downtime_seconds": 0.0,
    "last_pull_seconds": 0.0,
    "current_version": "none",
}
METRICS_LOCK = threading.Lock()


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def read_rx_bytes(iface: str) -> int:
    try:
        with open(f"/sys/class/net/{iface}/statistics/rx_bytes", "r") as f:
            return int(f.read().strip())
    except OSError:
        return 0


def load_local_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {"version": "", "image": "", "fault_mode": "", "port": 8082}


def save_local_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def load_node_token() -> str:
    env_tok = os.environ.get("NODE_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if NODE_TOKEN_FILE and os.path.exists(NODE_TOKEN_FILE):
        with open(NODE_TOKEN_FILE, "r") as f:
            return f.read().strip()
    return ""


def fetch_desired_state() -> dict:
    url = f"{CONTROL_URL}/state/{NODE_GROUP}"
    headers = {"X-Node-ID": NODE_NAME}
    token = load_node_token()
    if token:
        headers["X-Node-Token"] = token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=4) as resp:
        return json.loads(resp.read().decode("utf-8"))


def verify_signature(image: str) -> bool:
    res = run(["cosign", "verify", "--key", COSIGN_PUB, image], check=False)
    if res.returncode != 0:
        logging.error("Cosign verification failed for %s: %s", image, res.stderr.strip())
        return False
    return True


def wait_health(port: int, timeout_s: int = 15) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def reload_nginx(port: int) -> float:
    t0 = time.monotonic()
    conf = f"upstream edge_backend {{\n    server 127.0.0.1:{port};\n}}\n"
    with open(NGINX_UPSTREAM, "w") as f:
        f.write(conf)
    run(["nginx", "-s", "reload"])
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:80/healthz", timeout=1) as r:
                if r.status == 200:
                    return time.monotonic() - t0
        except Exception:
            time.sleep(0.02)
    return time.monotonic() - t0


def reconcile_once() -> None:
    desired = fetch_desired_state()
    if not desired.get("image"):
        return

    current = load_local_state()
    desired_key = (desired["version"], desired["image"], desired.get("fault_mode", ""))
    current_key = (current.get("version"), current.get("image"), current.get("fault_mode", ""))

    if desired_key == current_key:
        return

    logging.info("Drift detected: %s -> %s", current_key[0] or "none", desired["version"])

    if not verify_signature(desired["image"]):
        with METRICS_LOCK:
            METRICS["signature_failures_total"] += 1
        return

    platform_args = ["--platform", DOCKER_PLATFORM] if DOCKER_PLATFORM else []

    rx_before = read_rx_bytes(NET_IFACE)
    t_pull = time.monotonic()
    run(["docker", "pull", *platform_args, desired["image"]])
    pull_dur = time.monotonic() - t_pull
    rx_after = read_rx_bytes(NET_IFACE)
    pulled_bytes = max(0, rx_after - rx_before)

    old_port = current.get("port", 8082)
    new_port = 8081 if old_port == 8082 else 8082
    new_name = f"edge-app-{new_port}"
    old_name = f"edge-app-{old_port}"

    run(["docker", "rm", "-f", new_name], check=False)
    docker_cmd = [
        "docker", "run", "-d",
        *platform_args,
        "--name", new_name,
        "--restart", "unless-stopped",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=128m",
        "--cpus=0.5",
        "-p", f"127.0.0.1:{new_port}:8080",
        "-v", f"{SECRET_PATH}:/run/secrets/api_key:ro",
        "-e", "PORT=8080",
        "-e", "API_SECRET_FILE=/run/secrets/api_key",
        "-e", f"APP_VERSION={desired['version']}",
        "-e", f"FAULT_MODE={desired.get('fault_mode', '')}",
        "-e", f"FAULT_LATENCY_MS={desired.get('fault_latency_ms', 450)}",
        desired["image"],
    ]
    run(docker_cmd)

    if not wait_health(new_port):
        logging.error("New container failed healthcheck on port %d, keeping old slot", new_port)
        run(["docker", "rm", "-f", new_name], check=False)
        with METRICS_LOCK:
            METRICS["reconcile_errors_total"] += 1
        return

    downtime = reload_nginx(new_port)
    run(["docker", "rm", "-f", old_name], check=False)

    new_state = {
        "version": desired["version"],
        "image": desired["image"],
        "fault_mode": desired.get("fault_mode", ""),
        "port": new_port,
    }
    save_local_state(new_state)

    with METRICS_LOCK:
        METRICS["pull_bytes_total"] += pulled_bytes
        METRICS["rollbacks_or_updates_total"] += 1
        METRICS["last_switch_downtime_seconds"] = downtime
        METRICS["last_pull_seconds"] = pull_dur
        METRICS["current_version"] = desired["version"]

    logging.info(
        "Converged to %s on port %d (pull=%d bytes in %.2fs, switch=%.4fs)",
        desired["version"], new_port, pulled_bytes, pull_dur, downtime
    )


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_response(404)
            self.end_headers()
            return
        with METRICS_LOCK:
            body = "\n".join([
                f'fleetci_agent_pull_bytes_total{{node="{NODE_NAME}",group="{NODE_GROUP}"}} {METRICS["pull_bytes_total"]}',
                f'fleetci_agent_reconcile_errors_total{{node="{NODE_NAME}",group="{NODE_GROUP}"}} {METRICS["reconcile_errors_total"]}',
                f'fleetci_agent_signature_failures_total{{node="{NODE_NAME}",group="{NODE_GROUP}"}} {METRICS["signature_failures_total"]}',
                f'fleetci_agent_updates_total{{node="{NODE_NAME}",group="{NODE_GROUP}"}} {METRICS["rollbacks_or_updates_total"]}',
                f'fleetci_agent_switch_downtime_seconds{{node="{NODE_NAME}",group="{NODE_GROUP}"}} {METRICS["last_switch_downtime_seconds"]:.6f}',
                f'fleetci_agent_last_pull_seconds{{node="{NODE_NAME}",group="{NODE_GROUP}"}} {METRICS["last_pull_seconds"]:.4f}',
                f'fleetci_agent_info{{node="{NODE_NAME}",group="{NODE_GROUP}",version="{METRICS["current_version"]}"}} 1',
                "",
            ])
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    cur = load_local_state()
    if cur.get("version"):
        METRICS["current_version"] = cur["version"]
    srv = HTTPServer(("0.0.0.0", METRICS_PORT), MetricsHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    logging.info("Edge agent started (%s / %s), metrics on :%d", NODE_NAME, NODE_GROUP, METRICS_PORT)

    while True:
        try:
            reconcile_once()
        except Exception as e:
            logging.warning("Reconcile loop error (offline?): %s", e)
            with METRICS_LOCK:
                METRICS["reconcile_errors_total"] += 1
        time.sleep(POLL_SEC)

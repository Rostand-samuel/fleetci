#!/usr/bin/env python3
import argparse
import csv
import json
import math
import statistics
import sys


# Two-sided 95% Student-t critical values by degrees of freedom (n - 1)
T_CRIT_95 = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
}


def t_crit_95(n: int) -> float:
    if n <= 1:
        return 0.0
    df = n - 1
    if df in T_CRIT_95:
        return T_CRIT_95[df]
    return 1.96


def percentile(sorted_vals: list[float], p: float) -> float:
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def summarize_ci95(values: list[float]) -> tuple[float, float]:
    mean = statistics.mean(values)
    if len(values) <= 1:
        return mean, 0.0
    stdev = statistics.stdev(values)
    ci95 = t_crit_95(len(values)) * stdev / math.sqrt(len(values))
    return mean, ci95


def parse_k6_csv(path: str) -> dict | None:
    latencies: list[float] = []
    ok, total = 0, 0
    with open(path, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row["metric_name"] == "http_req_duration":
                latencies.append(float(row["metric_value"]))
            elif row["metric_name"] == "checks":
                total += 1
                if row["metric_value"] == "1":
                    ok += 1

    if not latencies:
        return None

    latencies.sort()
    n = len(latencies)
    mean = statistics.mean(latencies)
    stdev = statistics.stdev(latencies) if n > 1 else 0.0
    ci95 = 1.96 * stdev / math.sqrt(n) if n > 1 else 0.0
    return {
        "path": path,
        "count": n,
        "ok": ok,
        "total": total,
        "success_pct": 100.0 * ok / max(1, total),
        "mean": mean,
        "ci95": ci95,
        "p50": percentile(latencies, 0.50),
        "p95": percentile(latencies, 0.95),
        "p99": percentile(latencies, 0.99),
    }


def analyze_k6_files(paths: list[str]) -> None:
    runs = []
    for p in paths:
        res = parse_k6_csv(p)
        if res is None:
            print(f"[{p}] Aucun échantillon de latence trouvé.")
            continue
        runs.append(res)
        print(f"=== {p} (n={res['count']} requêtes) ===")
        print(f"Taux de succès : {res['success_pct']:.2f}% ({res['ok']}/{res['total']})")
        print(f"Moyenne ± IC95 : {res['mean']:.2f} ms ± {res['ci95']:.2f} ms")
        print(f"p50 / p95 / p99: {res['p50']:.2f} / {res['p95']:.2f} / {res['p99']:.2f} ms\n")

    if len(runs) > 1:
        print(f"=== Agrégat sur {len(runs)} exécutions (Moyenne ± IC95 Student-t) ===")
        for label, key, unit in [
            ("Taux de succès", "success_pct", "%"),
            ("p50", "p50", "ms"),
            ("p95", "p95", "ms"),
            ("p99", "p99", "ms"),
        ]:
            m, ci = summarize_ci95([r[key] for r in runs])
            print(f"{label:15s}: {m:.2f} ± {ci:.2f} {unit}")


def analyze_events(path: str) -> None:
    print("\n=== Événements Contrôleur ===")
    rollbacks = []
    lead_times = []
    with open(path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            ev = json.loads(line)
            print(ev)
            if ev.get("event") == "rollback_complete" and "rollback_seconds" in ev:
                rollbacks.append(float(ev["rollback_seconds"]))
            elif ev.get("event") == "fleet_promoted" and "commit_to_deploy_seconds" in ev:
                lead_times.append(float(ev["commit_to_deploy_seconds"]))

    if rollbacks:
        m, ci = summarize_ci95(rollbacks)
        print(f"Temps de rollback moyen (n={len(rollbacks)}) : {m:.2f} ± {ci:.2f} s")
    if lead_times:
        m, ci = summarize_ci95(lead_times)
        print(f"commit -> déploiement moyen (n={len(lead_times)}) : {m:.2f} ± {ci:.2f} s")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Analyse des résultats bruts k6 (1 ou plusieurs runs) et événements FleetCI."
    )
    parser.add_argument("inputs", nargs="+", help="Fichier(s) CSV k6 (et optionnellement un .jsonl en dernier)")
    parser.add_argument("--events", help="Chemin vers fleetci-events.jsonl")
    args = parser.parse_args()

    csv_files = []
    events_path = args.events
    for item in args.inputs:
        if item.endswith(".jsonl") and events_path is None:
            events_path = item
        else:
            csv_files.append(item)

    if not csv_files:
        parser.error("Au moins un fichier CSV k6 est requis.")

    analyze_k6_files(csv_files)
    if events_path:
        analyze_events(events_path)


if __name__ == "__main__":
    main()

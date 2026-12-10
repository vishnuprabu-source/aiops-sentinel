import csv
import os
import subprocess
import time
import requests

PROMETHEUS_URL = "http://localhost:9090/api/v1/query"
OUTPUT_CSV = "ml/data/server_metrics.csv"

# The 7 server vital signs our AI model will watch
QUERIES = {
    "cpu_usage_pct": '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[20s])) * 100)',
    "mem_used_mb": "(node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes) / 1024 / 1024",
    "mem_used_pct": "100 * (1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))",
    "mem_delta_20s_mb": "(node_memory_MemAvailable_bytes offset 20s - node_memory_MemAvailable_bytes) / 1024 / 1024",
    "disk_write_kbps": "sum(rate(node_disk_written_bytes_total[20s])) / 1024",
    "disk_writes_iops": "sum(rate(node_disk_writes_completed_total[20s]))",
    "load_1m": "node_load1",
}

LABELS = {
    "normal": 0,
    "memory_leak": 1,
    "ransomware": 2,
}


def query_prometheus(promql: str) -> float:
    """Fetches a single live numeric value from Prometheus."""
    resp = requests.get(PROMETHEUS_URL, params={"query": promql}, timeout=5)
    resp.raise_for_status()
    results = resp.json()["data"]["result"]
    if not results:
        return 0.0
    return round(float(results[0]["value"][1]), 4)


def collect_snapshot(label_id: int, mode_name: str) -> dict:
    row = {"timestamp": int(time.time())}
    for feature_name, promql in QUERIES.items():
        row[feature_name] = query_prometheus(promql)
    row["label"] = label_id
    row["mode"] = mode_name
    return row


def run_phase(mode: str, duration: int, warmup: int, rows: list):
    """Runs one chaos mode inside target-server while recording Prometheus metrics."""
    print(f"\n>>> Starting phase: {mode.upper()} ({duration}s)...")
    cmd = [
        "docker", "exec", "target-server",
        "python", "/chaos/simulator.py",
        "--mode", mode,
        "--duration", str(duration),
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    # Wait a few seconds so Prometheus's 5s scrape catches the active behavior
    if warmup > 0:
        time.sleep(warmup)

    sample_time = duration - warmup
    end_time = time.time() + sample_time
    collected = 0

    while time.time() < end_time:
        snap = collect_snapshot(LABELS[mode], mode)
        rows.append(snap)
        collected += 1
        print(
            f"  [{mode:11s}] CPU={snap['cpu_usage_pct']:5.1f}% | "
            f"RAM={snap['mem_used_mb']:7.1f}MB (Δ{snap['mem_delta_20s_mb']:+6.1f}) | "
            f"DiskWrite={snap['disk_write_kbps']:8.1f} KB/s"
        )
        time.sleep(2)

    proc.wait()
    print(f"<<< Finished {mode.upper()}: recorded {collected} samples.")


def cleanup_vault():
    subprocess.run(
        ["docker", "exec", "target-server", "python", "/chaos/simulator.py", "--mode", "cleanup"],
        stdout=subprocess.DEVNULL,
        check=False,
    )


def main():
    # Quick health check before starting
    try:
        query_prometheus("up")
    except Exception as e:
        print(f"ERROR: Could not reach Prometheus at {PROMETHEUS_URL}. Are containers running? ({e})")
        return

    rows = []
    rounds = 2

    for r in range(1, rounds + 1):
        print(f"\n================ ROUND {r} OF {rounds} ================")
        run_phase("normal", duration=36, warmup=2, rows=rows)

        run_phase("memory_leak", duration=36, warmup=6, rows=rows)
        print("  [cooldown] Letting server RAM settle for 15s...")
        time.sleep(15)

        run_phase("ransomware", duration=36, warmup=6, rows=rows)
        cleanup_vault()
        print("  [cooldown] Letting disk I/O settle for 15s...")
        time.sleep(15)

    os.makedirs(os.path.dirname(OUTPUT_CSV), exist_ok=True)
    fieldnames = ["timestamp"] + list(QUERIES.keys()) + ["label", "mode"]
    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nDONE! Saved {len(rows)} labeled rows to {OUTPUT_CSV}.")


if __name__ == "__main__":
    main()
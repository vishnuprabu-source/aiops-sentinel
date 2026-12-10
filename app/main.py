import asyncio
import json
import os
import subprocess
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pandas as pd
import requests
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest
from xgboost import XGBClassifier

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090/api/v1/query")
MODEL_PATH = os.getenv("MODEL_PATH", "ml/models/anomaly_model.json")
META_PATH = os.getenv("META_PATH", "ml/models/metadata.json")
TARGET_CONTAINER = os.getenv("TARGET_CONTAINER", "target-server")

SCAN_INTERVAL_SEC = 5
CONFIDENCE_THRESHOLD = 0.70
CONSECUTIVE_HITS_REQUIRED = 2
HEAL_COOLDOWN_SEC = 45

QUERIES = {
    "cpu_usage_pct": '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[20s])) * 100)',
    "mem_used_mb": "(node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes) / 1024 / 1024",
    "mem_used_pct": "100 * (1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))",
    "mem_delta_20s_mb": "(node_memory_MemAvailable_bytes offset 20s - node_memory_MemAvailable_bytes) / 1024 / 1024",
    "disk_write_kbps": "sum(rate(node_disk_written_bytes_total[20s])) / 1024",
    "disk_writes_iops": "sum(rate(node_disk_writes_completed_total[20s]))",
    "load_1m": "node_load1",
}

# Prometheus metrics exported by our AI Watchdog (used by Grafana in Step 6)
AI_STATE_GAUGE = Gauge("aiops_predicted_state", "0=normal, 1=memory_leak, 2=ransomware")
AI_CONFIDENCE_GAUGE = Gauge("aiops_prediction_confidence", "Model confidence (0 to 1)")
AI_HEALS_COUNTER = Counter("aiops_auto_heals_total", "Total automated healing actions", ["action"])

# Load trained XGBoost model and metadata
with open(META_PATH, "r", encoding="utf-8") as f:
    META = json.load(f)

FEATURES = META["features"]
LABEL_NAMES = {int(k): v for k, v in META["label_names"].items()}

MODEL = XGBClassifier()
MODEL.load_model(MODEL_PATH)

# In-memory live state
STATE = {
    "auto_heal_enabled": True,
    "latest_scan": None,
    "target_status": "unknown",
    "consecutive_anomalies": 0,
    "last_anomaly_label": None,
    "last_heal_ts": 0.0,
    "incidents": deque(maxlen=20),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S UTC")


def query_prometheus(promql: str) -> float:
    resp = requests.get(PROMETHEUS_URL, params={"query": promql}, timeout=5)
    resp.raise_for_status()
    results = resp.json()["data"]["result"]
    if not results:
        return 0.0
    return round(float(results[0]["value"][1]), 4)


def get_container_status(container_name: str) -> str:
    res = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Status}}", container_name],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 else "unknown"


def heal_target(anomaly_type: str, confidence: float) -> str:
    """Executes automated remediation on target-server."""
    status = get_container_status(TARGET_CONTAINER)
    if status in ("paused", "exited"):
        return f"Skipped: {TARGET_CONTAINER} is already {status}."

    if anomaly_type == "memory_leak":
        res = subprocess.run(
            ["docker", "restart", TARGET_CONTAINER],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        action = "restart_container"
        msg = (
            f"AUTO-HEAL: Restarted {TARGET_CONTAINER} to clear memory leak ({confidence*100:.1f}% conf)"
            if res.returncode == 0
            else f"Restart failed: {res.stderr.strip()}"
        )
    elif anomaly_type == "ransomware":
        # Try pausing first (freezes process in place); fall back to stop if cgroup freezer unavailable
        res = subprocess.run(
            ["docker", "pause", TARGET_CONTAINER],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode == 0:
            action = "quarantine_pause"
            msg = f"AUTO-CONTAIN: Quarantined (paused) {TARGET_CONTAINER} on ransomware spike ({confidence*100:.1f}% conf)"
        else:
            stop_res = subprocess.run(
                ["docker", "stop", TARGET_CONTAINER],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            action = "quarantine_stop"
            msg = (
                f"AUTO-CONTAIN: Stopped {TARGET_CONTAINER} to halt ransomware ({confidence*100:.1f}% conf)"
                if stop_res.returncode == 0
                else f"Quarantine failed: {stop_res.stderr.strip()}"
            )
    else:
        return "No action needed."

    AI_HEALS_COUNTER.labels(action=action).inc()
    STATE["last_heal_ts"] = time.time()
    STATE["incidents"].appendleft({"time": utc_now(), "type": anomaly_type, "action": msg})
    print(f"[{utc_now()}] {msg}")
    return msg


def run_single_scan() -> dict:
    metrics = {name: query_prometheus(q) for name, q in QUERIES.items()}
    X_live = pd.DataFrame([[metrics[f] for f in FEATURES]], columns=FEATURES)

    probs = MODEL.predict_proba(X_live)[0]
    pred_id = int(probs.argmax())
    pred_label = LABEL_NAMES[pred_id]
    confidence = round(float(probs[pred_id]), 4)

    AI_STATE_GAUGE.set(pred_id)
    AI_CONFIDENCE_GAUGE.set(confidence)

    target_status = get_container_status(TARGET_CONTAINER)
    STATE["target_status"] = target_status

    action_taken = None
    if pred_label != "normal" and confidence >= CONFIDENCE_THRESHOLD:
        if STATE["last_anomaly_label"] == pred_label:
            STATE["consecutive_anomalies"] += 1
        else:
            STATE["last_anomaly_label"] = pred_label
            STATE["consecutive_anomalies"] = 1

        in_cooldown = (time.time() - STATE["last_heal_ts"]) < HEAL_COOLDOWN_SEC
        if (
            STATE["auto_heal_enabled"]
            and STATE["consecutive_anomalies"] >= CONSECUTIVE_HITS_REQUIRED
            and not in_cooldown
            and target_status == "running"
        ):
            action_taken = heal_target(pred_label, confidence)
            STATE["consecutive_anomalies"] = 0
            STATE["target_status"] = get_container_status(TARGET_CONTAINER)
    else:
        STATE["consecutive_anomalies"] = 0
        STATE["last_anomaly_label"] = None

    scan_result = {
        "time": utc_now(),
        "prediction": pred_label,
        "confidence": confidence,
        "probabilities": {LABEL_NAMES[i]: round(float(p), 4) for i, p in enumerate(probs)},
        "metrics": metrics,
        "target_status": STATE["target_status"],
        "consecutive_anomalies": STATE["consecutive_anomalies"],
        "action_taken": action_taken,
    }
    STATE["latest_scan"] = scan_result
    return scan_result


async def watchdog_loop():
    while True:
        try:
            await asyncio.to_thread(run_single_scan)
        except Exception as e:
            print(f"[{utc_now()}] Watchdog scan error: {e}")
        await asyncio.sleep(SCAN_INTERVAL_SEC)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(watchdog_loop())
    yield
    task.cancel()


app = FastAPI(title="AIOps Sentinel Watchdog", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model_accuracy": META.get("test_accuracy"),
        "target_container": TARGET_CONTAINER,
        "target_status": STATE["target_status"],
        "auto_heal_enabled": STATE["auto_heal_enabled"],
    }


@app.get("/status")
def get_status():
    return {
        "auto_heal_enabled": STATE["auto_heal_enabled"],
        "target_status": STATE["target_status"],
        "latest_scan": STATE["latest_scan"],
        "incidents": list(STATE["incidents"]),
    }


@app.post("/scan")
async def manual_scan():
    return await asyncio.to_thread(run_single_scan)


@app.post("/toggle-autoheal")
def toggle_autoheal():
    STATE["auto_heal_enabled"] = not STATE["auto_heal_enabled"]
    return {"auto_heal_enabled": STATE["auto_heal_enabled"]}


@app.post("/recover")
async def recover_target():
    """Unpauses/starts target-server after quarantine and cleans /data/vault."""
    def _recover():
        status = get_container_status(TARGET_CONTAINER)
        if status == "paused":
            subprocess.run(["docker", "unpause", TARGET_CONTAINER], check=False)
        elif status != "running":
            subprocess.run(["docker", "start", TARGET_CONTAINER], check=False)
        subprocess.run(
            ["docker", "exec", TARGET_CONTAINER, "python", "/chaos/simulator.py", "--mode", "cleanup"],
            check=False,
        )
        STATE["consecutive_anomalies"] = 0
        STATE["target_status"] = get_container_status(TARGET_CONTAINER)
        msg = f"MANUAL RECOVERY: Restored {TARGET_CONTAINER} and cleaned /data/vault."
        STATE["incidents"].appendleft({"time": utc_now(), "type": "recovery", "action": msg})
        return {"status": STATE["target_status"], "message": msg}

    return await asyncio.to_thread(_recover)


@app.get("/metrics")
def prometheus_metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return """
    <!DOCTYPE html>
    <html>
    <head>
      <title>AIOps Sentinel — Live Watchdog</title>
      <style>
        body { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }
        .wrap { max-width: 900px; margin: 0 auto; }
        h1 { margin: 0 0 6px; font-size: 26px; }
        .sub { color: #94a3b8; margin-bottom: 20px; }
        .card { background: #1e293b; border-radius: 12px; padding: 20px; margin-bottom: 16px; border: 1px solid #334155; }
        .row { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
        .metric { background: #0f172a; padding: 14px; border-radius: 8px; }
        .label { font-size: 12px; color: #94a3b8; text-transform: uppercase; }
        .val { font-size: 22px; font-weight: 700; margin-top: 4px; }
        .badge { display: inline-block; padding: 6px 14px; border-radius: 999px; font-weight: 700; text-transform: uppercase; }
        .normal { background: #14532d; color: #86efac; }
        .memory_leak { background: #78350f; color: #fde68a; }
        .ransomware { background: #7f1d1d; color: #fca5a5; }
        button { background: #3b82f6; color: white; border: none; padding: 10px 16px; border-radius: 8px; cursor: pointer; font-weight: 600; margin-right: 8px; }
        button.warn { background: #10b981; }
        .inc { padding: 8px 0; border-bottom: 1px solid #334155; font-size: 14px; }
        a { color: #60a5fa; }
      </style>
    </head>
    <body>
      <div class="wrap">
        <h1>AIOps Sentinel — Real-Time Server Watchdog</h1>
        <div class="sub">Live XGBoost Anomaly Detection + Automated Container Self-Healing &bull; <a href="/docs" target="_blank">Swagger API Docs</a></div>

        <div class="card">
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px;">
            <div>
              <span class="label">AI Status</span><br/>
              <span id="pred" class="badge normal">LOADING...</span>
              <span id="conf" style="margin-left:10px; color:#cbd5e1;"></span>
            </div>
            <div>
              <span class="label">Target Container:</span> <strong id="tstatus">-</strong> &nbsp;|&nbsp;
              <span class="label">Auto-Heal:</span> <strong id="aheal">-</strong>
            </div>
          </div>
          <div style="margin-top:16px;">
            <button onclick="toggleHeal()">Toggle Auto-Heal</button>
            <button class="warn" onclick="recover()">Unpause / Recover Server</button>
          </div>
        </div>

        <div class="card">
          <div class="row">
            <div class="metric"><div class="label">CPU Usage</div><div class="val" id="cpu">-</div></div>
            <div class="metric"><div class="label">RAM Used</div><div class="val" id="ram">-</div></div>
            <div class="metric"><div class="label">Disk Write IOPS</div><div class="val" id="iops">-</div></div>
            <div class="metric"><div class="label">Disk Write Speed</div><div class="val" id="kbps">-</div></div>
          </div>
        </div>

        <div class="card">
          <div class="label" style="margin-bottom:10px;">Incident &amp; Auto-Heal Log</div>
          <div id="logs">No incidents recorded yet.</div>
        </div>
      </div>

      <script>
        async function refresh() {
          const res = await fetch('/status');
          const data = await res.json();
          document.getElementById('tstatus').innerText = data.target_status.toUpperCase();
          document.getElementById('aheal').innerText = data.auto_heal_enabled ? 'ON' : 'OFF';

          if (data.latest_scan) {
            const s = data.latest_scan;
            const badge = document.getElementById('pred');
            badge.innerText = s.prediction.replace('_', ' ');
            badge.className = 'badge ' + s.prediction;
            document.getElementById('conf').innerText = (s.confidence * 100).toFixed(1) + '% confidence (updated ' + s.time + ')';

            document.getElementById('cpu').innerText = s.metrics.cpu_usage_pct.toFixed(1) + '%';
            document.getElementById('ram').innerText = s.metrics.mem_used_mb.toFixed(0) + ' MB';
            document.getElementById('iops').innerText = s.metrics.disk_writes_iops.toFixed(1) + ' /s';
            document.getElementById('kbps').innerText = s.metrics.disk_write_kbps.toFixed(0) + ' KB/s';
          }

          const logs = document.getElementById('logs');
          if (data.incidents.length === 0) {
            logs.innerHTML = 'No incidents recorded yet. System healthy.';
          } else {
            logs.innerHTML = data.incidents.map(i => `<div class="inc"><strong>[${i.time}]</strong> ${i.action}</div>`).join('');
          }
        }
        async function toggleHeal() { await fetch('/toggle-autoheal', {method:'POST'}); refresh(); }
        async function recover() { await fetch('/recover', {method:'POST'}); refresh(); }
        refresh();
        setInterval(refresh, 3000);
      </script>
    </body>
    </html>
    """
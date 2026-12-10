# AIOps Sentinel — Real-Time Server Anomaly Detector & Self-Healing Engine

An end-to-end **AIOps & Cloud Observability** system that monitors Linux server telemetry in real time, detects **memory leaks** and **ransomware disk-encryption spikes** using **XGBoost**, and executes automated container remediation via **FastAPI** and **Docker**.

## Architecture

```text
Target Linux Container (Chaos Simulator)
        |
        v  (/proc & /sys read-only)
  Node Exporter (:9100) --> Prometheus (:9090) --> Grafana (:3000)
                                  |                      ^
                                  v  (PromQL every 5s)   | (/metrics)
                        FastAPI AI Watchdog (:8000) -----+
                       (XGBoost Classifier + Auto-Heal)
                                  |
           +----------------------+----------------------+
           v                                             v
    Memory Leak Detected                        Ransomware Spike Detected
  > docker restart target-server              > docker pause target-server
```

## Tech Stack
* **Infrastructure & Monitoring:** Docker, Docker Compose, Node Exporter, Prometheus (PromQL), Grafana
* **Machine Learning:** Python, Pandas, Scikit-Learn, XGBoost (Multi-class Classifier)
* **Backend & Automation:** FastAPI, Uvicorn, Prometheus Client, Automated Docker Remediation

## Key Engineering Highlights
* **Real-Time Telemetry Pipeline:** Scrapes live host CPU, memory delta, disk write IOPS, disk throughput, and system load every 5 seconds.
* **Solved Production Baseline Drift:** Initially observed false-positive memory-leak restarts when the FastAPI service increased baseline host RAM. Refactored features from absolute memory (`mem_used_mb`) to rate-of-change (`mem_delta_20s_mb`), eliminating false restart loops.
* **Anti-Flapping Safeguards:** Requires 2 consecutive anomaly predictions above 70% confidence with a 45-second cooldown before executing automated container actions.
* **Differentiated Remediation Playbooks:** Automatically restarts containers on memory leaks to restore uptime, and quarantines (`docker pause`) containers on ransomware disk spikes to halt file encryption.

## Quick Start
1. **Launch the monitoring stack & target server:**
   ```bash
   docker compose up -d
   ```
2. **Install Python dependencies:**
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. **Collect live metrics & train the XGBoost model:**
   ```bash
   python ml/collect_data.py
   python ml/train_model.py
   ```
4. **Start the AI Watchdog dashboard (Port 8000):**
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
5. **Trigger a live chaos test:**
   ```bash
   docker exec target-server python /chaos/simulator.py --mode ransomware --duration 40
   ```

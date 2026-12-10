# AIOps Sentinel — Real-Time Server Anomaly Detector & Self-Healing Engine

An end-to-end **AIOps & Cloud Observability** system that monitors Linux server telemetry in real time, detects **memory leaks** and **ransomware disk-encryption spikes** using **XGBoost**, and executes automated container remediation via **FastAPI** and **Docker**.

## Architecture
```text
Target Linux Container (Chaos Simulator)
        │
        ▼  (/proc & /sys read-only)
  Node Exporter (:9100) ──▶ Prometheus (:9090) ──▶ Grafana (:3000)
                                  │                      ▲
                                  ▼  (PromQL every 5s)   │ (/metrics)
                        FastAPI AI Watchdog (:8000) ─────┘
                       (XGBoost Classifier + Auto-Heal)
                                  │
           ┌──────────────────────┴──────────────────────┐
           ▼                                             ▼
    Memory Leak Detected                        Ransomware Spike Detected
  ▶ docker restart target-server              ▶ docker pause target-server
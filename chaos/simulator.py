import argparse
import hashlib
import os
import shutil
import time

VAULT_DIR = "/data/vault"


def ensure_vault():
    os.makedirs(VAULT_DIR, exist_ok=True)


def run_normal(duration: int):
    """Simulates calm, everyday server activity."""
    ensure_vault()
    print(f"[NORMAL] Running healthy baseline traffic for {duration}s...")
    log_path = os.path.join(VAULT_DIR, "app.log")
    end_time = time.time() + duration
    tick = 0

    while time.time() < end_time:
        tick += 1
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"tick={tick} status=200 ok\n")
        time.sleep(2)

    print("[NORMAL] Completed baseline run.")


def run_memory_leak(duration: int):
    """Simulates a buggy process steadily leaking RAM up to ~330 MB."""
    print(f"[MEMORY LEAK] Starting controlled RAM leak for {duration}s...")
    leaked_chunks = []
    chunk_mb = 15
    max_chunks = 22  # 22 x 15 MB = 330 MB (safely under 512 MB limit)
    end_time = time.time() + duration

    while time.time() < end_time:
        if len(leaked_chunks) < max_chunks:
            # Non-zero bytes force Linux to allocate real physical RAM immediately
            chunk = bytearray(b"X" * (chunk_mb * 1024 * 1024))
            leaked_chunks.append(chunk)
            print(f"[MEMORY LEAK] Allocated {len(leaked_chunks) * chunk_mb} MB")
        else:
            # Light CPU pressure while holding leaked memory
            _ = hashlib.sha256(b"memory-pressure" * 1000).hexdigest()
        time.sleep(1.5)

    leaked_chunks.clear()
    print("[MEMORY LEAK] Released memory and finished simulation.")


def run_ransomware(duration: int):
    """Simulates ransomware: rapid file encryption, forced disk writes, and renaming."""
    ensure_vault()
    print(f"[RANSOMWARE] Starting SAFE encryption spike in {VAULT_DIR} for {duration}s...")
    end_time = time.time() + duration
    wave = 0
    total_files = 0
    payload = os.urandom(512 * 1024)  # 512 KB dummy file block

    while time.time() < end_time:
        wave += 1
        for i in range(40):
            if time.time() >= end_time:
                break

            original = os.path.join(VAULT_DIR, f"doc_{i}.txt")
            locked = os.path.join(VAULT_DIR, f"doc_{i}.locked")

            # 1. Simulate heavy encryption math (CPU spike)
            key_hash = hashlib.sha256(f"wave-{wave}-file-{i}".encode()).digest()
            encrypted = bytes(b ^ key_hash[idx % len(key_hash)] for idx, b in enumerate(payload[:4096])) + payload[4096:]

            # 2. Force immediate write to disk (Disk I/O spike)
            with open(original, "wb") as f:
                f.write(encrypted)
                f.flush()
                os.fsync(f.fileno())

            # 3. Rename file like real ransomware
            os.replace(original, locked)
            total_files += 1

        print(f"[RANSOMWARE] Wave {wave} done ({total_files} files encrypted so far)")

    print(f"[RANSOMWARE] Finished. Total dummy files encrypted: {total_files}")


def run_cleanup():
    """Deletes all dummy files in /data/vault to free disk space."""
    if os.path.exists(VAULT_DIR):
        shutil.rmtree(VAULT_DIR)
    os.makedirs(VAULT_DIR, exist_ok=True)
    print("[CLEANUP] Cleared /data/vault.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Safe AIOps Chaos Simulator")
    parser.add_argument(
        "--mode",
        choices=["normal", "memory_leak", "ransomware", "cleanup"],
        required=True,
    )
    parser.add_argument("--duration", type=int, default=30, help="Duration in seconds")
    args = parser.parse_args()

    if args.mode == "normal":
        run_normal(args.duration)
    elif args.mode == "memory_leak":
        run_memory_leak(args.duration)
    elif args.mode == "ransomware":
        run_ransomware(args.duration)
    elif args.mode == "cleanup":
        run_cleanup()
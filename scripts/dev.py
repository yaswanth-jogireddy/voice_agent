"""Cross-platform launcher (Windows has no `make`):

    python scripts/dev.py            # API (:8000) + LiveKit worker + web UI (:5173)
    python scripts/dev.py api worker # any subset
    python scripts/dev.py --demo     # demo mode: only Studio + Traces (no prompt, tools, evals)
    python scripts/dev.py --dev      # dev mode (the default; overrides APP_MODE in .env)

Streams every process's output with a coloured prefix; Ctrl+C stops them all.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
NPM = shutil.which("npm") or "npm"

PROCS = {
    "api": ([PY, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", "8000", "--log-level", "warning"], ROOT),
    "worker": ([PY, "-m", "voice.agent_worker", "dev"], ROOT),
    "web": ([NPM, "run", "dev"], ROOT / "web"),
}
COLORS = {"api": "\033[36m", "worker": "\033[35m", "web": "\033[32m"}


def pump(name: str, proc: subprocess.Popen) -> None:
    assert proc.stdout is not None
    for raw in iter(proc.stdout.readline, b""):
        line = raw.decode("utf-8", errors="replace").rstrip()
        print(f"{COLORS[name]}[{name:>6}]\033[0m {line}", flush=True)


def main() -> int:
    names = [a for a in sys.argv[1:] if a in PROCS] or list(PROCS)
    if not (ROOT / ".env").exists():
        print("⚠  .env not found — copy .env.example to .env and fill in your keys.")
    if "web" in names and not (ROOT / "web" / "node_modules").exists():
        print("Installing web dependencies (npm install)…")
        subprocess.run([NPM, "install"], cwd=ROOT / "web", check=True, shell=os.name == "nt")
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "FORCE_COLOR": "1"}
    if "--demo" in sys.argv[1:]:
        env["APP_MODE"] = "demo"
    elif "--dev" in sys.argv[1:]:
        env["APP_MODE"] = "dev"
    procs: dict[str, subprocess.Popen] = {}
    for name in names:
        cmd, cwd = PROCS[name]
        procs[name] = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=(os.name == "nt" and name == "web"),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        threading.Thread(target=pump, args=(name, procs[name]), daemon=True).start()
    mode = env.get("APP_MODE") or "dev (APP_MODE in .env if set)"
    print(f"Started: {', '.join(names)}  ·  mode {mode}  →  UI http://localhost:5173   API http://localhost:8000/docs   (Ctrl+C to stop)")
    try:
        while all(p.poll() is None for p in procs.values()):
            time.sleep(0.5)
        dead = [n for n, p in procs.items() if p.poll() is not None]
        print(f"Process exited: {', '.join(dead)} — stopping the rest.")
    except KeyboardInterrupt:
        pass
    finally:
        for name, p in procs.items():
            if p.poll() is None:
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
                    else:
                        p.send_signal(signal.SIGINT)
                except Exception:
                    p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())

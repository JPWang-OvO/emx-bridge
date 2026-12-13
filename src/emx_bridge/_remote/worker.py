"""Detached Linux job supervisor. Invoked as a file, without a remote package install."""

from __future__ import annotations

import json
import fcntl
import os
import signal
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).absolute().parent
TERMINAL = {"completed", "failed", "cancelled"}


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def write_json(name, value):
    path = ROOT / name
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def status():
    state = read_json("state.json")
    pid_file = ROOT / "supervisor.pid"
    if state["status"] not in TERMINAL and pid_file.exists():
        pid = int(pid_file.read_text())
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            command = []
        if str(ROOT / "worker.py").encode() not in command:
            # Keep this an observation: a query never overwrites the supervisor's state.
            state = {**state, "status": "failed", "error": "Job supervisor is no longer running",
                     "observed_at": now(), "exit_code": None}
    return state


def launch():
    with (ROOT / "launch.lock").open("x") as lock:
        lock.write(now())
    state = read_json("state.json")
    state["submitted_at"] = now()
    write_json("state.json", state)
    with (ROOT / "supervisor.log").open("ab") as log:
        child = subprocess.Popen([sys.executable, str(ROOT / "worker.py"), "run"], cwd=ROOT,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 start_new_session=True, close_fds=True)
    (ROOT / "supervisor.pid").write_text(str(child.pid))
    return {"run_id": read_json("state.json")["run_id"], "run_dir": str(ROOT), "status": "submitted"}


def run():
    state = read_json("state.json")
    started = time.monotonic()
    child = None
    cancelled = False
    try:
        state.update(status="running", started_at=now(), supervisor_pid=os.getpid())
        write_json("state.json", state)
        with (ROOT / "transcript.log").open("wb") as log:
            child = subprocess.Popen(["bash", str(ROOT / "run.sh")], cwd=ROOT, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=log, start_new_session=True)
            state["process_group"] = child.pid
            write_json("state.json", state)
            while child.poll() is None:
                if (ROOT / "cancel.request").exists():
                    cancelled = True
                    os.killpg(child.pid, signal.SIGTERM)
                    # Retain the group leader's PID until the entire group has
                    # received termination. A child may outlive its parent.
                    time.sleep(5)
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                    break
                time.sleep(0.25)
            state.update(status="cancelled" if cancelled else "completed" if child.returncode == 0 else "failed",
                         exit_code=child.returncode)
    except Exception as exc:
        if child is not None and child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        state.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                     exit_code=child.returncode if child else None)
        traceback.print_exc()
    finally:
        state.update(finished_at=now(), elapsed_seconds=time.monotonic() - started)
        write_json("state.json", state)


def cancel():
    state = status()
    if state["status"] not in TERMINAL:
        (ROOT / "cancel.request").touch()
        state["cancel_requested"] = True
    return state


def report(offset, limit):
    state = status()
    if state["status"] not in TERMINAL:
        return {"run": state, "available": False, "transcript": str(ROOT / "transcript.log")}
    from report_parser import build_report
    with (ROOT / "report.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (ROOT / "report.json").exists():
            summary = build_report(ROOT, read_json("request.json"), state)
            write_json("report.json", summary)
    summary = read_json("report.json")
    if (ROOT / "submission_timings.json").exists():
        summary["timings"].update(read_json("submission_timings.json"))
    if (ROOT / "verification.json").exists():
        verification = read_json("verification.json")
        summary["replay"] = verification
        summary["accuracy"] = verification["accuracy"]
    items = []
    diagnostics = ROOT / "diagnostics.jsonl"
    if diagnostics.exists():
        with diagnostics.open(encoding="utf-8") as stream:
            for index, line in enumerate(stream):
                if index >= offset + limit:
                    break
                if index >= offset:
                    items.append(json.loads(line))
    total = summary["diagnostic_count"]
    return {"run": state, "available": True, **summary,
            "diagnostics": {"offset": offset, "limit": limit, "total": total,
                            "has_more": offset + len(items) < total, "items": items}}


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "run":
        run()
    else:
        result = {"launch": launch, "status": status, "cancel": cancel}.get(action)
        value = result() if result else report(int(sys.argv[2]), int(sys.argv[3]))
        print(json.dumps(value, ensure_ascii=False, allow_nan=False))

"""Detached remote EMX and ModelGen jobs."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from ._remote.network_io import read_y
from .commands import fit_command, model_types_from_help, native_script, solve_command
from .models import JobRequest, Profile, SolveRequest, json_text, load_profile, remote_path, request_adapter
from .transport import SSHTransport

TERMINAL = {"completed", "failed", "cancelled"}


class LaunchUncertainError(RuntimeError):
    def __init__(self, run_id, run_dir):
        self.run_id, self.run_dir = run_id, run_dir
        super().__init__(f"Submission acknowledgement lost; query {run_id} before resubmitting")


class WaitTimeoutError(TimeoutError):
    def __init__(self, state):
        self.state = state
        super().__init__(f"Wait timed out; job {state['run_id']} continues on the server")


class EmxClient:
    def __init__(self, profile: Profile, *, profile_name="", transport=None):
        self.profile, self.profile_name = profile, profile_name
        self.transport = transport or SSHTransport(profile.ssh)

    @classmethod
    def from_config(cls, path=None, *, profile=None):
        name, settings = load_profile(path, profile)
        return cls(settings, profile_name=name)

    def _directory(self, run_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id):
            raise ValueError("Invalid run_id")
        return str(PurePosixPath(self.profile.runs_root) / run_id)

    def _control(self, run_id, action, *args):
        return json.loads(self.transport.command([self.profile.python, f"{self._directory(run_id)}/worker.py", action, *args]))

    def models(self):
        """Query the configured ModelGen executable for its current model types."""
        output = {}
        for option in ("--version", "--help"):
            command = native_script(self.profile, [self.profile.modelgen, option])
            output[option] = self.transport.command(["bash", "-c", command], include_stderr=True)
        return {"executable": self.profile.modelgen, "version": output["--version"].splitlines()[0],
                "model_types": model_types_from_help(output["--help"])}

    def run(self, request: JobRequest | dict[str, Any]):
        started = time.perf_counter()
        request = request_adapter.validate_python(request)
        fit_data = None
        if isinstance(request, SolveRequest):
            process = self.profile.processes.get(request.process, request.process)
            remote_path(process)
            for path in (request.gds_file, process):
                self.transport.require_file(path)
            ports = [port.name for port in request.ports]
            reference = request.reference_terminal
        else:
            if request.user_model is not None:
                self.transport.require_file(request.user_model)
            if request.source_run:
                source = self.report(request.source_run)
                if not source["available"] or source.get("data_validity") != "valid" or source["run"]["operation"] != "solve":
                    raise ValueError("source_run must be a completed, valid solve")
                ports, reference = source["ports"], source["reference_terminal"]
                y_path = source["artifacts"]["y"]
            else:
                ports, reference, y_path = request.ports, request.reference_terminal, request.y_file
            data = self.transport.read_text(y_path)
            frequencies, _ = read_y(data, len(ports))
            if request.band.start_hz < frequencies[0] or request.band.stop_hz > frequencies[-1]:
                raise ValueError("Fit band must lie within the source frequency range")
            fit_data = "\n".join(line for line in data.splitlines() if line.strip() and
                                 request.band.start_hz <= float(line.split()[0]) <= request.band.stop_hz) + "\n"
            selected, _ = read_y(fit_data, len(ports))
            if len(selected) < 2:
                raise ValueError("Fit band must contain at least two samples")
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid.uuid4().hex[:10]
        directory = self._directory(run_id)
        prepared = time.perf_counter()
        command = solve_command(self.profile, request, directory, process) if isinstance(request, SolveRequest) else fit_command(self.profile, request, directory)
        artifacts = {"transcript": f"{directory}/transcript.log", "request": f"{directory}/request.json"}
        if isinstance(request, SolveRequest):
            artifacts.update(y=f"{directory}/network.y", s=f"{directory}/network.s{len(ports)}p")
        else:
            artifacts.update(y=f"{directory}/input.y", spice=f"{directory}/model.sp", spectre=f"{directory}/model.scs")
        self.transport.mkdir_parents(self.profile.runs_root)
        self.transport.sftp.mkdir(directory, mode=0o700)
        remote_code = Path(__file__).parent / "_remote"
        for name in ("worker.py", "report_parser.py", "network_io.py"):
            self.transport.write_text(f"{directory}/{name}", (remote_code / name).read_text(encoding="utf-8"))
        self.transport.write_text(f"{directory}/request.json", json_text(request.model_dump()))
        self.transport.write_text(f"{directory}/manifest.json", json_text({"command": command, "ports": ports,
                                  "reference_terminal": reference, "artifacts": artifacts}))
        if fit_data is not None:
            self.transport.write_text(f"{directory}/input.y", fit_data)
        self.transport.write_text(f"{directory}/run.sh", native_script(self.profile, command, directory=directory))
        self.transport.write_text(f"{directory}/state.json", json_text({"run_id": run_id, "status": "queued",
                                  "profile": self.profile_name, "host": self.profile.ssh.host,
                                  "operation": request.operation, "run_dir": directory,
                                  "client_submitted_at": datetime.now(timezone.utc).isoformat(), "exit_code": None}))
        try:
            staged = time.perf_counter()
            result = self._control(run_id, "launch")
            acknowledged = time.perf_counter()
            result["timings"] = {"preflight_seconds": prepared - started,
                                 "staging_seconds": staged - prepared,
                                 "launch_seconds": acknowledged - staged,
                                 "submission_seconds": acknowledged - started}
            self.transport.write_text(f"{directory}/submission_timings.json", json_text(result["timings"]))
            return result
        except Exception as exc:
            raise LaunchUncertainError(run_id, directory) from exc

    def status(self, run_id):
        return self._control(run_id, "status")

    def wait(self, run_id, *, timeout=600.0, poll_interval=2.0):
        if timeout < 0 or poll_interval <= 0:
            raise ValueError("timeout must be nonnegative; poll_interval must be positive")
        deadline = time.monotonic() + timeout
        while True:
            state = self.status(run_id)
            if state["status"] in TERMINAL:
                return state
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WaitTimeoutError(state)
            time.sleep(min(poll_interval, remaining))

    def report(self, run_id, *, offset=0, limit=100):
        if offset < 0 or not 1 <= limit <= 10000:
            raise ValueError("Invalid diagnostic pagination")
        return self._control(run_id, "report", str(offset), str(limit))

    def network(self, run_id):
        """Read validated Y data with its actual frequency grid and port order."""
        from .network import Network
        report = self.report(run_id)
        if report.get("data_validity") != "valid":
            raise ValueError("Network data is not available or valid")
        source = self.report(report["source_run"]) if report.get("source_run") else report
        return Network.from_y(self.transport.read_text(report["artifacts"]["y"]), report["ports"],
                              source.get("reference_ohm", 50.0))

    def characterize(self, run_id, settings, *, output_dir):
        """Write metric curves and a compact JSON summary to a local directory."""
        from .network import write_metrics
        started = time.perf_counter()
        network = self.network(run_id)
        return write_metrics(network, settings, output_dir,
                             timings={"network_read_seconds": time.perf_counter() - started})

    def cancel(self, run_id, *, wait=True, timeout=30.0):
        state = self._control(run_id, "cancel")
        return self.wait(run_id, timeout=timeout, poll_interval=0.5) if wait and state["status"] not in TERMINAL else state

    def close(self):
        self.transport.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

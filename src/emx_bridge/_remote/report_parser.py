"""Remote validation is independent of the native executable's exit code."""

import json
import re
import time

from network_io import actual_ports, read_spice, read_touchstone, read_y


def build_report(root, request, state):
    started = time.perf_counter()
    manifest = json.loads((root / "manifest.json").read_text())
    log_path = root / "transcript.log"
    log = log_path.read_text(errors="replace") if log_path.exists() else ""
    diagnostics = [{"severity": "warning" if "warn" in line.lower() else "error", "message": line}
                   for line in log.splitlines() if re.search(r"\b(warning|warn|error|fatal)\b", line, re.I)]
    result = {"artifacts": manifest["artifacts"], "command": manifest["command"],
              "ports": manifest["ports"], "reference_terminal": manifest["reference_terminal"],
              "data_validity": "invalid", "replay": {"status": "not_run"},
              "accuracy": {"status": "not_assessed"},
              "timings": {"worker_elapsed_seconds": state.get("elapsed_seconds")}}
    if request["operation"] == "solve":
        for label, key in (("Wall-clock time", "native_wall_seconds"), ("CPU time", "native_cpu_seconds")):
            value = re.search(re.escape(label) + r"\s+([\d.]+)\s+sec", log)
            if value:
                result["timings"][key] = float(value.group(1))
    try:
        if state["status"] != "completed":
            raise ValueError(f"Native execution {state['status']}")
        n = len(manifest["ports"])
        if request["operation"] == "solve":
            result["source_oa"] = request.get("source_oa")
            actual = actual_ports(log)
            result["actual_ports"] = actual
            if actual != manifest["ports"]:
                raise ValueError("Actual EMX port order differs from requested order")
            f, _ = read_y((root / "network.y").read_text(), n)
            fs, _, z0 = read_touchstone((root / f"network.s{n}p").read_text(), n)
            if f != fs or z0 != request["reference_ohm"]:
                raise ValueError("S/Y frequency grids or reference impedance disagree")
            result["frequency_hz"] = {"count": len(f), "start": f[0], "stop": f[-1]}
            result["reference_ohm"] = z0
        else:
            result["model_type"] = request["model_type"]
            result["user_model"] = request.get("user_model")
            result["source_run"] = request.get("source_run")
            f, _ = read_y((root / "input.y").read_text(), n)
            model = read_spice((root / "model.sp").read_text())
            if len(model["terminals"]) != n + 1 or model["name"] != request["model_name"]:
                raise ValueError("ModelGen subcircuit interface mismatch")
            if not (root / "model.scs").stat().st_size:
                raise ValueError("Missing Spectre model")
            result["model"] = model
            result["frequency_hz"] = {"count": len(f), "start": f[0], "stop": f[-1]}
        (root / "frequency.json").write_text(json.dumps(f))
        result["artifacts"]["frequency_grid"] = str(root / "frequency.json")
        result["data_validity"] = "valid"
    except (ValueError, OSError) as exc:
        result["validation_error"] = str(exc)
        diagnostics.append({"severity": "error", "message": str(exc)})
    (root / "diagnostics.jsonl").write_text("".join(json.dumps(item) + "\n" for item in diagnostics))
    result["diagnostic_count"] = len(diagnostics)
    result["timings"]["report_build_seconds"] = time.perf_counter() - started
    return result

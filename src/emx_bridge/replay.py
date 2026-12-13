"""Spectre playback through a caller-supplied VB SpectreSimulator."""

import csv
import json
import time
import uuid
from pathlib import Path

import numpy as np

from .models import Assessment, Characterization, json_text
from .network import Network, compare


def spectre_deck(circuit, ports, reference, frequency_hz, z0, output_file):
    lines = ["simulator lang=spectre", "global 0", circuit,
             "EB_OPTIONS options reltol=1e-6 vabstol=1e-9 iabstol=1e-15"]
    if reference != "0":
        lines.append(f"EB_REFERENCE ({reference} 0) vsource dc=0")
    for i, port in enumerate(ports, 1):
        lines.append(f"EB_PORT{i} ({port} {reference}) port r={z0:.17g} num={i}")
    lines.append("EB_SP sp ports=[" + " ".join(f"EB_PORT{i}" for i in range(1,len(ports)+1)) + "] values=[" +
                 " ".join(f"{f:.17g}" for f in frequency_hz) + "] file=" + json.dumps(output_file) +
                 " datafmt=touchstone datatype=realimag paramtype=s")
    return "\n".join(lines) + "\n"


def replay(client, simulator, run_id, *, work_dir, assessment, characterization=None,
           circuit=None, reference_terminal=None, label="model"):
    """Replay a fitted model, or an OA-exported circuit, on the exact fit grid.

    ``circuit`` is trusted Spectre netlist text supplied by the caller. It must
    expose the fit's signal terminal names and the specified reference terminal.
    All replay output lives on the shared job filesystem and in ``work_dir``.
    """
    started = time.perf_counter()
    timings = {}
    fit = client.report(run_id)
    if fit.get("data_validity") != "valid" or fit["run"]["operation"] != "fit":
        raise ValueError("Playback requires a valid fit")
    if characterization is not None:
        characterization = Characterization.model_validate(characterization)
    assessment = client.profile.assessments[assessment] if isinstance(assessment, str) else Assessment.model_validate(assessment)
    source = client.report(fit["source_run"]) if fit.get("source_run") else None
    z0 = source["reference_ohm"] if source else 50.0
    ports = fit["ports"]
    reference = Network.from_y(client.transport.read_text(fit["artifacts"]["y"]), ports, z0)
    token = uuid.uuid4().hex[:10]
    directory = f"{client._directory(run_id)}/replay_{token}"
    client.transport.mkdir_parents(directory)
    output_file = f"{directory}/network.s{len(ports)}p"
    if circuit is None:
        circuit = f'include {json.dumps(fit["artifacts"]["spectre"])}\nEB_DUT (' + " ".join([*ports, "0"]) + f') {fit["model"]["name"]}'
        reference_terminal = "0"
    elif reference_terminal is None:
        raise ValueError("OA-exported circuit requires an explicit reference_terminal")
    local = Path(work_dir) / f"replay_{token}"
    local.mkdir(parents=True)
    deck = local / "replay.scs"
    deck.write_text(spectre_deck(circuit, ports, reference_terminal, reference.frequency_hz, z0, output_file), encoding="utf-8")
    stamp = time.perf_counter()
    timings["prepare_seconds"] = stamp - started
    result = simulator.run_simulation(deck, {})
    timings["simulation_seconds"] = time.perf_counter() - stamp
    outcome = {"label": label, "status": "passed" if result.ok else "failed", "errors": result.errors,
               "warnings": result.warnings, "spectre": result.metadata, "netlist": str(deck),
               "s_file": output_file, "data_validity": "not_checked", "accuracy": {"status": "not_assessed"}}
    if result.ok:
        stamp = time.perf_counter()
        try:
            candidate = Network.from_touchstone(client.transport.read_text(output_file), ports)
            timings["output_read_seconds"] = time.perf_counter() - stamp
            stamp = time.perf_counter()
            outcome["accuracy"] = compare(reference, candidate, characterization, assessment)
            outcome["data_validity"] = "valid"
        except (OSError, ValueError, np.linalg.LinAlgError) as exc:
            outcome.update(status="failed", data_validity="invalid")
            outcome["errors"] = [*outcome["errors"], f"Replay validation failed: {exc}"]
        timings["validation_seconds"] = time.perf_counter() - stamp
    if outcome["status"] == "passed" and characterization is not None:
        stamp = time.perf_counter()
        for name, network in (("reference",reference), ("candidate",candidate)):
            metrics = network.metrics(characterization)
            with (local / f"{name}.csv").open("w", newline="") as stream:
                writer = csv.writer(stream)
                keys = list(metrics["curves"])
                writer.writerow(["frequency_hz",*keys])
                for i, f in enumerate(metrics["frequency_hz"]):
                    writer.writerow([f,*[float(metrics["curves"][key][i]) if np.isfinite(metrics["curves"][key][i]) else "" for key in keys]])
        outcome["curves"] = {name: str(local / f"{name}.csv") for name in ("reference", "candidate")}
        timings["curves_write_seconds"] = time.perf_counter() - stamp
    timings["total_seconds"] = time.perf_counter() - started
    outcome["timings"] = timings
    (local / "report.json").write_text(json_text(outcome), encoding="utf-8")
    client.transport.write_text(f"{directory}/report.json", json_text(outcome))
    pending = f"{client._directory(run_id)}/verification_{token}.json"
    client.transport.write_text(pending, json_text(outcome))
    client.transport.sftp.posix_rename(pending, f"{client._directory(run_id)}/verification.json")
    return outcome

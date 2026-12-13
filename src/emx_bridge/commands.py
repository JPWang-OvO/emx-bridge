"""Native commands, without shell interpolation of request fields."""

import re
import shlex

from .models import FitRequest, Profile, SolveRequest, Sweep


def native_script(profile, command, *, directory=None):
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    if directory is not None:
        lines.append(f"cd {shlex.quote(directory)}")
    if profile.setup_script:
        lines.append(f"source {shlex.quote(profile.setup_script)}")
    lines.extend(f"export {key}={shlex.quote(value)}" for key, value in profile.environment.items())
    lines.append("exec " + shlex.join(command))
    return "\n".join(lines) + "\n"


def model_types_from_help(text):
    section = re.search(r"Possibilities are:\s*\n(.*?)(?=\n  -|\Z)", text, re.DOTALL)
    if section is None:
        raise ValueError("ModelGen help did not contain a model type list")
    types = []
    for line in section.group(1).splitlines():
        if line.strip():
            item = re.fullmatch(r"\s*([a-z][a-z0-9_]*)(?: \(default\))?\s*", line)
            if item is None:
                raise ValueError(f"Unrecognized ModelGen type entry: {line.strip()}")
            types.append(item.group(1))
    if not types:
        raise ValueError("ModelGen model type list was empty")
    return types


def solve_command(profile: Profile, request: SolveRequest, directory: str, process: str):
    args = [profile.emx, request.gds_file, request.top_cell, process]
    frequency = request.frequency
    if isinstance(frequency, Sweep):
        args += ["--sweep", str(frequency.start_hz), str(frequency.stop_hz), f"--sweep-stepsize={frequency.step_hz}"]
    else:
        args += [str(value) for value in frequency.values_hz]
    for port in request.ports:
        spec = f"{port.name}=" + ",".join(port.signals)
        if port.grounds:
            spec += ":" + ",".join(port.grounds)
        args += ["-p", spec, "-i", port.name]
    mesh = request.mesh
    args += ["-e", str(mesh.edge_um), "-t", str(mesh.thickness_um), "-v", str(mesh.via_um),
             "-l", str(mesh.hierarchy_depth)]
    if mesh.cadence_pin_property is not None:
        args.append(f"--cadence-pins={mesh.cadence_pin_property}")
    args += [f"--3d={layer}" for layer in mesh.three_d]
    args += [f"--parallel={request.cores}", "--no-flexnet-queue", "--verbose=3",
             "--include-port-order", "--include-command-line", f"--s-impedance={request.reference_ohm}",
             "-f", "touchstone", "-s", f"{directory}/network.s{len(request.ports)}p",
             "-f", "matlab", "-y", f"{directory}/network.y"]
    return args


def fit_command(profile: Profile, request: FitRequest, directory: str):
    command = [profile.modelgen, f"--name={request.model_name}",
               f"--spectre-file={directory}/model.scs", f"--spice-file={directory}/model.sp"]
    if request.user_model is not None:
        command.append(f"--user-model={request.user_model}")
    else:
        command.append(f"--type={request.model_type}")
    return [*command, f"{directory}/input.y"]

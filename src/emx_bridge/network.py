"""Network conversion and device metrics under explicit terminal conditions."""

from dataclasses import dataclass
import csv
from pathlib import Path

import numpy as np

from ._remote.network_io import read_touchstone, read_y
from .models import Assessment, Characterization, json_text


@dataclass
class Network:
    frequency_hz: np.ndarray
    y: np.ndarray
    ports: list[str]
    reference_ohm: float = 50.0

    def __post_init__(self):
        self.frequency_hz = np.asarray(self.frequency_hz, dtype=float)
        self.y = np.asarray(self.y, dtype=complex)
        f, n = self.frequency_hz, len(self.ports)
        if f.ndim != 1 or not len(f) or self.y.shape != (len(f), n, n):
            raise ValueError("Network dimensions do not match frequency and port metadata")
        if not np.all(np.isfinite(self.y)) or not np.all(np.isfinite(f)) or f[0] < 0 or np.any(np.diff(f) <= 0):
            raise ValueError("Invalid network data or frequency grid")
        if len(set(self.ports)) != n or not np.isfinite(self.reference_ohm) or self.reference_ohm <= 0:
            raise ValueError("Invalid port names or reference impedance")

    @classmethod
    def from_y(cls, text, ports, reference_ohm=50.0):
        f, y = read_y(text, len(ports))
        return cls(f, y, list(ports), reference_ohm)

    @classmethod
    def from_touchstone(cls, text, ports):
        f, s, z0 = read_touchstone(text, len(ports))
        s = np.asarray(s)
        identity = np.eye(len(ports))
        y = np.linalg.solve(identity + s, identity - s) / z0
        return cls(f, y, list(ports), z0)

    @property
    def s(self):
        identity = np.eye(len(self.ports))
        return np.linalg.solve(identity + self.reference_ohm * self.y, identity - self.reference_ohm * self.y)

    def metrics(self, settings: Characterization):
        settings = Characterization.model_validate(settings)
        known = set(self.ports)
        used = set(settings.grounded_ports) | set(settings.shunt_ohm)
        for winding in settings.windings:
            used.add(winding.positive)
            if winding.negative is not None:
                used.add(winding.negative)
        if used - known:
            raise ValueError(f"Unknown ports: {sorted(used - known)}")
        if set(settings.grounded_ports) & set(settings.shunt_ohm):
            raise ValueError("A grounded port cannot also have a finite shunt load")
        free = [p for p in self.ports if p not in settings.grounded_ports]
        if not free:
            raise ValueError("At least one port must remain ungrounded")
        indices = [self.ports.index(p) for p in free]
        positive = self.frequency_hz > 0
        f = self.frequency_hz[positive]
        if not len(f):
            raise ValueError("Device metrics require positive frequencies")
        y = self.y[positive][:, indices][:, :, indices].copy()
        for port, resistance in settings.shunt_ohm.items():
            i = free.index(port)
            y[:, i, i] += 1 / resistance
        excitation = np.zeros((len(free), len(settings.windings)))
        for j, winding in enumerate(settings.windings):
            if winding.positive == winding.negative:
                raise ValueError("Winding terminals must differ")
            for port, sign in ((winding.positive, 1), (winding.negative, -1)):
                if port in free:
                    excitation[free.index(port), j] += sign
            if not np.any(excitation[:, j]):
                raise ValueError("Winding has both terminals grounded")
        z = excitation.T @ np.linalg.solve(y, np.broadcast_to(excitation, (len(f), *excitation.shape)))
        curves = {}
        resonance = {}
        for j, winding in enumerate(settings.windings):
            resistance, reactance = z[:, j, j].real, z[:, j, j].imag
            prefix = winding.name + "."
            curves[prefix + "R_ohm"] = resistance
            with np.errstate(divide="ignore", invalid="ignore"):
                if settings.kind == "mom":
                    curves[prefix + "C_F"] = -1 / (2 * np.pi * f * reactance)
                    curves[prefix + "Q"] = -reactance / resistance
                else:
                    curves[prefix + "L_H"] = reactance / (2 * np.pi * f)
                    curves[prefix + "Q"] = reactance / resistance
            signed = -reactance if settings.kind == "mom" else reactance
            crossings = np.flatnonzero((signed[:-1] > 0) & (signed[1:] <= 0))
            resonance[winding.name] = {"status": "observed" if len(crossings) else "not_observed"}
            if len(crossings):
                i = crossings[0]
                resonance[winding.name]["frequency_hz"] = float(f[i] - reactance[i] * (f[i+1] - f[i]) / (reactance[i+1] - reactance[i]))
        if settings.kind == "transformer":
            mutual = (z[:, 0, 1].imag + z[:, 1, 0].imag) / (4 * np.pi * f)
            lp = curves[settings.windings[0].name + ".L_H"]
            ls = curves[settings.windings[1].name + ".L_H"]
            curves["M_H"] = mutual
            with np.errstate(divide="ignore", invalid="ignore"):
                curves["k"] = np.where((lp > 0) & (ls > 0), mutual / np.sqrt(lp * ls), np.nan)
        return {"frequency_hz": f, "curves": curves, "resonance": resonance,
                "conditions": settings.model_dump(), "excluded_dc_samples": int(np.count_nonzero(~positive))}


def compare(reference: Network, candidate: Network, settings: Characterization | None, assessment: Assessment):
    """Compare S parameters and optional device metrics on the reference grid."""
    assessment = Assessment.model_validate(assessment)
    if reference.ports != candidate.ports or reference.reference_ohm != candidate.reference_ohm:
        raise ValueError("Port order and reference impedance must match")
    if reference.frequency_hz.shape != candidate.frequency_hz.shape or not np.allclose(reference.frequency_hz, candidate.frequency_hz, rtol=1e-9, atol=0):
        raise ValueError("Replay frequency grid must match reference data")
    f = reference.frequency_hz
    if assessment.band.start_hz < f[0] or assessment.band.stop_hz > f[-1]:
        raise ValueError("Assessment band must lie inside the simulated range")
    selected = (f >= assessment.band.start_hz) & (f <= assessment.band.stop_hz)
    if not np.any(selected):
        raise ValueError("Assessment band contains no samples")
    pairs = {"S": (reference.s[selected], candidate.s[selected])}
    details = {}
    if settings is not None:
        settings = Characterization.model_validate(settings)
        if not np.any(selected & (f > 0)):
            raise ValueError("Device metric assessment requires positive-frequency samples")
        first, second = reference.metrics(settings), candidate.metrics(settings)
        mf = first["frequency_hz"]
        metrics_selected = (mf >= assessment.band.start_hz) & (mf <= assessment.band.stop_hz)
        pairs.update({name: (value[metrics_selected], second["curves"][name][metrics_selected]) for name, value in first["curves"].items()})
        details = {"conditions": settings.model_dump(), "reference_resonance": first["resonance"],
                   "candidate_resonance": second["resonance"], "metric_frequency_scope": "positive frequencies only"}
    unknown = set(assessment.tolerances) - set(pairs)
    if unknown:
        raise ValueError(f"Unknown tolerance metrics: {sorted(unknown)}")
    result = {}
    for name, (baseline, actual) in pairs.items():
        finite = np.isfinite(baseline) & np.isfinite(actual)
        delta = np.abs(actual - baseline)
        nonzero = finite & (np.abs(baseline) > 0)
        item = {"max_absolute_error": float(np.max(delta[finite])) if np.any(finite) else None,
                "max_relative_error": float(np.max(delta[nonzero] / np.abs(baseline[nonzero]))) if np.any(nonzero) else None,
                "undefined_values": int(np.count_nonzero(~finite)), "status": "not_assessed"}
        if name in assessment.tolerances:
            tolerance = assessment.tolerances[name]
            passed = finite & (delta <= tolerance.absolute + tolerance.relative * np.abs(baseline))
            item.update(status="passed" if np.all(passed) else "failed", failed_values=int(np.count_nonzero(~passed)), tolerance=tolerance.model_dump())
        result[name] = item
    status = "not_assessed" if not assessment.tolerances else "failed" if any(v["status"] == "failed" for v in result.values()) else "passed"
    return {"status": status, "band": assessment.band.model_dump(), "metrics": result, **details}


def write_metrics(network, settings, output_dir, *, timings=None):
    import time
    started = time.perf_counter()
    metrics = network.metrics(settings)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "metrics.csv"
    keys = list(metrics["curves"])
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["frequency_hz", *keys])
        for i, frequency in enumerate(metrics["frequency_hz"]):
            writer.writerow([frequency, *[float(metrics["curves"][key][i]) if np.isfinite(metrics["curves"][key][i]) else "" for key in keys]])
    summary = {"conditions": metrics["conditions"], "resonance": metrics["resonance"],
               "excluded_dc_samples": metrics["excluded_dc_samples"], "curves": str(path.resolve()), "metrics": {}}
    for key, value in metrics["curves"].items():
        valid = np.isfinite(value)
        summary["metrics"][key] = {"min": float(np.min(value[valid])) if np.any(valid) else None,
                                   "max": float(np.max(value[valid])) if np.any(valid) else None,
                                   "undefined_values": int(np.count_nonzero(~valid))}
    summary["timings"] = {**(timings or {}), "metrics_seconds": time.perf_counter() - started}
    summary["timings"]["total_seconds"] = sum(summary["timings"].values())
    (directory / "summary.json").write_text(json_text(summary), encoding="utf-8")
    return summary

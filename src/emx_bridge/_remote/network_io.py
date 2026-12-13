"""Parsers for EMX MATLAB Y and Touchstone 1.x full network data."""

import cmath
import math
import re


def _rows(values, ports, column_major):
    width = 1 + 2 * ports * ports
    if not values or len(values) % width:
        raise ValueError("Incomplete network record or wrong port count")
    frequency, matrices = [], []
    for offset in range(0, len(values), width):
        row = values[offset:offset + width]
        frequency.append(row[0])
        matrix = [[0j] * ports for _ in range(ports)]
        for k in range(ports * ports):
            i, j = (k % ports, k // ports) if column_major else (k // ports, k % ports)
            matrix[i][j] = complex(row[1 + 2 * k], row[2 + 2 * k])
        matrices.append(matrix)
    if frequency[0] < 0 or any(b <= a for a, b in zip(frequency, frequency[1:])):
        raise ValueError("Frequency grid must be nonnegative and strictly increasing")
    return frequency, matrices


def _numbers(tokens):
    values = [float(token) for token in tokens]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Network data contains nonfinite values")
    return values


def read_y(text, ports):
    values = []
    width = 1 + 2 * ports * ports
    for line in text.splitlines():
        if not line.strip():
            continue
        row = _numbers(line.split())
        if len(row) != width:
            raise ValueError("EMX MATLAB Y row has wrong port count")
        values.extend(row)
    return _rows(values, ports, True)


def read_touchstone(text, ports):
    options, tokens = None, []
    for line in text.splitlines():
        line = line.split("!", 1)[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            options = line[1:].upper().split()
        elif line.startswith("["):
            raise ValueError("Expected Touchstone 1.x full matrix data")
        else:
            tokens.extend(line.split())
    if options is None or len(options) != 5 or options[1] != "S" or options[3] != "R":
        raise ValueError("Expected explicit Touchstone S-parameter option line")
    unit, _, form, _, impedance = options
    if unit not in {"HZ", "KHZ", "MHZ", "GHZ"} or form not in {"RI", "MA", "DB"}:
        raise ValueError("Unsupported Touchstone frequency unit or encoding")
    z0 = float(impedance)
    if not math.isfinite(z0) or z0 <= 0:
        raise ValueError("Invalid reference impedance")
    values = _numbers(tokens)
    width = 1 + 2 * ports * ports
    if len(values) % width:
        raise ValueError("Incomplete Touchstone record")
    scale = {"HZ": 1, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}[unit]
    for offset in range(0, len(values), width):
        values[offset] *= scale
        if form != "RI":
            for k in range(offset + 1, offset + width, 2):
                amplitude = values[k] if form == "MA" else 10 ** (values[k] / 20)
                value = cmath.rect(amplitude, math.radians(values[k + 1]))
                values[k:k + 2] = [value.real, value.imag]
    # Touchstone uses column order for two ports; larger matrices use row order.
    frequency, matrices = _rows(values, ports, ports == 2)
    return frequency, matrices, z0


def read_spice(text):
    subckt, terminals, components = None, [], {}
    ended = False
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts or parts[0].startswith("*"):
            continue
        kind = parts[0].lower()
        if kind == ".subckt":
            if subckt is not None:
                raise ValueError("Expected one ModelGen subcircuit")
            subckt, terminals = parts[1], parts[2:]
        elif kind == ".ends":
            ended = True
        elif kind[0] in "rlck" and not kind.startswith("."):
            if len(parts) < 4 or kind in components:
                raise ValueError("Malformed or duplicate ModelGen component")
            value = float(parts[3])
            if not math.isfinite(value):
                raise ValueError("Nonfinite ModelGen component")
            components[kind] = {"kind": kind[0], "nodes": parts[1:3], "value": value,
                                "parameters": parts[4:]}
        else:
            raise ValueError(f"Unsupported ModelGen statement: {parts[0]}")
    if not subckt or not ended or not components or not terminals or terminals[-1] != "gnd":
        raise ValueError("Incomplete ModelGen RLCK subcircuit or missing gnd terminal")
    for component in components.values():
        if component["kind"] == "k" and any(node.lower() not in components or components[node.lower()]["kind"] != "l" for node in component["nodes"]):
            raise ValueError("Mutual inductance references missing inductors")
    return {"name": subckt, "terminals": terminals, "components": components}


def actual_ports(log):
    matches = re.findall(r"^Ports:\s+([^@\r\n]+)", log, re.MULTILINE)
    if not matches:
        raise ValueError("EMX did not report its port order")
    orders = [m.split() for m in matches]
    if any(order != orders[0] for order in orders):
        raise ValueError("EMX reported inconsistent port orders")
    return orders[0]

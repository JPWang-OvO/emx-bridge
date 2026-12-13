"""Validated requests shared by Python and the JSON CLI."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator


def remote_path(value: str) -> str:
    if not value.startswith("/") or any(c in value for c in "\x00\r\n") or ".." in PurePosixPath(value).parts:
        raise ValueError("Use an absolute Linux path without '..' or control characters")
    return value


RemotePath = Annotated[str, AfterValidator(remote_path)]
Name = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
Label = Annotated[str, Field(pattern=r"^[^\s,=:\x00]+$")]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SSHHost(Model):
    host: str = Field(min_length=1)
    user: str = Field(min_length=1)
    port: int = Field(default=22, ge=1, le=65535)
    identity_file: str | None = None


class SSHSettings(SSHHost):
    jump: SSHHost | None = None
    known_hosts: str | None = None
    connect_timeout: Positive = 20.0


class Band(Model):
    start_hz: Nonnegative
    stop_hz: Positive

    @model_validator(mode="after")
    def ordered(self):
        if self.stop_hz <= self.start_hz:
            raise ValueError("stop_hz must exceed start_hz")
        return self


class Tolerance(Model):
    absolute: Nonnegative = 0.0
    relative: Nonnegative = 0.0


class Assessment(Model):
    band: Band
    tolerances: dict[str, Tolerance] = Field(default_factory=dict)


class Winding(Model):
    name: Name
    positive: Name
    negative: Name | None  # None selects the common reference terminal


class Characterization(Model):
    kind: Literal["inductor", "transformer", "mom"]
    windings: list[Winding] = Field(min_length=1)
    grounded_ports: list[Name] = Field(default_factory=list)
    shunt_ohm: dict[str, Positive] = Field(default_factory=dict)

    @model_validator(mode="after")
    def winding_count(self):
        if len(self.windings) != (2 if self.kind == "transformer" else 1):
            raise ValueError("Use two windings for a transformer and one for an inductor or MOM")
        if len({w.name for w in self.windings}) != len(self.windings):
            raise ValueError("Winding names must be distinct")
        return self


class Profile(Model):
    ssh: SSHSettings
    emx: RemotePath
    modelgen: RemotePath
    runs_root: RemotePath
    python: str = "python3"
    processes: dict[str, RemotePath] = Field(default_factory=dict)
    assessments: dict[str, Assessment] = Field(default_factory=dict)
    setup_script: RemotePath | None = None
    environment: dict[str, str] = Field(default_factory=dict)

    @field_validator("environment")
    @classmethod
    def valid_environment(cls, value):
        for name, content in value.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or "\x00" in content:
                raise ValueError(f"Invalid environment variable {name!r}")
        return value


class Configuration(Model):
    profiles: dict[str, Profile]
    default_profile: str | None = None


class Port(Model):
    name: Name
    signals: list[Label] = Field(min_length=1)
    grounds: list[Label]  # [] explicitly selects the EMX ground plane


class Sweep(Band):
    kind: Literal["sweep"] = "sweep"
    step_hz: Positive


class Points(Model):
    kind: Literal["points"] = "points"
    values_hz: list[Nonnegative] = Field(min_length=1)

    @field_validator("values_hz")
    @classmethod
    def ordered(cls, value):
        if any(b <= a for a, b in zip(value, value[1:])):
            raise ValueError("Frequency points must be strictly increasing")
        return value


class Mesh(Model):
    edge_um: Positive
    thickness_um: Positive
    via_um: Positive
    three_d: list[Label]
    hierarchy_depth: int = Field(default=0, ge=0)
    cadence_pin_property: int | None = Field(default=None, ge=1, le=127)


class OaSource(Model):
    library: str = Field(min_length=1)
    cell: str = Field(min_length=1)
    view: str = "layout"


class SolveRequest(Model):
    operation: Literal["solve"] = "solve"
    gds_file: RemotePath
    top_cell: Label
    process: str = Field(min_length=1)  # profile key or absolute .proc path
    ports: list[Port] = Field(min_length=1)
    reference_terminal: Name
    frequency: Annotated[Union[Sweep, Points], Field(discriminator="kind")]
    mesh: Mesh
    reference_ohm: Positive = 50.0
    cores: int = Field(default=1, ge=1)
    source_oa: OaSource | None = None

    @model_validator(mode="after")
    def port_names(self):
        names = [p.name for p in self.ports]
        if len(names) != len(set(names)) or self.reference_terminal in names:
            raise ValueError("Signal ports and reference terminal must have distinct names")
        if names != sorted(names):
            raise ValueError("EMX orders ports lexicographically; supply ports in that order")
        return self


class FitRequest(Model):
    operation: Literal["fit"] = "fit"
    source_run: str | None = None
    y_file: RemotePath | None = None
    ports: list[Name] | None = Field(default=None, min_length=1)
    reference_terminal: Name | None = None
    model_type: Name | None = None
    user_model: RemotePath | None = None
    model_name: Name
    band: Band

    @model_validator(mode="after")
    def source(self):
        if (self.model_type is None) == (self.user_model is None):
            raise ValueError("Supply exactly one of model_type or user_model")
        if (self.source_run is None) == (self.y_file is None):
            raise ValueError("Supply exactly one of source_run or y_file")
        if self.y_file is not None:
            if self.ports is None or self.reference_terminal is None:
                raise ValueError("Direct Y input requires ports and reference_terminal")
        elif self.ports is not None or self.reference_terminal is not None:
            raise ValueError("source_run supplies port metadata; omit ports and reference_terminal")
        if self.ports is not None:
            if len(set(self.ports)) != len(self.ports) or self.reference_terminal in self.ports:
                raise ValueError("Ports and reference terminal must be distinct")
        return self


JobRequest = Annotated[Union[SolveRequest, FitRequest], Field(discriminator="operation")]
request_adapter = TypeAdapter(JobRequest)


def load_profile(path: str | Path | None = None, name: str | None = None):
    path = Path(path or os.environ.get("EB_CONFIG", Path.home() / ".emx-bridge" / "config.json")).expanduser()
    config = Configuration.model_validate_json(path.read_text(encoding="utf-8"))
    name = name or os.environ.get("EB_PROFILE") or config.default_profile
    if name not in config.profiles:
        raise ValueError(f"Select a configured profile: {', '.join(config.profiles)}")
    return name, config.profiles[name]


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from emx_bridge.commands import fit_command, model_types_from_help, solve_command
from emx_bridge.models import FitRequest, Profile, SolveRequest, request_adapter


def example():
    return json.loads((Path(__file__).parents[1] / "examples" / "solve.json").read_text())


def test_shared_request_contract_and_native_arguments():
    request = request_adapter.validate_python(example())
    profile = Profile(ssh={"host":"server", "user":"designer"}, emx="/opt/emx", modelgen="/opt/modelgen", runs_root="/jobs")
    args = solve_command(profile, request, "/jobs/run with spaces", request.process)
    assert args[:4] == ["/opt/emx", request.gds_file, "ind", request.process]
    assert args[args.index("-s") + 1] == "/jobs/run with spaces/network.s2p"
    assert not any(arg.startswith("--cadence-pins") for arg in args)
    assert args[args.index("-p") + 1] == "p1=p1"


@pytest.mark.parametrize("change", [
    {"ports":[{"name":"p2","signals":["b"],"grounds":[]},{"name":"p1","signals":["a"],"grounds":[]}]},
    {"reference_terminal":"p1"},
    {"frequency":{"kind":"points","values_hz":[1.0,1.0]}},
    {"frequency":{"kind":"sweep","start_hz":2.0,"stop_hz":1.0,"step_hz":1.0}},
    {"gds_file":"/inputs/../private.gds"},
    {"unknown_option":True},
])
def test_rejects_ambiguous_or_invalid_requests(change):
    with pytest.raises(ValidationError): SolveRequest.model_validate(example() | change)


def test_fit_source_and_interface_contract():
    fit = dict(operation="fit", model_type="inductor", model_name="coil", band={"start_hz":0.0,"stop_hz":1e9})
    with pytest.raises(ValidationError): FitRequest.model_validate(fit)
    with pytest.raises(ValidationError): FitRequest.model_validate(fit | {"source_run":"run", "y_file":"/a.y"})
    with pytest.raises(ValidationError): FitRequest.model_validate(fit | {"y_file":"/a.y", "ports":[],"reference_terminal":"SUB"})
    with pytest.raises(ValidationError): FitRequest.model_validate(fit | {"y_file":"/a.y", "ports":["p1","p1"],"reference_terminal":"SUB"})
    assert FitRequest.model_validate(fit | {"source_run":"run"}).source_run == "run"


@pytest.mark.parametrize("model_type", ["mim_capacitor", "xline", "shield_complex_xformer_btap", "sparam10", "future_native_model"])
def test_native_model_types_do_not_depend_on_oa_templates(model_type):
    request = FitRequest(operation="fit", model_type=model_type, model_name="dut", source_run="run",
                         band={"start_hz":0.0,"stop_hz":1e9})
    profile = Profile(ssh={"host":"server", "user":"designer"}, emx="/opt/emx", modelgen="/opt/modelgen", runs_root="/jobs")
    assert f"--type={model_type}" in fit_command(profile, request, "/jobs/run")
    assert "enum" not in FitRequest.model_json_schema()["properties"]["model_type"]


def test_custom_topology_is_forwarded_to_modelgen():
    request = FitRequest(operation="fit", model_name="dut", source_run="run",
                         user_model="/models/custom.txt", band={"start_hz":0.0,"stop_hz":1e9})
    profile = Profile(ssh={"host":"server", "user":"designer"}, emx="/opt/emx", modelgen="/opt/modelgen", runs_root="/jobs")
    assert "--user-model=/models/custom.txt" in fit_command(profile, request, "/jobs/run")
    assert not any(arg.startswith("--type=") for arg in fit_command(profile, request, "/jobs/run"))
    with pytest.raises(ValidationError, match="exactly one of model_type or user_model"):
        FitRequest.model_validate(request.model_dump() | {"model_type":"sparam2"})


def test_native_catalog_stops_before_other_help_sections():
    text = "  -t, --type=string\n    Possibilities are:\n      inductor (default)\n      xline\n  -c, --continuum\n      unrelated_value\n"
    assert model_types_from_help(text) == ["inductor", "xline"]
    with pytest.raises(ValueError, match="model type list"):
        model_types_from_help("license unavailable")

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from emx_bridge.handoff import export_layout


def test_layout_request_uses_retained_xstream_file(tmp_path):
    bridge = Mock()
    bridge.layout.export_gds.return_value = SimpleNamespace(
        ok=True, remote_run_dir="/shared/xstream/run1", remote_files_retained=True
    )
    local = tmp_path / "coil.gds"
    layers = tmp_path / "layers.map"
    fields = export_layout(bridge, "work", "coil", local, stream_map=layers, view="layout_v2")
    bridge.layout.export_gds.assert_called_once_with(
        "work", "coil", local, stream_map=layers, view="layout_v2", cleanup_policy="never"
    )
    assert fields == {
        "gds_file": "/shared/xstream/run1/output.gds",
        "top_cell": "coil",
        "source_oa": {"library": "work", "cell": "coil", "view": "layout_v2"},
    }


@pytest.mark.parametrize("result, message", [
    (dict(ok=False, reason="failed", errors=("no layer map",)), "no layer map"),
    (dict(ok=True, remote_run_dir=None, remote_files_retained=None), "retained"),
    (dict(ok=True, remote_run_dir="/shared/run", remote_files_retained=False), "retained"),
])
def test_layout_rejects_failed_or_local_only_export(result, message):
    bridge = Mock()
    bridge.layout.export_gds.return_value = SimpleNamespace(**result)
    with pytest.raises(RuntimeError, match=message):
        export_layout(bridge, "work", "coil", "local.gds", stream_map="layers.map")

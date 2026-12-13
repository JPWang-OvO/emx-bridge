import json
from types import SimpleNamespace

import pytest

from emx_bridge.handoff import create_views
from emx_bridge.replay import replay
from emx_bridge.cli import main


class Files:
    def __init__(self):
        self.files={"/input.y":"1e9 0.1 -0.2\n"}
        self.sftp=self

    def read_text(self,path):
        return self.files.get(path,"# HZ S RI R 50\n1e9 nan 0\n")

    def write_text(self,path,text): self.files[path]=text
    def mkdir_parents(self,path): pass
    def posix_rename(self,source,target): self.files[target]=self.files.pop(source)


def client():
    return SimpleNamespace(
        transport=Files(), _directory=lambda _:"/job", profile=SimpleNamespace(assessments={}),
        report=lambda _: {"data_validity":"valid","run":{"operation":"fit"},"ports":["p1"],
                          "artifacts":{"y":"/input.y","spectre":"/model.scs"},"model":{"name":"coil"}},
    )


@pytest.mark.parametrize("native_ok",[False,True])
def test_failed_execution_and_invalid_output_are_recorded_separately(tmp_path,native_ok):
    eb=client()
    sim=SimpleNamespace(run_simulation=lambda *_: SimpleNamespace(ok=native_ok,errors=[] if native_ok else ["license unavailable"],warnings=[],metadata={"returncode":0 if native_ok else 1}))
    result=replay(eb,sim,"run",work_dir=tmp_path,
                  characterization={"kind":"inductor","windings":[{"name":"coil","positive":"p1","negative":None}]},
                  assessment={"band":{"start_hz":0.0,"stop_hz":2e9}})
    assert result['status']=='failed'
    assert result['data_validity']==('invalid' if native_ok else 'not_checked')
    assert json.loads(eb.transport.files['/job/verification.json'])['accuracy']['status']=='not_assessed'


def test_handoff_requires_successful_playback_before_oa_access():
    with pytest.raises(ValueError,match="Replay"):
        create_views(None,{"data_validity":"valid"},{"data_validity":"valid","replay":{"status":"failed"}})


def test_schema_cli_needs_no_server_config(capsys):
    assert main(["schema"])==0
    assert json.loads(capsys.readouterr().out)["discriminator"]["propertyName"]=="operation"


def test_oa_template_selection_is_checked_only_at_handoff():
    solve={"data_validity":"valid"}
    fit={"data_validity":"valid","replay":{"status":"passed"},"model_type":"mim_capacitor"}
    with pytest.raises(ValueError,match="template_cell"):
        create_views(None,solve,fit)


def test_replay_can_compare_s_without_device_metrics(tmp_path):
    eb=client()
    eb.transport.files['/input.y']='1e9 0.1 0\n2e9 0.1 0\n'
    original_read=eb.transport.read_text
    eb.transport.read_text=lambda path: '# HZ S RI R 50\n1e9 -0.6666666666666666 0\n2e9 -0.6666666666666666 0\n' if path.endswith('.s1p') else original_read(path)
    sim=SimpleNamespace(run_simulation=lambda *_: SimpleNamespace(ok=True,errors=[],warnings=[],metadata={"returncode":0}))
    result=replay(eb,sim,"run",work_dir=tmp_path,assessment={"band":{"start_hz":1e9,"stop_hz":2e9},"tolerances":{"S":{"absolute":1e-12}}})
    assert result['status']=='passed'
    assert result['accuracy']['status']=='passed'
    assert set(result['accuracy']['metrics'])=={'S'}

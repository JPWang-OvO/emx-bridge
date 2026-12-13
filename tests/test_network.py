import numpy as np
import pytest

from emx_bridge._remote.network_io import actual_ports, read_spice, read_touchstone, read_y
from emx_bridge.models import Assessment, Characterization
from emx_bridge.network import Network, compare


def test_matlab_and_touchstone_matrix_order_is_not_assumed_reciprocal():
    f,y=read_y("1 1 0 2 0 3 0 4 0",2)
    assert y[0] == [[1,3],[2,4]]
    f,s,z0=read_touchstone("# GHZ S MA R 75\n1 1 0 2 0 3 0 4 0",2)
    assert f == [1e9] and z0 == 75 and s[0] == [[1,3],[2,4]]
    _,s,_=read_touchstone("# HZ S RI R 50\n1 " + " ".join(f"{v} 0" for v in range(1,10)),3)
    assert s[0] == [[1,2,3],[4,5,6],[7,8,9]]


@pytest.mark.parametrize("text", ["1 nan 0 0 0 0 0 1 0", "1 1 0", "1 1 0 0 0 0 0 1 0\n1 1 0 0 0 0 0 1 0"])
def test_invalid_y_rejected(text):
    with pytest.raises(ValueError): read_y(text,2)


def test_native_interface_and_mutual_reference_validation():
    assert actual_ports("Ports: p1 p2\nPorts: p1 p2 @ 1e9") == ["p1","p2"]
    with pytest.raises(ValueError): actual_ports("Ports: p1 p2\nPorts: p2 p1")
    with pytest.raises(ValueError): read_spice(".subckt coil p1 p2 gnd\nl1 p1 p2 1e-9\nk1 l1 missing .5\n.ends")


def coil_network(scale=1):
    f=np.array([1e8,1e9,2e9])
    z=scale * (2 + 2j*np.pi*f*1e-9)
    return Network(f,(1/z)[:,None,None],["p1"])


def test_rl_metrics_and_tolerance_states():
    reference=coil_network()
    settings=Characterization(kind="inductor",windings=[{"name":"coil","positive":"p1","negative":None}])
    metrics=reference.metrics(settings)
    np.testing.assert_allclose(metrics['curves']['coil.L_H'],1e-9)
    np.testing.assert_allclose(metrics['curves']['coil.R_ohm'],2)
    band={"start_hz":1e8,"stop_hz":2e9}
    assert compare(reference,coil_network(1.1),settings,Assessment(band=band))["status"] == "not_assessed"
    assert compare(reference,coil_network(1.1),settings,Assessment(band=band,tolerances={"coil.L_H":{"relative":.11}}))["status"] == "passed"
    assert compare(reference,coil_network(1.1),settings,Assessment(band=band,tolerances={"coil.L_H":{"relative":.09}}))["status"] == "failed"


def test_rc_and_transformer_metrics():
    f=np.array([1e8,1e9])
    cap=Network(f,(1/(3 + 1/(2j*np.pi*f*2e-12)))[:,None,None],["p1"])
    settings=Characterization(kind="mom",windings=[{"name":"cap","positive":"p1","negative":None}])
    metrics=cap.metrics(settings)['curves']
    np.testing.assert_allclose(metrics['cap.C_F'],2e-12)
    np.testing.assert_allclose(metrics['cap.R_ohm'],3)
    inductance=np.array([[4e-9,1e-9],[1e-9,1e-9]])
    z=2*np.eye(2)+2j*np.pi*f[:,None,None]*inductance
    transformer=Network(f,np.linalg.inv(z),["p1","p2"])
    settings=Characterization(kind="transformer",windings=[{"name":"primary","positive":"p1","negative":None},{"name":"secondary","positive":"p2","negative":None}])
    curves=transformer.metrics(settings)['curves']
    np.testing.assert_allclose(curves['M_H'],1e-9)
    np.testing.assert_allclose(curves['k'],.5)


def test_grounded_return_is_reduced_before_inversion_and_dc_is_explicit():
    f=np.array([0.,1e9])
    branch=1/(2+2j*np.pi*f*1e-9)
    y=branch[:,None,None]*np.array([[1,-1],[-1,1]])
    floating=Network(f,y,["p1","p2"])
    metrics=floating.metrics(Characterization(kind="inductor",windings=[{"name":"coil","positive":"p1","negative":"p2"}],grounded_ports=["p2"]))
    assert metrics["excluded_dc_samples"] == 1
    np.testing.assert_allclose(metrics['curves']['coil.L_H'],1e-9)


def test_generic_s_comparison_needs_no_device_metric_definition():
    f=np.array([0.,1e9])
    y=np.tile(np.array([[1.,-1.],[-1.,1.]]),(2,1,1))
    reference=Network(f,y,["p1","p2"])
    result=compare(reference,reference,None,Assessment(band={"start_hz":0.0,"stop_hz":1e9},tolerances={"S":{"absolute":1e-12}}))
    assert result['status']=='passed'
    assert set(result['metrics'])=={'S'}

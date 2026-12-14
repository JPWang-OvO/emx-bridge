"""EMX-specific OA adaptation executed through existing Virtuoso Bridge APIs.

The reference library is opened read-only. Native templates retain their
placement and wiring; only parameter values and interface names are updated.
"""

from __future__ import annotations

import json
import time
from pathlib import PurePosixPath

from .models import remote_path


OA_TEMPLATES = {
    "inductor": "inductor",
    "center_tapped_inductor": "tapped_inductor",
    "center_tapped_inductor_common_mode": "tapped_inductor",
    "complex_transformer": "xformer",
    "complex_transformer_common_mode": "xformer",
    "complex_mom_capacitor": "mom_capacitor",
    "complex_asymmetric_mom_capacitor": "mom_capacitor",
}


def export_layout(bridge, library, cell, output_path, *, stream_map, view="layout"):
    """Export via VB and return the three layout fields for an EMX solve request.

    output_path and stream_map are local. Keep the remote XStream run on
    shared storage until EMX has finished reading it.
    """
    result = bridge.layout.export_gds(library, cell, output_path, view=view,
                                      stream_map=stream_map, cleanup_policy="never")
    if not result.ok:
        raise RuntimeError(f"XStream export failed: {result.reason} {result.errors}")
    if not result.remote_run_dir or not result.remote_files_retained:
        raise RuntimeError("EMX requires a retained remote XStream run on shared storage")
    # VB exposes the directory. EmxClient.run checks this file on the EMX host.
    gds = PurePosixPath(remote_path(result.remote_run_dir)) / "output.gds"
    return {"gds_file": str(gds), "top_cell": cell,
            "source_oa": {"library": library, "cell": cell, "view": view}}


def q(value):
    return json.dumps(str(value), ensure_ascii=True)


def _skill(bridge, source):
    result = bridge.execute_skill(source, timeout=120)
    if not result.ok:
        raise RuntimeError(f"Virtuoso operation failed: {result.errors}; {result.output}")
    return result.output


def _read(bridge, source):
    from virtuoso_bridge.virtuoso.skill_output import parse_sexpr
    return parse_sexpr(_skill(bridge, source))


def inspect_view(bridge, library, cell, view):
    value = _read(bridge, f'''let((cv result)
      cv=dbOpenCellViewByType({q(library)} {q(cell)} {q(view)} "schematic" "r")
      unless(cv error("Cellview cannot be opened"))
      result=list(cv~>terminals~>name cv~>portOrder
        foreach(mapcar i cv~>instances
          list(i~>name i~>libName i~>cellName i~>xy i~>orient
            foreach(mapcar p i~>prop list(p~>name p~>value))
            foreach(mapcar it i~>instTerms list(it~>name it~>net~>name))))
        foreach(mapcar shape setof(s cv~>shapes !member(s~>objType '("label" "textDisplay")))
          list(shape~>objType shape~>lpp shape~>bBox shape~>points shape~>width)))
      dbClose(cv) result)''')
    return {"terminals": value[0], "port_order": value[1], "instances": value[2], "geometry": value[3]}


def _placement(snapshot):
    return sorted([row[:5] for row in snapshot["instances"]], key=lambda row: row[0])


def create_views(bridge, solve_report, fit_report, *, library=None, cell=None,
                 template_library="EMX_models", template_cell=None, template_view="new_schematic",
                 spar_view="EMX_spar", model_view="EMX_model", update_symbol=False):
    """Create fresh model views and reuse or explicitly update the common symbol.

    Existing model views are conflicts. Choose new view names to retain prior
    results. Failed operations retain their partial views for inspection.
    """
    started = time.perf_counter()
    timings = {}
    for report in (solve_report, fit_report):
        if report.get("data_validity") != "valid":
            raise ValueError("OA handoff requires valid solve and fit data")
    if fit_report.get("replay", {}).get("status") != "passed":
        raise ValueError("Replay the fitted model with Spectre before creating OA views")
    model_type = fit_report["model_type"]
    if template_cell is None:
        if model_type not in OA_TEMPLATES:
            raise ValueError(f"Specify template_cell for ModelGen type {model_type!r}")
        template_cell = OA_TEMPLATES[model_type]
    source = solve_report.get("source_oa") or {}
    library, cell = library or source.get("library"), cell or source.get("cell")
    if not library or not cell:
        raise ValueError("Direct GDS inputs require explicit target library and cell")
    if solve_report["ports"] != fit_report["ports"] or solve_report["reference_terminal"] != fit_report["reference_terminal"]:
        raise ValueError("Solve and fit interfaces differ")
    if fit_report.get("source_run") != solve_report["run"]["run_id"]:
        raise ValueError("Fit must reference the supplied solve run")
    if library == template_library:
        raise ValueError("Target and reference template libraries must differ")
    if len({spar_view, model_view, "layout", "symbol"}) != 4:
        raise ValueError("Use distinct model view names, excluding layout and symbol")
    ports = solve_report["ports"]
    reference = solve_report["reference_terminal"]
    terminals = [*ports, reference]
    s_file = remote_path(solve_report["artifacts"]["s"])
    model = fit_report["model"]
    template = inspect_view(bridge, template_library, template_cell, template_view)
    order = template["port_order"]
    if not order or len(order) != len(terminals) or set(order) != set(template["terminals"]):
        raise ValueError("Native template must declare a complete portOrder")
    kinds = {"res": "r", "cap": "c", "ind": "l", "mind": "k"}
    components = {row[0].lower(): row for row in template["instances"] if row[1] == "analogLib" and row[2] in kinds}
    if set(components) != set(model["components"]):
        raise ValueError(f"Template/model component mismatch: {sorted(set(components) ^ set(model['components']))}")
    for name, component in model["components"].items():
        if kinds[components[name][2]] != component["kind"]:
            raise ValueError(f"Template component type mismatch: {name}")
        if component["parameters"]:
            raise ValueError(f"Additional ModelGen component parameters require explicit mapping: {name}")
    exists = _read(bridge, f'''list(
      if(ddGetObj({q(library)} {q(cell)} {q(spar_view)}) t nil)
      if(ddGetObj({q(library)} {q(cell)} {q(model_view)}) t nil)
      if(ddGetObj({q(library)} {q(cell)} "symbol") t nil))''')
    if exists[0] or exists[1]:
        raise ValueError("Target model view already exists; choose a fresh view name")
    symbol_matches = False
    if exists[2]:
        actual = bridge.symbol.read_ports(library, cell)
        symbol_matches = {term["name"] for term in actual["terms"]} == set(terminals)
        if not symbol_matches and not update_symbol:
            raise ValueError("Existing symbol interface differs; set update_symbol=True to replace it")
    values = "list(" + " ".join(f"list({q(name)} {q(kinds[row[2]])} {q(format(model['components'][name]['value'], '.17g'))})" for name, row in components.items()) + ")"
    new_names = "list(" + " ".join(q(name) for name in terminals) + ")"
    # Two passes allow permutations of existing terminal names, as in the native interface.
    source = f'''let((source cv item inst mapping term oldName oldNet newName)
      source=dbOpenCellViewByType({q(template_library)} {q(template_cell)} {q(template_view)} "schematic" "r")
      cv=dbCopyCellView(source {q(library)} {q(cell)} {q(model_view)} nil nil nil)
      dbClose(source)
      unless(cv error("Template copy failed"))
      foreach(item {values}
        inst=car(setof(i cv~>instances lowerCase(i~>name)==car(item)))
        dbReplaceProp(inst cadr(item) "string" caddr(item)))
      mapping=nil
      foreach(oldName cv~>portOrder
        mapping=append(mapping list(list(oldName sprintf(nil "__eb_terminal_%d" length(mapping))))))
      foreach(item mapping
        term=dbFindTermByName(cv car(item))
        oldNet=term~>net~>name
        term~>name=cadr(item)
        foreach(fig term~>net~>figs foreach(child fig~>children
          when(child~>objType=="label" && member(child~>theLabel list(car(item) oldNet)) child~>theLabel=cadr(item)))))
      foreach((item newName) mapping {new_names}
        term=dbFindTermByName(cv cadr(item)) term~>name=newName
        foreach(fig term~>net~>figs foreach(child fig~>children
          when(child~>objType=="label" && child~>theLabel==cadr(item) child~>theLabel=newName))))
      dbReplaceProp(cv "portOrder" "ILList" {new_names})
      schCheck(cv) dbSave(cv) dbClose(cv) t)'''
    stamp = time.perf_counter()
    timings["preflight_seconds"] = stamp - started
    _skill(bridge, source)
    timings["model_create_seconds"] = time.perf_counter() - stamp
    stamp = time.perf_counter()
    imported = inspect_view(bridge, library, cell, model_view)
    if _placement(template) != _placement(imported) or sorted(map(repr, template["geometry"])) != sorted(map(repr, imported["geometry"])):
        raise RuntimeError("Imported model geometry differs from native template")
    if set(imported["terminals"]) != set(terminals) or imported["port_order"] != terminals:
        raise RuntimeError("Imported model interface verification failed")
    for row in imported["instances"]:
        if row[0].lower() in components:
            kind = kinds[row[2]]
            props = dict(row[5])
            if float(props[kind]) != model["components"][row[0].lower()]["value"]:
                raise RuntimeError(f"Parameter readback failed: {row[0]}")
    timings["model_verify_seconds"] = time.perf_counter() - stamp
    stamp = time.perf_counter()
    _skill(bridge, _nport_skill(library, cell, spar_view, terminals, s_file))
    timings["spar_create_seconds"] = time.perf_counter() - stamp
    stamp = time.perf_counter()
    spar = inspect_view(bridge, library, cell, spar_view)
    if set(spar["terminals"]) != set(terminals) or spar["port_order"] != terminals:
        raise RuntimeError("Nport interface verification failed")
    timings["spar_verify_seconds"] = time.perf_counter() - stamp
    stamp = time.perf_counter()
    if not symbol_matches:
        bridge.symbol.generate_from_schematic(library, cell, schematic_view=model_view,
                                              overwrite=bool(exists[2]))
    timings["symbol_seconds"] = time.perf_counter() - stamp
    timings["total_seconds"] = time.perf_counter() - started
    return {"library": library, "cell": cell, "views": [spar_view, model_view, "symbol"],
            "ports": terminals, "template": [template_library, template_cell, template_view],
            "geometry": "preserved", "parameters": "verified", "symbol": "reused" if symbol_matches else "generated",
            "accuracy": fit_report.get("accuracy", {"status": "not_assessed"}),
            "spar": spar, "model": imported, "timings": timings}


def _nport_skill(library, cell, view, terminals, s_file):
    names = "list(" + " ".join(q(name) for name in terminals) + ")"
    n = len(terminals) - 1
    return f'''let((cv master inst specialized net term pinMaster pos finish pinInst signalName names bb center)
      names={names}
      cv=dbOpenCellViewByType({q(library)} {q(cell)} {q(view)} "schematic" "w")
      master=dbOpenCellViewByType("analogLib" "nport" "symbol" "" "r")
      inst=dbCreateInst(cv master "NPORT0" 0:0 "R0")
      dbCreateProp(inst "p" "int" {n})
      dbCreateProp(inst "dataFile" "string" {q(s_file)})
      dbCreateProp(inst "datafmt" "string" "touchstone")
      dbCreateProp(inst "interp" "string" "linear")
      specialized=dbGetAnyInstSwitchMaster(inst "symbol")
      bb=specialized~>bBox center=(xCoord(car(bb))+xCoord(cadr(bb)))/2.0
      foreach(sig specialized~>terminals
        bb=car(sig~>pins)~>fig~>bBox
        pos=list((xCoord(car(bb))+xCoord(cadr(bb)))/2.0 (yCoord(car(bb))+yCoord(cadr(bb)))/2.0)
        finish=list(xCoord(pos)+if(xCoord(pos)<center -0.5 0.5) yCoord(pos))
        signalName=nth(if(substring(sig~>name 1 1)=="m" {n} atoi(substring(sig~>name 2))-1) names)
        net=dbFindNetByName(cv signalName)
        unless(net net=dbCreateNet(cv signalName) dbCreateTerm(net signalName "inputOutput"))
        schCreateWire(cv "draw" "direct" list(pos finish) 0.0 0.0 0.0)
        pinMaster=dbOpenCellViewByType("basic" "iopin" if(xCoord(pos)<center "symbolr" "symboll") "" "r")
        pinInst=dbCreateInst(cv pinMaster nil finish "R0") pinInst~>purpose="pin"
        if(signalName==nth({n} names) dbCreatePin(net pinInst) dbCreatePin(net pinInst signalName))
        dbCreateConnByName(net inst sig~>name)
        dbClose(pinMaster))
      dbCreateProp(cv "portOrder" "ILList" names)
      schCheck(cv) dbSave(cv) dbClose(master) dbClose(cv) t)'''

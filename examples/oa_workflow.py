"""Continue completed EB jobs through existing VB APIs.

Run from a directory containing your VB .env, in an environment with both
packages installed. All server artifact paths must be shared by both hosts.
"""

import argparse
import json
import time
from pathlib import Path

from emx_bridge import EmxClient
from emx_bridge.handoff import create_views
from emx_bridge.replay import replay
from virtuoso_bridge import SpectreSimulator, VirtuosoClient


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True)
    p.add_argument("--profile")
    p.add_argument("--vb-profile", required=True)
    p.add_argument("--solve", required=True)
    p.add_argument("--fit", required=True)
    p.add_argument("--library")
    p.add_argument("--cell")
    p.add_argument("--template-cell", help="Native RLCK template cell for OA generation")
    p.add_argument("--characterization", help="Optional device metrics; omitted means S parameters only")
    p.add_argument("--assessment", required=True, help="JSON file with band and tolerances")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--update-symbol", action="store_true")
    a = p.parse_args()
    settings = json.loads(Path(a.characterization).read_text()) if a.characterization else None
    assessment = json.loads(Path(a.assessment).read_text())
    bridge = VirtuosoClient.from_env(profile=a.vb_profile)
    sim = SpectreSimulator.from_env(profile=a.vb_profile, work_dir=a.output / "spectre", keep_remote_files=True)
    with bridge, EmxClient.from_config(a.config, profile=a.profile) as eb:
        timings = {}
        playback = replay(eb, sim, a.fit, work_dir=a.output, characterization=settings, assessment=assessment)
        if playback["status"] != "passed":
            raise RuntimeError(playback["errors"])
        solve, fit = eb.report(a.solve), eb.report(a.fit)
        imported = create_views(bridge, solve, fit, library=a.library, cell=a.cell,
                                template_cell=a.template_cell, update_symbol=a.update_symbol)
        (a.output / "oa.json").write_text(json.dumps(imported, indent=2))
        for view in imported["views"][:2]:
            package = a.output / "netlists" / view
            started = time.perf_counter()
            bridge.schematic.export_netlist(imported["library"], imported["cell"], package, view=view)
            timings[view + "_netlist_export_seconds"] = time.perf_counter() - started
            result = replay(eb, sim, a.fit, work_dir=a.output, characterization=settings, assessment=assessment,
                            circuit=(package / "netlist").read_text(), reference_terminal=solve["reference_terminal"], label=view)
            print(json.dumps({"view": view, "replay": result["status"], "accuracy": result["accuracy"]}, indent=2))
            if result["status"] != "passed":
                raise RuntimeError(result["errors"])
            timings[view + "_replay"] = result["timings"]
        timings["native_model_replay"] = playback["timings"]
        timings["oa_create"] = imported["timings"]
        (a.output / "timings.json").write_text(json.dumps(timings, indent=2))


if __name__ == "__main__":
    main()

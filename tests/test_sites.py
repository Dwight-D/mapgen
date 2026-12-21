"""`mapgen sites` (mapgen/sites.py): the build-site check over a synthetic export bundle."""
import json
import os

import numpy as np
from PIL import Image

from mapgen import sites
from mapgen.__main__ import main

SIZE = [256.0, 200.0]   # non-square: cells are 1.0 x 0.78 m at res 256
RES = 256
HMAX = 100.0


def _sq(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _region(rid, rtype, outer):
    return {"id": rid, "type": rtype, "label": None, "height": 0.0, "scatter": False, "water_surface": None,
            "polygons": [{"outer": outer, "holes": []}]}


def _bundle(d, regions, lines, heights):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump({"name": "t", "size": SIZE, "height_max": HMAX, "heightmap_res": RES}, f)
    with open(os.path.join(d, "regions.json"), "w") as f:
        json.dump(regions, f)
    with open(os.path.join(d, "lines.json"), "w") as f:
        json.dump(lines, f)
    u16 = np.clip(np.rint(heights / HMAX * 65535.0), 0, 65535).astype(np.uint16)
    Image.fromarray(u16[::-1], mode="I;16").save(os.path.join(d, "heightmap.png"))   # png row 0 = north


def _heights():
    """Flat 20 m, except a 20 deg ramp for x >= 180 m."""
    xs = (np.arange(RES) + 0.5) * SIZE[0] / RES
    h = np.full((RES, RES), 20.0)
    h[:, xs >= 180] += (xs[xs >= 180] - 180) * np.tan(np.radians(20))
    return h


def test_sites_pass_fail_and_clearance(tmp_path):
    d = str(tmp_path / "export")
    regions = [
        _region("build_flat", "plateau", _sq(20, 20, 90, 90)),       # 70 m flat square -> pass
        _region("build_road", "plateau", _sq(100, 20, 170, 90)),     # a road down the middle -> best ~31 m, fail
        _region("build_ramp", "plateau", _sq(180, 100, 250, 170)),   # 20 deg ramp -> no flat cell, fail
        _region("wood", "forest", _sq(20, 100, 170, 190)),           # not a site
    ]
    lines = [{"id": "road", "type": "road", "width": 4.0, "points": [[135.0, 0.0, 20.0], [135.0, 200.0, 20.0]]}]
    _bundle(d, regions, lines, _heights())
    rows = {r["id"]: r for r in sites.check_sites(d)}
    assert set(rows) == {"build_flat", "build_road", "build_ramp"}
    flat, road, ramp = rows["build_flat"], rows["build_road"], rows["build_ramp"]
    assert flat["pass"] and 66 <= flat["square"] <= 71 and flat["slope_p90"] < 0.5
    assert abs(flat["centre"][0] - 55) < 2 and abs(flat["centre"][1] - 55) < 2 and flat["height"] == 20.0
    assert not road["pass"] and 25 <= road["square"] <= 32
    assert not ramp["pass"] and ramp["square"] == 0 and ramp["slope_p50"] > 19
    # exit codes: 1 while a site fails, 0 when every site passes
    assert main(["sites", str(tmp_path)]) == 1
    assert main(["sites", str(tmp_path), "--prefix", "build_flat"]) == 0
    assert main(["sites", str(tmp_path), "--prefix", "nothing_"]) == 1


def test_sites_json_and_missing_bundle(tmp_path, capsys):
    d = str(tmp_path / "export")
    _bundle(d, [_region("build_a", "plateau", _sq(20, 20, 90, 90))], [], _heights())
    assert main(["sites", d, "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["id"] == "build_a" and out[0]["pass"] is True
    assert main(["sites", str(tmp_path / "nope")]) == 1

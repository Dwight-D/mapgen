"""Build sites (mapgen/sites.py): the check over a synthetic export bundle, and the spec keys `build_site` and `staging`."""
import json
import os

import numpy as np
import pytest
from PIL import Image
from shapely.geometry import Point, box

from mapgen import build as buildmod
from mapgen import geometry, height, schema, sites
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


# --------------------------------------------------------------------- `build_site` and `staging` in a map spec

SPEC = """format_version: 1
name: sitetest
size: [1000, 1000]
seed: 1
terrain: {base_height: 20, relief: %(relief)s, detail: %(relief)s}
teams:
  A: {base: %(base)s%(staging)s}
  B: {base: [900, 900]}
output: {heightmap_res: 513}
regions:
  - {id: yard, type: plateau, shape: poly, rough: 0, height: 0, edge: 18, points: [[460, 460], [540, 460], [540, 540], [460, 540]]%(site)s}
"""


def _load(site="", staging="", base="[200, 200]", relief=0, extra=""):
    return schema.load_spec_text(SPEC % dict(site=site and ", build_site: " + site, relief=relief, base=base,
                                             staging=staging and ", staging: " + staging) + extra)


def _check(spec):
    geoms = geometry.build_geometries(spec)
    return geoms, sites.check_spec(spec, geoms, height.synthesize(spec, geoms))


ROAD = "lines:\n  - {id: lane, type: road, width: 4, path: [[500, 300], [500, 700]]}\n"      # splits the yard in two


def test_spec_build_site_defaults():
    _, (row,) = _check(_load("true"))
    assert row["id"] == "yard" and row["pass"] and 74 <= row["square"] <= 84
    assert (row["min_side"], row["max_slope"]) == (40, 5)
    assert row["staging"] is False and row["team"] is None
    assert _check(_load())[1] == []


def test_spec_build_site_own_limits():
    _, (row,) = _check(_load("true", extra=ROAD))
    assert not row["pass"] and 30 <= row["square"] <= 37
    assert any("yard" in w for w in sites.warnings([row]))
    _, (row,) = _check(_load("{min_side: 25}", extra=ROAD))
    assert row["pass"] and (row["min_side"], row["max_slope"]) == (25, 5)


def test_bundle_check_prefers_the_regions_own_limits(tmp_path):
    d = str(tmp_path / "export")
    yard = _region("yard", "plateau", _sq(20, 20, 50, 50))
    yard["build_site"] = {"min_side": 25.0, "max_slope": 5.0}
    _bundle(d, [yard, _region("build_b", "plateau", _sq(100, 20, 130, 50)), _region("pen", "plateau", _sq(20, 100, 90, 170))],
            [], _heights())
    rows = {r["id"]: r for r in sites.check_sites(d)}
    assert set(rows) == {"yard", "build_b"}
    assert rows["yard"]["pass"] and not rows["build_b"]["pass"]     # 30 m each: 25 m is enough for yard, 40 m is the default
    assert sites.check_sites(d, min_side=28)[1]["pass"]


@pytest.mark.parametrize("base", [[200, 200], [60, 60], [60, 500]])    # open ground, a corner, an edge
def test_staging_pad(base):
    spec = _load(staging="true", base=base, relief=8)
    pad = next(r for r in spec.regions if r.id == "build_a_staging")
    supply = next(p for p in spec.pois if p.id == "supply_a")
    assert spec.regions[0].id == "yard"         # generated features follow the written ones
    assert supply.type == "supply" and supply.team == "A"
    geoms, (row,) = _check(spec)
    geom = geoms.regions[pad.index]
    assert geom.within(box(0, 0, 1000, 1000))
    a, b = Point(base), Point(900, 900)
    assert geom.distance(a) < 90 and geom.distance(b) > 900
    assert row["id"] == "build_a_staging" and row["staging"] is True and row["team"] == "A" and row["pass"]
    assert geom.buffer(5).contains(Point(supply.at))


def test_staging_mapping():
    spec = _load(staging="{at: [300, 150], r: 60, supply: false}")
    geoms, (row,) = _check(spec)
    assert abs(row["centre"][0] - 300) < 12 and abs(row["centre"][1] - 150) < 12 and row["extent"][0] > 100
    assert spec.pois == []
    spec = _load(staging="{at: [300, 150], supply: [320, 150]}")
    assert [(p.id, tuple(p.at)) for p in spec.pois] == [("supply_a", (320, 150))]
    assert [r.id for r in _load(staging="false").regions] == ["yard"]


def test_build_exports_the_sites(tmp_path):
    def build(text):
        path = tmp_path / "m.yaml"
        path.write_text(text, encoding="utf-8")
        buildmod.build(str(path), str(tmp_path / "out"))
        root = tmp_path / "out" / "sitetest"
        return root, json.loads((root / "report.json").read_text(encoding="utf-8"))

    plain = dict(relief=0, base="[200, 200]", staging="", site="")
    root, rep = build(SPEC % dict(plain, site=", build_site: true, facing: 90, wall_height: 9", staging=", staging: true"))
    rows = json.loads((root / "export" / "build_sites.json").read_text(encoding="utf-8"))
    assert [(r["id"], r["staging"], r["team"], r["pass"]) for r in rows] == [
        ("yard", False, None, True), ("build_a_staging", True, "A", True)]
    assert abs(rows[0]["x"] - 500) < 2 and abs(rows[0]["z"] - 500) < 2 and rows[0]["square"]["side"] >= 40
    regions = {r["id"]: r for r in json.loads((root / "export" / "regions.json").read_text(encoding="utf-8"))}
    assert regions["yard"]["build_site"] == {"min_side": 40, "max_slope": 5}
    assert regions["yard"]["facing"] == 90 and regions["yard"]["wall_height"] == 9 and "cliffiness" not in regions["yard"]
    assert [r["id"] for r in rep["build_sites"]] == ["yard", "build_a_staging"]
    assert [r["id"] for r in rep["toolkit_zones"]] == ["yard"]
    md = (root / "report.md").read_text(encoding="utf-8")
    assert "## Build sites" in md and "## Toolkit zones" in md
    # the same map without sites leaves none of it behind
    root, rep = build(SPEC % plain)
    assert not (root / "export" / "build_sites.json").exists()
    assert "build_sites" not in rep and "toolkit_zones" not in rep

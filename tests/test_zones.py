"""Toolkit-zone rules (mapgen/zones.py, MAPGEN_SPEC.md 4.2) and height.slope_at, over hand-made relief."""
import numpy as np
import pytest

from mapgen import geometry, height, schema, zones

SPEC = """format_version: 1
name: zonetest
size: [1000, 1000]
seed: 1
terrain: {base_height: 20, relief: 0, detail: 0, height_max: 200}
teams:
  A: {base: [100, 100]}
  B: {base: [900, 900]}
output: {heightmap_res: 513}
auto_crossings: false
regions:
%s
lines:
%s
"""
FACE = "  - {id: face, type: field, shape: poly, rough: 0, points: [[300, 400], [%d, 400], [%d, 600], [300, 600]], %s}"
FAR_TRAIL = "  - {id: way, type: trail, path: [[700, 100], [700, 900]]}"
NEAR_TRAIL = "  - {id: way, type: trail, path: [[432, 100], [432, 900]]}"      # 12 m east of the zone


def _setup(regions, lines=FAR_TRAIL, relief=None):
    spec = schema.load_spec_text(SPEC % (regions, lines))
    geoms = geometry.build_geometries(spec)
    hm = height.synthesize(spec, geoms)
    if relief is not None:
        col = np.arange(hm.grid.cols) + 0.5
        x = col * hm.grid.cell_size_x
        hm.h = np.tile(relief(x).astype(np.float32), (hm.grid.rows, 1))
    return spec, geoms, hm


def _escarpment(x):
    """West to east: a 110 m top, 20 m down to x = 300, then a 30 degree face down to x = 420, then level."""
    foot = 90 - 120 * np.tan(np.radians(30))
    return np.interp(x, [200, 300, 420], [110, 90, foot])


def _failed(row):
    return [c["rule"] for c in row["checks"] if not c["ok"]]


def test_zone_that_meets_every_rule():
    (row,) = zones.check_spec(*_setup(FACE % (420, 420, "facing: 90"), relief=_escarpment))
    assert row["id"] == "face" and row["pass"] and _failed(row) == []
    vals = {c["rule"]: c["value"] for c in row["checks"]}
    assert vals["area"] == pytest.approx(2.4, abs=0.02)
    assert vals["below summit"] == pytest.approx(20, abs=1.5)
    assert vals["clearance"] == pytest.approx(280, abs=2)
    assert vals["facing band"] >= 100
    assert zones.warnings([row]) == []


@pytest.mark.parametrize("east,keys,lines,rule", [
    (420, "facing: 270", FAR_TRAIL, "facing band"),     # the face looks east
    (420, "facing: 90", NEAR_TRAIL, "clearance"),
    (345, "cliffiness: 0.5", FAR_TRAIL, "area"),        # 45 x 200 m = 0.9 ha
])
def test_one_broken_rule_fails_alone(east, keys, lines, rule):
    (row,) = zones.check_spec(*_setup(FACE % (east, east, keys), lines, _escarpment))
    assert not row["pass"] and _failed(row) == [rule]
    (warning,) = zones.warnings([row])
    assert "face" in warning and rule in warning


def test_zone_at_the_summit_fails():
    (row,) = zones.check_spec(*_setup(FACE % (420, 420, "wall_height: 9"), relief=lambda x: np.interp(x, [300, 420], [90, 20])))
    assert _failed(row) == ["below summit"]


def test_regions_without_toolkit_keys_are_no_zones():
    assert zones.check_spec(*_setup(FACE % (420, 420, "label: Face"))) == []


@pytest.mark.parametrize("path,ok", [
    ("[[100, 500], [900, 500]]", False),
    ("[[100, 500], [300, 500], [400, 600], [500, 400], [600, 600], [700, 400], [800, 500], [900, 500]]", True),
])
def test_gorge_checks_only_the_rivers_sinuosity(path, ok):
    gorge = "  - {id: gorge, type: field, shape: poly, rough: 0, points: [[300, 300], [800, 300], [800, 700], [300, 700]], preset: gorge}"
    (row,) = zones.check_spec(*_setup(gorge, "  - {id: beck, type: river, width: 12, meander: 0, path: %s}" % path))
    (check,) = row["checks"]
    assert check["need"] == 1.3 and check["ok"] is ok and row["pass"] is ok


def test_slope_at():
    _, _, hm = _setup(FACE % (420, 420, "facing: 90"))
    X, Y = hm.grid.to_world(*np.meshgrid(np.arange(hm.grid.cols) + 0.5, np.arange(hm.grid.rows) + 0.5))
    for gx, gy, facing in ((-0.1, 0, 90), (0.1, 0, 270), (0, -0.1, 0), (0, 0.1, 180), (-0.1, -0.1, 45)):
        hm.h = (100 + gx * (X - 500) + gy * (Y - 500)).astype(np.float32)
        slope, aspect = height.slope_at(hm, 480, 530)
        assert slope == pytest.approx(np.degrees(np.arctan(np.hypot(gx, gy))), abs=0.05)
        assert abs((aspect - facing + 180) % 360 - 180) < 0.5
    hm.h = np.full_like(hm.h, 50)
    assert height.slope_at(hm, 480, 530) == (0.0, None)

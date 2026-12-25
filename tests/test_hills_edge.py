"""`edge` and `edge_side` on hills regions (MAPGEN_SPEC.md 4.2, 6.2): steep flanks, all round or on one side."""
import math

import numpy as np
import pytest

from mapgen import geometry, height, schema

SPEC = """format_version: 1
name: hilltest
size: [1000, 1000]
seed: 1
terrain: {base_height: 20, relief: 0, detail: 0, height_max: 200}
teams:
  A: {base: [60, 60]}
  B: {base: [940, 940]}
output: {heightmap_res: 513}
regions:
  - {id: knoll, type: hills, shape: blob, at: [500, 500], r: 220, rough: 0, warp: 0, height: 60%s}
"""


def _heights(keys=""):
    spec = schema.load_spec_text(SPEC % keys)
    return height.synthesize(spec, geometry.build_geometries(spec))


def _steepest(hm, bearing):
    """The steepest ground on the flank toward a compass bearing, over a fan of rays from the hill's centre."""
    return max(height.slope_at(hm, 500 + d * math.sin(math.radians(b)), 500 + d * math.cos(math.radians(b)))[0]
               for b in range(bearing - 20, bearing + 21, 10) for d in range(100, 340, 5))


@pytest.fixture(scope="module")
def plain():
    return _heights()


def test_edge_steepens_every_flank(plain):
    steep = _heights(", edge: 50")
    for b in (0, 90, 180, 270):
        assert _steepest(steep, b) > 1.4 * _steepest(plain, b)
    assert 20 <= max(_steepest(steep, b) for b in (0, 90, 180, 270)) <= 33     # about 28 degrees by the spec's estimate


@pytest.mark.parametrize("side", [0, 90, 225])
def test_edge_side_steepens_only_that_flank(plain, side):
    one = _heights(", edge: 50, edge_side: %d" % side)
    assert _steepest(one, side) > 1.4 * _steepest(plain, side)
    assert _steepest(one, side + 180) == pytest.approx(_steepest(plain, side + 180), abs=0.01)


def test_default_edge_is_120(plain):
    assert np.array_equal(_heights(", edge: 120").h, plain.h)


def test_unset_keys_stay_none():
    r = schema.load_spec_text(SPEC % "").regions[0]
    assert r.edge is None and r.edge_side is None

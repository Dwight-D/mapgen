"""noise_origin: a map shifted by (dx, dy) with noise_origin [dx, dy] keeps its outlines and relief."""
import numpy as np
import pytest
from scipy import ndimage

from mapgen import geometry, height, schema

SPEC = """
format_version: 1
name: noise_origin_probe
size: [%(size)d, %(size)d]
seed: 7
%(origin)s
terrain: { base_height: 30, height_max: 100, relief: 6, relief_scale: 150, detail: 2, detail_scale: 50 }
teams:
  A: { base: [%(ax)d, %(ay)d] }
  B: { base: [%(bx)d, %(by)d] }
regions:
  - { id: wood, type: forest, shape: blob, at: [%(cx)d, %(cy)d], r: 60, rough: 0.4, warp: 12, fragment: 0.2, fragment_scale: 40 }
"""
SHIFT = 128


def load(shift=0, origin=None):
    d = dict(size=512 + 2 * shift, ax=100 + shift, ay=100 + shift, bx=412 + shift, by=412 + shift,
             cx=256 + shift, cy=256 + shift, origin="" if origin is None else "noise_origin: %s" % (origin,))
    return schema.load_spec_text(SPEC % d)


def wood(spec):
    return geometry.build_geometries(spec).regions[0]


def moved_difference(a, b):
    from shapely.affinity import translate
    return translate(a, SHIFT, SHIFT).symmetric_difference(b).area / a.area


def test_shifted_region_keeps_its_outline():
    assert moved_difference(wood(load()), wood(load(SHIFT, [SHIFT, SHIFT]))) < 0.01


def test_shift_without_noise_origin_changes_the_outline():
    assert moved_difference(wood(load()), wood(load(SHIFT))) > 0.03


def test_default_is_zero():
    assert load().noise_origin == (0.0, 0.0)
    assert wood(load()).equals(wood(load(origin=[0, 0])))


def heights(spec, pts):
    """Terrain height (m) at map points, bilinear."""
    hm = height.synthesize(spec, geometry.build_geometries(spec))
    col, row = hm.grid.to_pixel(pts[:, 0], pts[:, 1])
    return ndimage.map_coordinates(hm.h, [row - 0.5, col - 0.5], order=1, mode="nearest")


def test_shifted_map_keeps_its_relief():
    g = np.linspace(60, 452, 40)     # inside the old map, away from its edges
    pts = np.stack(np.meshgrid(g, g), -1).reshape(-1, 2)
    before = heights(load(), pts)
    assert np.abs(heights(load(SHIFT, [SHIFT, SHIFT]), pts + SHIFT) - before).max() < 0.1
    assert np.abs(heights(load(SHIFT), pts + SHIFT) - before).max() > 0.5


@pytest.mark.parametrize("bad", ["5", "[1]", "[1, x]", "[1, 2, 3]"])
def test_bad_value_is_an_error(bad):
    with pytest.raises(Exception, match="noise_origin"):
        load(origin=bad)

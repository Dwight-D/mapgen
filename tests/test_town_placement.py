"""Town layout: placement off the map centre and the absolute `radius` (design: mapgen/TOWN_SPEC.md section 6)."""
import json
import math

import pytest
from shapely.geometry import Point, Polygon

from mapgen import town
from mapgen.town.params import ParamError
from test_cli_exit_codes import run

GENS = ["radial", "voronoi", "organic", "grid"]
SIZE = (2400, 2000)
CENTRE = (700, 1300)        # far enough from the map centre (1200, 1000) that a town built there cannot pass for this one
R = 210


def _gen(gen, seed=3, size=SIZE, centre=CENTRE, **params):
    params.setdefault("radius", R)
    return town.generate(gen, seed, size, params, "wend", centre)


@pytest.mark.parametrize("gen", GENS)
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 8])       # voronoi seeds 2, 4 and 8 drop cells that do not join the plaza
def test_town_lies_round_the_requested_centre(gen, seed):
    s = _gen(gen, seed)
    foot = Polygon(s.footprint)
    assert foot.contains(Point(CENTRE))
    assert foot.centroid.distance(Point(CENTRE)) < 0.4 * R
    assert 0.55 * R < math.sqrt(foot.area / math.pi) < 1.3 * R
    assert town.check(s) == []
    assert town.check_determinism(s) == []
    assert town.Settlement.from_json(s.to_json()).to_json() == s.to_json()


def test_voronoi_radius_holds_when_cells_are_dropped():
    for seed in range(1, 31):
        foot = Polygon(_gen("voronoi", seed).footprint)
        assert foot.centroid.distance(Point(CENTRE)) < 0.05 * R, seed
        assert math.sqrt(foot.area / math.pi) == pytest.approx(R, rel=0.03), seed


@pytest.mark.parametrize("gen", GENS)
def test_radius_does_not_depend_on_the_map_size(gen):
    small = Polygon(_gen(gen, size=(1400, 1400), centre=(700, 700)).footprint)
    large = Polygon(_gen(gen, size=(4000, 3000), centre=(700, 700)).footprint)
    assert large.area == pytest.approx(small.area, rel=0.05)


@pytest.mark.parametrize("gen,frac", [("radial", "radius_frac"), ("voronoi", "radius_frac"), ("organic", "radius_frac"),
                                      ("grid", "extent_frac")])
def test_radius_replaces_the_fraction(gen, frac):
    s = _gen(gen)
    assert s.params["radius"] == R and frac not in s.params
    with pytest.raises(ParamError, match="radius"):
        _gen(gen, **{frac: 0.5})


@pytest.mark.parametrize("radius", [59, 0, -100, "wide"])
def test_bad_radius(radius):
    with pytest.raises(ParamError, match="radius"):
        _gen("voronoi", radius=radius)


@pytest.mark.parametrize("gen", GENS)
def test_centre_outside_the_map(gen):
    for centre in ((-1, 500), (500, 2001)):
        with pytest.raises(ParamError, match="centre"):
            _gen(gen, centre=centre)


@pytest.mark.parametrize("gen", ["radial", "voronoi", "grid"])
def test_town_near_the_map_edge_is_shrunk(gen):
    s = _gen(gen, centre=(150, 1000))
    x0, y0, x1, y1 = Polygon(s.footprint).bounds
    assert x0 >= 9.99 and y0 >= 9.99 and x1 <= SIZE[0] - 9.99 and y1 <= SIZE[1] - 9.99
    assert Polygon(s.footprint).area < Polygon(_gen(gen).footprint).area
    assert town.check(s) == [] and town.check_determinism(s) == []


def test_organic_near_the_map_edge_is_rejected():
    with pytest.raises(town.GenerationError):
        _gen("organic", centre=(100, 1000))


def test_organic_keeps_the_requested_centre_as_origin():
    s = _gen("organic")
    assert list(s.origin) == list(CENTRE)
    off = math.hypot(s.centre[0] - CENTRE[0], s.centre[1] - CENTRE[1])
    assert off == pytest.approx(s.params["hub_offset"] * R, abs=0.1)
    assert json.loads(s.to_json())["origin"] == list(CENTRE)
    # a town on the map centre has no origin key, given or defaulted
    mid = _gen("organic", centre=(1200, 1000))
    assert "origin" not in json.loads(mid.to_json())
    assert mid.to_json() == _gen("organic", centre=None).to_json()


def test_cli_centre_and_radius(tmp_path):
    out = tmp_path / "wend"
    args = ["town", "generate", "voronoi", "--seed", 31, "--size", 2400, 2000, "--param", "radius=210", "--out", out]
    rc, stdout, err = run(*(args + ["--centre", 1190, 1090]))
    assert rc == 0, stdout + err
    d = json.loads((out / "settlement.json").read_text(encoding="utf-8"))
    assert d["centre"] == [1190, 1090] and d["params"]["radius"] == 210
    assert run("town", "check", out / "settlement.json")[0] == 0
    rc, stdout, _ = run(*(args + ["--centre", 2500, 1090]))
    assert rc == 1 and "centre" in stdout

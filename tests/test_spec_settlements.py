"""The spec's `settlements` section (MAPGEN_SPEC.md 4.10) and the region keys `kind` and `tags` (4.2)."""
import json

import pytest

from mapgen import build as buildmod
from mapgen import export_landcover, schema, town

SPEC = """format_version: 1
name: embedtest
size: [1200, 1200]
seed: 1
teams:
  A: {base: [60, 60]}
  B: {base: [1140, 1140]}
%(points)s
settlements:
  - {id: wend, generator: voronoi, seed: 31, centre: [620, 580], params: {radius: %(radius)s, gates: 4, citadel: false}}
%(more)s
regions:
  - {id: farm, type: field, shape: blob, at: [250, 900], r: 60, kind: farmstead, tags: [lowfold, tenant]}
  - {id: wood, type: forest, shape: blob, at: [900, 250], r: 60}
lines:
  - {id: south_road, type: road, path: [base_A, wend_gate_0]}
output: {heightmap_res: 513, splat_res: 512}
"""


def _text(radius=180, points="", more=""):
    return SPEC % dict(radius=radius, points=points, more=more)


def _errors(text):
    with pytest.raises(schema.SpecError) as e:
        schema.load_spec_text(text)
    return e.value.errors


@pytest.fixture(scope="module")
def spec():
    return schema.load_spec_text(_text())


@pytest.fixture(scope="module")
def wend():
    """The same town from the generator itself."""
    return town.generate("voronoi", 31, (1200, 1200), {"radius": 180, "gates": 4, "citadel": False}, "wend", (620, 580))


def test_generated_features_follow_the_written_ones(spec, wend):
    assert spec.settlements[0].to_json() == wend.to_json()
    assert [r.id for r in spec.regions[:2]] == ["farm", "wood"] and spec.lines[0].id == "south_road"
    districts = {d.id: d.kind for d in wend.districts}
    generated = spec.regions[2:]
    assert {r.id: r.kind for r in generated if r.id in districts} == districts
    assert all(r.tags == ["wend"] for r in generated)
    assert {g.id for g in wend.gates} <= set(spec.points)
    assert {r.id for r in wend.roads} <= {ln.id for ln in spec.lines}
    assert "farm" not in spec.generated and set(districts) <= set(spec.generated)


def test_written_road_ends_on_the_generated_gate(spec, wend):
    gate = next(g for g in wend.gates if g.id == "wend_gate_0")
    assert tuple(spec.lines[0].path[-1]) == pytest.approx(tuple(gate.at), abs=0.01)


def test_loading_twice_gives_equal_specs(spec):
    for clear in (False, True):
        if clear:
            schema._SETTLEMENT_CACHE.clear()
        again = schema.load_spec_text(_text())
        for sect in ("regions", "lines", "crossings", "pois", "points", "settlement_params", "generated"):
            assert getattr(again, sect) == getattr(spec, sect), sect
        assert again.settlements[0].to_json() == spec.settlements[0].to_json()


def test_defaults():
    text = _text(more="").replace("seed: 31, centre: [620, 580], ", "")
    s = schema.load_spec_text(text).settlements[0]
    assert s.seed == 1 and list(s.centre) == [600, 600]


def test_two_towns_on_a_wide_map():
    text = _text(more="  - {id: holm, generator: radial, centre: [4200, 3900], params: {radius: 150}}\n")
    text = text.replace("size: [1200, 1200]", "size: [5000, 5000]")     # wider than any single town needs
    spec = schema.load_spec_text(text)
    assert [s.id for s in spec.settlements] == ["wend", "holm"]
    assert {t for r in spec.regions for t in r.tags} == {"lowfold", "tenant", "wend", "holm"}


@pytest.mark.parametrize("text,start", [
    (_text(radius=5), "settlements[0].params.radius:"),
    (_text(more="  - {id: holm, generator: spiral}\n"), "settlements[1]"),
    (_text(more="  - {id: holm, generator: radial, centre: [1300, 20]}\n"), "settlements[1].centre"),
    (_text(more="  - {generator: radial}\n"), "settlements[1]"),
], ids=["param", "generator", "centre", "no_id"])
def test_errors_name_the_entry(text, start):
    assert any(e.startswith(start) for e in _errors(text))


def test_generated_point_already_in_points():
    errors = _errors(_text(points="points:\n  wend_gate_0: [10, 10]\n"))
    assert any(e.startswith("settlements[0]") and "wend_gate_0" in e for e in errors)


@pytest.mark.parametrize("old,new,key", [("kind: farmstead", "kind: Farm Stead", "kind"), ("kind: farmstead", "kind: [a]", "kind"),
                                         ("tags: [lowfold, tenant]", "tags: lowfold", "tags"),
                                         ("tags: [lowfold, tenant]", "tags: [Low Fold]", "tags")])
def test_bad_kind_and_tags(old, new, key):
    assert any(e.startswith("regions[0].%s:" % key) for e in _errors(_text().replace(old, new)))


def test_build_exports_the_town_kinds_and_tags(tmp_path, wend):
    path = tmp_path / "m.yaml"
    path.write_text(_text(), encoding="utf-8")
    # a settlement file beside the spec is not read when the spec has the section
    (tmp_path / "m.settlement.json").write_text(town.generate("radial", 1, (1200, 1200), {}, "stray").to_json(), encoding="utf-8")
    buildmod.build(str(path), str(tmp_path / "out"))
    d = tmp_path / "out" / "embedtest" / "export"

    def load(name):
        return json.loads((d / name).read_text(encoding="utf-8"))
    (st,) = load("settlements.json")["settlements"]
    assert st["id"] == "wend" and {x["id"] for x in st["districts"]} == {x.id for x in wend.districts}
    for doc in (load("regions.json"), load("spec.resolved.json")["regions"]):
        by_id = {r["id"]: r for r in doc}
        assert by_id["farm"]["kind"] == "farmstead" and by_id["farm"]["tags"] == ["lowfold", "tenant"]
        assert "kind" not in by_id["wood"] and "tags" not in by_id["wood"]
        assert all(by_id[x.id]["kind"] == x.kind and by_id[x.id]["tags"] == ["wend"] for x in wend.districts)
    cells = export_landcover.landcover_doc("embedtest", [1200.0, 1200.0], load("regions.json"), load("lines.json"),
                                           load("pois.json"), margin=2.0)["cells"]
    farm = next(c["attrs"] for c in cells if c["attrs"]["landCover"] == "field")
    assert farm["kind"] == "farmstead" and farm["tags"] == "lowfold,tenant"
    keepouts = [c["attrs"] for c in cells if c["attrs"]["landCover"] == "keepout" and c["attrs"].get("source") == "town"]
    assert keepouts and all(a["tags"] == "wend" and a["kind"] for a in keepouts)

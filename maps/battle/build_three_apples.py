"""Regenerate three_apples.yaml: python maps/battle/build_three_apples.py  (run from tools/mapgen).

Generates the walled town Marrowgate (voronoi generator, seed 52, sid `mar`; radius_frac 0.30 gives a town about 210 m
across) in its own 640 x 640 m frame, centred on (470, 470), and moves it by SHIFT into the 832 x 832 m map frame, where
its centre is (598, 598). The generator's streets depend on the frame it runs in, so SIZE and SHIFT place the town, not
the generator arguments. Writes the settlement sidecar
`three_apples.settlement.json` (read by `mapgen build` for export/settlements.json) and merges the town's spec fragment
into `src/three_apples.base.yaml` -> `three_apples.yaml`. Edit terrain in the base file; the generated spec is
overwritten. The town's feature ids all start with `mar_`; its gates are `mar_gate_0` (north-east postern),
`mar_gate_1` (north-west), `mar_gate_2` (south-west), `mar_gate_3` (south-east). The base file carries its own points
`marrowgate_gate_ne/nw/sw/se` at the same coordinates (so it validates on its own) and its roads end on them; this
script asserts they match, and that `obj_marrowgate` sits on the generated square `mar_plaza`.
"""
import os
import re
import sys

sys.path.insert(0, os.getcwd())
from mapgen.town import check, emit_spec, generate, render_png  # noqa: E402
from mapgen.town.embed import merge  # noqa: E402
from mapgen.town.model import Settlement  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "three_apples"
TOWN = dict(gen="voronoi", seed=52, sid="mar", size=(640.0, 640.0), centre=(470.0, 470.0),
            params=dict(warp="0.2", radius_frac="0.30", gates="4", citadel="false", lloyd="3", patches="24",
                        min_district_area="1000", jitter="0.1", merge_prob="0", cell_warp="0.02", centre_bias="1.2"))
SHIFT, SIZE = (128, 128), (832.0, 832.0)    # town frame -> map frame, map size (m)
GATES = {"marrowgate_gate_ne": "mar_gate_0", "marrowgate_gate_nw": "mar_gate_1", "marrowgate_gate_sw": "mar_gate_2",
         "marrowgate_gate_se": "mar_gate_3"}


def _num(v):
    return repr(float(v)) if v != int(v) else "%d.0" % v


def translated(s, dx, dy, size):
    """The settlement moved by (dx, dy) into a map of `size`: every coordinate; normals, sizes and lengths stay."""
    d = s.to_dict()

    def mv(p):
        return [round(p[0] + dx, 2), round(p[1] + dy, 2)]
    d["size"], d["centre"], d["footprint"] = list(size), mv(d["centre"]), [mv(p) for p in d["footprint"]]
    for k, f in (("districts", "polygon"), ("roads", "polyline"), ("walls", "polyline")):
        for it in d[k]:
            it[f] = [mv(p) for p in it[f]]
    for w in d["walls"]:
        if "towers" in w:
            w["towers"] = [mv(p) for p in w["towers"]]
    for it in d["gates"] + d["landmarks"] + d["graph"]["nodes"]:
        it["at"] = mv(it["at"])
    return Settlement.from_dict(d)


def main():
    s = generate(TOWN["gen"], TOWN["seed"], TOWN["size"], TOWN["params"], TOWN["sid"], TOWN["centre"])
    s = translated(s, SHIFT[0], SHIFT[1], SIZE)
    errs = check(s)
    assert not errs, errs
    with open(os.path.join(HERE, "src", "%s.base.yaml" % NAME), encoding="utf-8") as f:
        base = f.read()
    # the base names its own gate points (so it loads on its own); they must sit exactly on the generated gates
    gates = {g.id: g.at for g in s.gates}
    for own, gid in GATES.items():
        line = "  %s: [%s, %s]" % (own, _num(gates[gid][0]), _num(gates[gid][1]))
        assert line in base, "base point %s must be %s (generated %s)" % (own, line.strip(), gid)
    frag = emit_spec(s)
    plaza = re.search(r"id: mar_plaza, type: landmark, at: \[([-0-9.]+), ([-0-9.]+)\]", frag)
    obj = "id: obj_marrowgate, type: capture, at: [%s, %s]" % (plaza.group(1), plaza.group(2))
    assert obj in base, "obj_marrowgate must sit on mar_plaza (%s, %s)" % (plaza.group(1), plaza.group(2))
    spec = merge(base, [frag])
    with open(os.path.join(HERE, "%s.yaml" % NAME), "w", encoding="utf-8", newline="\n") as f:
        f.write(spec)
    with open(os.path.join(HERE, "%s.settlement.json" % NAME), "w", encoding="utf-8", newline="\n") as f:
        f.write(s.to_json())
    os.makedirs(os.path.join(HERE, "preview"), exist_ok=True)
    render_png(s).save(os.path.join(HERE, "preview", "%s_town.png" % NAME))
    print("%s: %d districts, gates %s" % (NAME, len(s.districts),
                                         ", ".join("%s %s" % (g.id, g.at) for g in s.gates)))


if __name__ == "__main__":
    main()

"""Regenerate wendholm_vale.yaml: python maps/battle/build_wendholm_vale.py  (run from tools/mapgen).

Generates the walled town Wendholm (voronoi generator, seed 31, centred on (1190, 1090); the settlement `size` is a
1420 x 1320 m frame whose margins around that centre cap the town at about 420 m across), writes the settlement
sidecar `wendholm_vale.settlement.json` (read by `mapgen build` for export/settlements.json) and merges the town's spec
fragment into `src/wendholm_vale.base.yaml` -> `wendholm_vale.yaml`. Edit terrain in the base file; the generated spec
is overwritten. The town's feature ids all start with `wend_`; its gates are `wend_gate_0` (east), `wend_gate_1`
(north), `wend_gate_2` (west), `wend_gate_3` (south). The base file carries its own points `wendholm_gate_e/n/w/s` at
the same coordinates (so it validates on its own) and its roads end on them; this script asserts they match.
"""
import os
import sys

sys.path.insert(0, os.getcwd())
from mapgen.town import check, emit_spec, generate, render_png  # noqa: E402
from mapgen.town.embed import merge  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "wendholm_vale"
TOWN = dict(gen="voronoi", seed=31, sid="wend", size=(1420.0, 1320.0), centre=(1190.0, 1090.0),
            params=dict(layers="organic-mixed", warp="0.3", radius_frac="0.9", gates="4", citadel="false",
                        lloyd="3", patches="22", jitter="0.2", merge_prob="0", cell_warp="0.03"))
GATES = {"wendholm_gate_e": "wend_gate_0", "wendholm_gate_n": "wend_gate_1", "wendholm_gate_w": "wend_gate_2",
         "wendholm_gate_s": "wend_gate_3"}


def _num(v):
    return repr(float(v)) if v != int(v) else "%d.0" % v


def main():
    s = generate(TOWN["gen"], TOWN["seed"], TOWN["size"], TOWN["params"], TOWN["sid"], TOWN["centre"])
    errs = check(s)
    assert not errs, errs
    with open(os.path.join(HERE, "src", "%s.base.yaml" % NAME), encoding="utf-8") as f:
        base = f.read()
    # the base names its own gate points (so it loads on its own); they must sit exactly on the generated gates
    gates = {g.id: g.at for g in s.gates}
    for own, gid in GATES.items():
        line = "  %s: [%s, %s]" % (own, _num(gates[gid][0]), _num(gates[gid][1]))
        assert line in base, "base point %s must be %s (generated %s)" % (own, line.strip(), gid)
    spec = merge(base, [emit_spec(s)])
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

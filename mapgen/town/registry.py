"""Generator registry and the public `generate` entry point (design: mapgen/TOWN_SPEC.md section 6)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import fort, gen_grid, gen_organic, gen_radial, gen_voronoi, layers, layers_params, warp, water
from .model import Settlement, pt
from .params import ParamDef, ParamError, resolve

DEFAULT_SIZE = (1000.0, 1000.0)
MIN_SIZE, MAX_SIZE = 400.0, 20000.0      # m, the map side; the upper limit is the spec's
MIN_RADIUS = 60.0       # m: the smallest settlement radius the generators build
RADIUS_DOC = ("base radius in metres (at least %g), in place of the size fraction radius_frac / extent_frac; a settlement that would "
              "come within 10 m of the map edge is shrunk (organic: rejected)" % MIN_RADIUS)
FRACTION = {"grid": "extent_frac"}      # generator -> the parameter `radius` replaces (default radius_frac)
_SID = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
SID_MAX_LEN = 16


@dataclass(frozen=True)
class Generator:
    name: str
    defs: List[ParamDef]
    build: Callable[[Dict[str, Any], int, Tuple[float, float], Tuple[float, float], str], Settlement]
    doc: str


GENERATORS: Dict[str, Generator] = {
    "radial": Generator("radial", gen_radial.DEFS, gen_radial.generate,
                        "ring roads, wedge districts, central plaza, irregular wall with gates on spokes"),
    "voronoi": Generator("voronoi", gen_voronoi.DEFS, gen_voronoi.generate,
                         "Voronoi-cell districts on a seed spiral, border arteries to a plaza, angular wall"),
    "organic": Generator("organic", gen_organic.DEFS, gen_organic.generate,
                         "splotchy shape-field footprint, curved arteries and arcs, perturbed plaza; edge=%s" % gen_organic.EDGE_DOC),
    "grid": Generator("grid", gen_grid.DEFS, gen_grid.generate,
                      "rotated street lattice in a superellipse wall, market square with radial boulevards, optional inner wall"),
}


def _radius(params: Dict[str, Any], frac: str) -> Optional[float]:
    """Take `radius` (metres) out of the generator parameters; None when absent. It replaces the size fraction `frac`."""
    if "radius" not in params:
        return None
    raw = params.pop("radius")
    if frac in params:
        raise ParamError(["params.radius: give radius or %s, not both" % frac])
    try:
        v = float("nan") if isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError):
        v = float("nan")
    if not math.isfinite(v) or v < MIN_RADIUS:
        raise ParamError(["params.radius: expected metres, at least %g (got %r)" % (MIN_RADIUS, raw)])
    return v


def generate(generator: str, seed: int, size: Sequence[float] = DEFAULT_SIZE, params: Optional[Dict[str, Any]] = None,
             sid: str = "town", centre: Optional[Sequence[float]] = None) -> Settlement:
    """Deterministic: the same arguments give the same Settlement. Raises ParamError (bad arguments, `.errors` lists
    every one) or the generator's GenerationError (no layout fits)."""
    errors: List[str] = []
    if generator not in GENERATORS:
        raise ParamError(["generator: unknown %r (known: %s)" % (generator, ", ".join(sorted(GENERATORS)))])
    if not isinstance(seed, int) or isinstance(seed, bool) or not (0 <= seed <= 4294967295):
        errors.append("seed: expected an integer 0-4294967295, got %r" % (seed,))
    if not _SID.match(sid or "") or len(sid) > SID_MAX_LEN:
        errors.append("id: must match [a-z][a-z0-9_]* (no double or trailing underscore), at most %d characters (got %r)"
                      % (SID_MAX_LEN, sid))
    if len(size) != 2 or not all(MIN_SIZE <= float(v) <= MAX_SIZE for v in size):
        errors.append("size: expected [x, y] metres, each %g-%g, got %r" % (MIN_SIZE, MAX_SIZE, list(size)))
    if centre is not None and (len(centre) != 2 or not all(0.0 <= float(v) <= float(m) for v, m in zip(centre, size))):
        errors.append("centre: expected [x, y] metres inside the %s map, got %r" % ("x".join("%g" % v for v in size), list(centre)))
    if errors:
        raise ParamError(errors)
    sz = (float(size[0]), float(size[1]))
    mid = (sz[0] / 2.0, sz[1] / 2.0)
    c = mid if centre is None else (float(centre[0]), float(centre[1]))
    gen = GENERATORS[generator]
    wp = water.resolve({k: v for k, v in (params or {}).items() if water.is_water_param(k)})
    base_params = {k: v for k, v in (params or {}).items() if not fort.is_fort_param(k) and not water.is_water_param(k)
                   and not layers_params.is_layer_param(k) and not warp.is_warp_param(k)}
    wr = warp.merge_edge(warp.resolve((params or {}).get("warp")), (params or {}).get("edge_warp"))
    fp = fort.resolve({k: v for k, v in (params or {}).items() if fort.is_fort_param(k)})
    edge = None
    if generator == "organic":
        edge = base_params.pop("edge", "wall")
        if edge not in gen_organic.EDGES:
            raise ParamError(["params.edge: %r is not one of %s" % (edge, ", ".join(gen_organic.EDGES))])
        if edge == "open" and fort.active(fp):
            raise ParamError(["params.fort: the fort add-on needs an outer wall (edge=wall)"])
    defs = gen.defs + gen_organic.FADE_DEFS if edge == "fade" else gen.defs
    radius = _radius(base_params, FRACTION.get(generator, "radius_frac"))
    p = resolve(defs, seed, sid, generator, base_params)
    if radius is not None:
        del p[FRACTION.get(generator, "radius_frac")]
        p["radius"] = radius
    if edge is not None:
        p["edge"] = edge
    s = gen.build(p, seed, sz, c, sid)
    if generator == "organic" and c != mid:
        s.origin = pt(c[0], c[1])       # `centre` is the hub, beside the requested centre
    if water.active(wp):
        s = water.apply(s, wp)
    if fort.active(fp):
        s = fort.apply(s, fp)
    spec = layers_params.resolve((params or {}).get("layers"), p.get("min_district_area", 1600.0))
    if spec:
        s = layers.apply(s, spec)
    if water.active(wp):
        s = water.trim_banks(water.attach_bridges(s))
    return warp.apply(s, wr) if wr else s

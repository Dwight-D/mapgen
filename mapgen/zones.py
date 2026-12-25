"""Toolkit-zone checks for the report: regions carrying a terrain-toolkit key (`facing`, `cliffiness`, `wall_height`,
`preset`; MAPGEN_SPEC.md 4.2). The rules are the siting rules of the Battlehounds terrain toolkit, measured on the
exported heights:

- area: at least MIN_AREA_HA;
- below summit: the zone's highest ground at least SUMMIT_DROP m below the highest ground within SUMMIT_REACH m of it;
- clearance: at least CLEARANCE m between the zone and every trail and river centreline;
- facing band: ground of at least BAND_SLOPE degrees whose downhill lies within BAND_SPREAD degrees of `facing`, wide
  enough to hold a circle of BAND_WIDTH m (checked when `facing` is set).

A zone with `preset: gorge` is checked for the sinuosity of the river reach inside it instead (at least SINUOSITY).
"""
from __future__ import annotations

import math
from typing import Any, Dict, List

import numpy as np
from scipy import ndimage

from . import raster
from .geometry import MapGeometry
from .height import Heightmap
from .schema import MapSpec

MIN_AREA_HA = 1.0
SUMMIT_DROP = 15.0
SUMMIT_REACH = 150.0
CLEARANCE = 20.0
BAND_SLOPE = 25.0
BAND_SPREAD = 45.0
BAND_WIDTH = 40.0
BAND_SMOOTH = 3.0       # m: gaussian sigma on the heights before the band's slope is read
SINUOSITY = 1.3


def _sinuosity(line, geom) -> float:
    """Length over chord of the line's longest piece inside `geom`; 0 when it does not enter."""
    x = line.intersection(geom)
    parts = [g for g in getattr(x, "geoms", [x]) if g.geom_type == "LineString" and g.length > 0]
    if not parts:
        return 0.0
    p = max(parts, key=lambda g: g.length)
    (ax, ay), (bx, by) = p.coords[0], p.coords[-1]
    return p.length / max(math.hypot(bx - ax, by - ay), 1e-6)


def check_spec(spec: MapSpec, geoms: MapGeometry, hm: Heightmap) -> List[Dict[str, Any]]:
    """One record per toolkit zone, in paint order: its keys, `checks` [{rule, value, need, ok}] and `pass`."""
    out: List[Dict[str, Any]] = []
    grid = hm.grid
    slope = aspect = None
    for i, reg in enumerate(spec.regions):
        geom = geoms.regions[i]
        if not reg.zone or geom.is_empty:
            continue
        checks: List[Dict[str, Any]] = []

        def rule(name: str, value, need: float, unit: str) -> None:
            checks.append({"rule": name, "value": value, "need": need, "unit": unit, "ok": value is None or value >= need})
        if reg.zone.get("preset") == "gorge":
            rivers = [geoms.lines[k].centreline for k, ln in enumerate(spec.lines)
                      if spec.types.lines[ln.type].get("height_mode") == "water"]
            rule("sinuosity", round(max([_sinuosity(c, geom) for c in rivers] or [0.0]), 2), SINUOSITY, "")
        else:
            rule("area", round(geom.area / 10000.0, 2), MIN_AREA_HA, "ha")
            inside = raster.hard(raster.mask(geom, grid))
            near = raster.hard(raster.mask(geom.buffer(SUMMIT_REACH), grid))
            drop = float(hm.h[near].max() - hm.h[inside].max()) if inside.any() else 0.0
            rule("below summit", round(drop, 1), SUMMIT_DROP, "m")
            dist = [geoms.lines[k].centreline.distance(geom) for k, ln in enumerate(spec.lines)
                    if ln.type in ("trail", "river") and not geoms.lines[k].centreline.is_empty]
            rule("clearance", round(min(dist), 1) if dist else None, CLEARANCE, "m")    # None: no trail or river on the map
            if "facing" in reg.zone:
                if slope is None:
                    hs = ndimage.gaussian_filter(hm.h.astype(np.float64), (BAND_SMOOTH / grid.cell_size_y,
                                                                         BAND_SMOOTH / grid.cell_size_x))
                    gr, gx = np.gradient(hs, grid.cell_size_y, grid.cell_size_x)    # rows run south: north gradient = -gr
                    slope = np.degrees(np.arctan(np.hypot(gx, gr)))
                    aspect = np.degrees(np.arctan2(-gx, gr))
                off = np.abs((aspect - reg.zone["facing"] + 180.0) % 360.0 - 180.0)
                band = inside & (slope >= BAND_SLOPE) & (off <= BAND_SPREAD)
                width = 2.0 * float(raster.edt_inside(band, grid).max()) if band.any() else 0.0
                rule("facing band", round(width, 1), BAND_WIDTH, "m")
        rec: Dict[str, Any] = {"id": reg.id, "label": reg.label}
        rec.update(reg.zone)
        rec.update({"checks": checks, "pass": all(c["ok"] for c in checks)})
        out.append(rec)
    return out


def _fmt(c: Dict[str, Any]) -> str:
    unit = " " + c["unit"] if c["unit"] else ""
    return "%s %s" % (c["rule"], "-" if c["value"] is None else "%g%s" % (c["value"], unit))


def warnings(rows: List[Dict[str, Any]]) -> List[str]:
    return ["toolkit zone %s: %s (needs %g%s)" % (r["id"], _fmt(c), c["need"], " " + c["unit"] if c["unit"] else "")
            for r in rows for c in r["checks"] if not c["ok"]]


def table(rows: List[Dict[str, Any]]) -> str:
    L = ["| id | preset | facing | cliffiness | wall height | checks | ok |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append("| `%s` | %s | %s | %s | %s | %s | %s |" % (
            r["id"], r.get("preset", "-"), "%g" % r["facing"] if "facing" in r else "-",
            "%g" % r["cliffiness"] if "cliffiness" in r else "-", "%g m" % r["wall_height"] if "wall_height" in r else "-",
            ", ".join(_fmt(c) + ("" if c["ok"] else " FAIL") for c in r["checks"]), "PASS" if r["pass"] else "FAIL"))
    L.append("")
    L.append("Needs: area >= %g ha, top >= %g m below the highest ground within %g m, >= %g m from trail and river centrelines, "
             "a band of >= %g deg ground facing `facing` (within %g deg) that holds a %g m circle; `gorge`: river sinuosity >= %g."
             % (MIN_AREA_HA, SUMMIT_DROP, SUMMIT_REACH, CLEARANCE, BAND_SLOPE, BAND_SPREAD, BAND_WIDTH, SINUOSITY))
    return "\n".join(L)

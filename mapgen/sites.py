"""Build-site check over an export bundle (`mapgen sites`).

A build site is a region with the spec key `build_site` or whose id starts with a prefix (default `build_`), usually a
`plateau` with `height: 0`, which flattens to the local median. A `build_site` region brings its own `min_side` and
`max_slope`; the options below apply to the others. For each site the check finds the largest axis-aligned square (in metres; on a
non-square map the heightmap cells are resampled to square cells first) that lies inside the region, has every cell
at or below `max_slope` degrees, and keeps clear of roads, trails, rivers, cliffs and walls by their half width plus
`clear` metres. A site passes when that square's side is at least
`min_side` metres. Read-only: it reads `meta.json`, `regions.json`, `lines.json` and `heightmap.png` and writes
nothing.

    python -m mapgen sites out/<name> [--prefix build_] [--min-side 40] [--max-slope 5] [--clear 2] [--json]

Exit code 0 when every site passes, 1 when one fails or none is found (or the target has no bundle), 2 on usage
errors.
"""
import json
import math
import os
import sys
from typing import Any, Dict, List, Tuple

import numpy as np
from PIL import Image, ImageDraw

BLOCKING = ("road", "trail", "river", "cliff", "wall")


def _load(d: str, f: str) -> Any:
    with open(os.path.join(d, f), "r", encoding="utf-8") as fh:
        return json.load(fh)


def _heights(d: str, meta: Dict[str, Any]) -> np.ndarray:
    """Heights in metres, row 0 = south, column 0 = west; cell i spans [i, i + 1) x size / res."""
    u16 = np.asarray(Image.open(os.path.join(d, "heightmap.png")), dtype=np.float64)
    return (u16 / 65535.0 * float(meta["height_max"]))[::-1]


def _canvas(res: int) -> Tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("L", (res, res), 0)
    return img, ImageDraw.Draw(img)


def _px(pts, cs: Tuple[float, float]) -> List[Tuple[float, float]]:
    """Metres -> canvas pixels: column = x, row = y (row 0 = south, matching `_heights`)."""
    return [(p[0] / cs[0] - 0.5, p[1] / cs[1] - 0.5) for p in pts]


def _region_mask(region: Dict[str, Any], res: int, cs: Tuple[float, float]) -> np.ndarray:
    img, dr = _canvas(res)
    for poly in region.get("polygons", []):
        dr.polygon(_px(poly["outer"], cs), fill=1)
        for hole in poly.get("holes", []):
            dr.polygon(_px(hole, cs), fill=0)
    return np.asarray(img, dtype=bool)


def _blocked_mask(lines: List[Dict[str, Any]], res: int, cs: Tuple[float, float], clear: float) -> np.ndarray:
    img, dr = _canvas(res)
    for ln in lines:
        if ln.get("type") not in BLOCKING:
            continue
        half = float(ln.get("width") or 0.0) / 2.0 + clear
        pts = _px([(p[0], p[1]) for p in ln["points"]], cs)
        rx, ry = half / cs[0], half / cs[1]
        if len(pts) > 1:
            dr.line(pts, fill=1, width=max(1, int(math.ceil(2 * max(rx, ry)))))
        for x, y in pts:
            dr.ellipse([x - rx, y - ry, x + rx, y + ry], fill=1)
    return np.asarray(img, dtype=bool)


def _largest_square(ok: np.ndarray) -> Tuple[int, int, int]:
    """(side in cells, row, col of the square's top-left in array order) of the largest all-True square."""
    rows, cols = ok.shape
    dp = np.zeros((rows + 1, cols + 1), dtype=np.int32)
    best = (0, 0, 0)
    for r in range(rows):
        okr = ok[r]
        prev = dp[r]
        cur = dp[r + 1]
        for c in np.nonzero(okr)[0]:
            v = 1 + min(prev[c], prev[c + 1], cur[c])
            cur[c + 1] = v
            if v > best[0]:
                best = (int(v), r - v + 1, int(c) - v + 1)
    return best


def check_sites(d: str, prefix: str = "build_", min_side: float = 40.0, max_slope: float = 5.0,
                clear: float = 2.0) -> List[Dict[str, Any]]:
    """The check over an export bundle directory."""
    meta = _load(d, "meta.json")
    lines = _load(d, "lines.json") if os.path.isfile(os.path.join(d, "lines.json")) else []

    def limits(reg):
        if reg.get("build_site"):
            return reg["build_site"]["min_side"], reg["build_site"]["max_slope"]
        return (min_side, max_slope) if str(reg.get("id", "")).startswith(prefix) else None
    return check_regions(_heights(d, meta), meta["size"], _load(d, "regions.json"), lines, limits, clear)


def exported_heights(spec, hm) -> np.ndarray:
    """The heights as the bundle carries them (16-bit steps), row 0 = south."""
    hmax = spec.terrain.height_max
    return (np.clip(np.rint(hm.h / hmax * 65535.0), 0, 65535) / 65535.0 * hmax)[::-1]


def check_spec(spec, geoms, hm, clear: float = 2.0) -> List[Dict[str, Any]]:
    """The check over a build in memory: every region with the `build_site` key. Records add label, staging, team and limits."""
    picked = {r.id: r for r in spec.regions if r.build_site}
    if not picked:
        return []
    from .geometry import _resample
    regions = [{"id": r.id, "polygons": polygons(geoms.regions[i])} for i, r in enumerate(spec.regions) if r.build_site]
    lines = [{"type": ln.type, "width": ln.width, "points": _resample(np.asarray(geoms.lines[i].centreline.coords), 10.0)[0]}
             for i, ln in enumerate(spec.lines) if ln.type in BLOCKING and not geoms.lines[i].centreline.is_empty]
    rows = check_regions(exported_heights(spec, hm), spec.size, regions, lines,
                         lambda reg: (picked[reg["id"]].build_site["min_side"], picked[reg["id"]].build_site["max_slope"]), clear)
    for r in rows:
        reg = picked[r["id"]]
        r.update(label=reg.label, staging=reg.site_team is not None or r["id"].endswith("_staging"), team=reg.site_team)
    return rows


def polygons(geom) -> List[Dict[str, Any]]:
    """A region geometry as `regions.json` polygons."""
    parts = [g for g in getattr(geom, "geoms", [geom]) if g.geom_type == "Polygon" and not g.is_empty]
    return [{"outer": list(p.exterior.coords), "holes": [list(h.coords) for h in p.interiors]} for p in parts]


def warnings(rows: List[Dict[str, Any]]) -> List[str]:
    return ["build site %s: largest flat clear square is %g m (needs %g m at <= %g deg)"
            % (r["id"], r["square"], r["min_side"], r["max_slope"]) for r in rows if not r["pass"]]


def check_regions(h: np.ndarray, size, regions: List[Dict[str, Any]], lines: List[Dict[str, Any]], limits,
                  clear: float) -> List[Dict[str, Any]]:
    """Site records of the regions for which `limits(region)` gives (min_side, max_slope); heights with row 0 = south."""
    res = h.shape[0]
    cs = (float(size[0]) / res, float(size[1]) / res)
    gy, gx = np.gradient(h, cs[1], cs[0])
    slope = np.degrees(np.arctan(np.hypot(gx, gy)))
    blocked = _blocked_mask(lines, res, cs, clear)
    out = []
    for reg in regions:
        lim = limits(reg)
        if lim is None:
            continue
        min_side, max_slope = lim
        inside = _region_mask(reg, res, cs)
        if not inside.any():
            continue
        ok = inside & (slope <= max_slope) & ~blocked
        # the region's bounding box, resampled to square cells of the finer cell size (non-square maps)
        rr, cc = np.nonzero(inside)
        r0, r1, c0, c1 = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
        step = min(cs)
        ri = np.floor((r0 * cs[1] + (np.arange(int((r1 - r0) * cs[1] / step)) + 0.5) * step) / cs[1]).astype(int)
        ci = np.floor((c0 * cs[0] + (np.arange(int((c1 - c0) * cs[0] / step)) + 0.5) * step) / cs[0]).astype(int)
        n, sr, sc = _largest_square(ok[np.ix_(ri, ci)])
        s_in = slope[inside]
        rec = {
            "id": reg["id"],
            "centre": [round((cc.mean() + 0.5) * cs[0], 1), round((rr.mean() + 0.5) * cs[1], 1)],
            "extent": [round((c1 - c0) * cs[0], 1), round((r1 - r0) * cs[1], 1)],
            "height": round(float(np.median(h[inside])), 1),
            "slope_p50": round(float(np.percentile(s_in, 50)), 1),
            "slope_p90": round(float(np.percentile(s_in, 90)), 1),
            "square": round(n * step, 1),
            "square_centre": None,
            "square_spread": None,
            "square_slope_max": None,
            "min_side": min_side,
            "max_slope": max_slope,
            "pass": bool(n * step >= min_side),
        }
        if n:
            wr, wc = ri[sr:sr + n], ci[sc:sc + n]
            win = (slice(wr[0], wr[-1] + 1), slice(wc[0], wc[-1] + 1))
            rec["square_centre"] = [round((wc[0] + wc[-1] + 1) / 2.0 * cs[0], 1),
                                    round((wr[0] + wr[-1] + 1) / 2.0 * cs[1], 1)]
            rec["square_spread"] = round(float(h[win].max() - h[win].min()), 2)
            rec["square_slope_max"] = round(float(slope[win].max()), 1)
        out.append(rec)
    return out


def table(rows: List[Dict[str, Any]]) -> str:
    head = ("| id | centre | extent | height | slope p50 / p90 | best square (spread, max slope) | needs | ok |\n"
            "|---|---|---|---|---|---|---|---|")
    body = []
    for r in rows:
        sq = "%g m (%g m, %g deg)" % (r["square"], r["square_spread"], r["square_slope_max"]) if r["square"] else "-"
        body.append("| `%s` | (%g, %g) | %g x %g m | %g | %g / %g deg | %s | %g m at <= %g deg | %s |" % (
            r["id"], r["centre"][0], r["centre"][1], r["extent"][0], r["extent"][1], r["height"], r["slope_p50"],
            r["slope_p90"], sq, r["min_side"], r["max_slope"], "PASS" if r["pass"] else "FAIL"))
    n_ok = sum(1 for r in rows if r["pass"])
    foot = "\n\nsites %d/%d pass (a square of the needed side, every cell within the slope limit, clear of lines)" % (n_ok, len(rows))
    return head + "\n" + "\n".join(body) + foot


def cmd_sites(args) -> int:
    from .export_landcover import resolve
    try:
        d = resolve(args.target, args.out)
    except (ValueError, OSError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    if not os.path.isfile(os.path.join(d, "heightmap.png")):
        print("error: %s has no heightmap.png" % d, file=sys.stderr)
        return 1
    rows = check_sites(d, args.prefix, args.min_side, args.max_slope, args.clear)
    if args.json:
        print(json.dumps(rows, indent=1))
    else:
        print(table(rows) if rows else "no build_site regions and none with prefix %r" % args.prefix)
    return 0 if rows and all(r["pass"] for r in rows) else 1


def add_parser(sub) -> None:
    p = sub.add_parser("sites", help="check build sites (regions with build_site or named build_*): largest flat square clear of lines, per site")
    p.add_argument("target", help="a built map spec (reads <out>/<name>/export/), or a build/bundle directory")
    p.add_argument("--out", default="out", help="build root for a spec target (default out)")
    p.add_argument("--prefix", default="build_", help="region id prefix of the sites (default build_)")
    p.add_argument("--min-side", type=float, default=40.0, help="side of the flat square a site needs, m (default 40)")
    p.add_argument("--max-slope", type=float, default=5.0, help="steepest cell allowed in the square, deg (default 5)")
    p.add_argument("--clear", type=float, default=2.0,
                   help="clearance beyond each road/trail/river/cliff/wall half width, m (default 2)")
    p.add_argument("--json", action="store_true", help="print JSON instead of a markdown table")
    p.set_defaults(func=cmd_sites)

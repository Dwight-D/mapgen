"""Load a map spec (YAML), apply defaults, validate, and return a MapSpec dataclass tree."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import yaml

Point = Tuple[float, float]

TYPES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "types.yaml")
PALETTE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "palette.yaml")
BOUNDS_TOLERANCE = 1.0  # metres a point may lie outside the map rectangle
SPEC_FORMAT_VERSION = 1             # the version of the spec format this module documents
SPEC_FORMAT_VERSIONS = (1,)         # spec format versions mapgen reads
ID_MAX_LEN = 64                     # longest feature id
SEED_MAX = 4294967295               # largest feature seed (unsigned 32 bit)


def feature_seed(feature_id: str) -> int:
    """Id-derived feature seed: first 4 bytes of SHA-256 of the UTF-8 id, big-endian unsigned."""
    return int.from_bytes(hashlib.sha256(feature_id.encode("utf-8")).digest()[:4], "big")


class SpecError(Exception):
    """Raised with every validation error found; each error is a string starting with its path."""

    def __init__(self, errors: List[str]):
        super().__init__("\n".join(errors))
        self.errors = list(errors)


# ----------------------------------------------------------------------------- type table


@dataclass
class TypeTable:
    regions: Dict[str, Dict[str, Any]]
    lines: Dict[str, Dict[str, Any]]
    crossings: Dict[str, Dict[str, Any]]
    pois: Dict[str, Dict[str, Any]]
    splat_layers: List[str]


_TYPES_CACHE: Dict[str, TypeTable] = {}


def _parse_cost(v: Any) -> float:
    if isinstance(v, str):
        s = v.strip().lower().lstrip("+")
        if s in ("inf", ".inf", "infinity"):
            return float("inf")
        return float(s)
    return float(v)


def load_types(path: Optional[str] = None) -> TypeTable:
    """Load and validate types.yaml (cached). Raises SpecError on a malformed table."""
    path = path or TYPES_PATH
    if path in _TYPES_CACHE:
        return _TYPES_CACHE[path]
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    errors: List[str] = []
    for sect in ("regions", "lines", "crossings", "pois"):
        if not isinstance(raw.get(sect), dict):
            errors.append("types.%s: missing or not a mapping" % sect)
    layers = raw.get("splat_layers")
    if not isinstance(layers, list) or not layers:
        errors.append("types.splat_layers: missing or empty")
        layers = []
    if errors:
        raise SpecError(errors)
    for sect in ("regions", "lines", "crossings"):
        for name, entry in raw[sect].items():
            if "cost" in entry:
                try:
                    entry["cost"] = _parse_cost(entry["cost"])
                except (TypeError, ValueError):
                    errors.append("types.%s.%s.cost: not a number" % (sect, name))
            if sect != "crossings" and entry.get("splat") not in layers:
                errors.append("types.%s.%s.splat: '%s' not in splat_layers" % (sect, name, entry.get("splat")))
    for name, entry in raw["pois"].items():
        k = entry.get("keepout_r")
        if k is not None and (not isinstance(k, (int, float)) or isinstance(k, bool) or not math.isfinite(k) or k <= 0):
            errors.append("types.pois.%s.keepout_r: expected a positive number of metres, got %r" % (name, k))
    if errors:
        raise SpecError(errors)
    table = TypeTable(
        regions=raw["regions"],
        lines=raw["lines"],
        crossings=raw["crossings"],
        pois=raw["pois"],
        splat_layers=[str(x) for x in layers],
    )
    _TYPES_CACHE[path] = table
    return table


# ----------------------------------------------------------------------------- palette

PATTERN_NAMES = ("none", "stipple", "hatch", "crosshatch", "reeds", "dots", "grid", "hlines", "strike")


@dataclass
class Palette:
    base: str
    regions: Dict[str, str]
    lines: Dict[str, str]
    crossings: Dict[str, str]
    patterns: Dict[str, str]          # region type -> pattern name (missing = none)
    teams: List[str]
    overlay: Dict[str, Any]
    outline_darken: float
    impassable_pattern: str = "strike"   # hatch overdrawn on regions with `impassable: true`


_PALETTE_CACHE: Dict[str, Palette] = {}


def _merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_palette(path: Optional[str] = None) -> Palette:
    """Load a palette file merged over the default palette (keys it omits fall back to the default).
    Raises SpecError on a malformed palette or when a type of types.yaml has no colour."""
    path = os.path.abspath(path) if path else PALETTE_PATH
    if path in _PALETTE_CACHE:
        return _PALETTE_CACHE[path]
    with open(PALETTE_PATH, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if path != PALETTE_PATH:
        with open(path, "r", encoding="utf-8") as f:
            extra = yaml.safe_load(f) or {}
        if not isinstance(extra, dict):
            raise SpecError(["palette: expected a mapping"])
        raw = _merge(raw, extra)
    errors: List[str] = []

    def hexc(v: Any, where: str) -> str:
        if not isinstance(v, str) or not _HEX.match(v):
            errors.append("palette.%s: expected a hex colour like \"#3b6fd4\" (got %r)" % (where, v))
            return "#ff00ff"
        return v

    types = load_types()
    sections = {"regions": types.regions, "lines": types.lines, "crossings": types.crossings}
    cols: Dict[str, Dict[str, str]] = {}
    for sect, table in sections.items():
        have = raw.get(sect) or {}
        cols[sect] = {}
        for name in table:
            if name not in have:
                errors.append("palette.%s.%s: missing colour" % (sect, name))
            else:
                cols[sect][name] = hexc(have[name], "%s.%s" % (sect, name))
    pats = {}
    for name, pat in (raw.get("patterns") or {}).items():
        if name not in types.regions:
            errors.append("palette.patterns.%s: unknown region type" % name)
        elif pat not in PATTERN_NAMES:
            errors.append("palette.patterns.%s: unknown pattern %r (known: %s)" % (name, pat, ", ".join(PATTERN_NAMES)))
        else:
            pats[name] = pat
    teams = raw.get("teams")
    if not isinstance(teams, list) or len(teams) < 3:
        errors.append("palette.teams: expected a list of at least 3 colours")
        teams = []
    ov = raw.get("overlay") or {}
    overlay: Dict[str, Any] = {}
    for key in ("contested", "unreachable", "cover", "fair"):
        overlay[key] = hexc(ov.get(key), "overlay." + key)
    ramp = ov.get("traffic")
    if not isinstance(ramp, list) or len(ramp) < 2:
        errors.append("palette.overlay.traffic: expected a list of at least 2 colours")
        ramp = []
    overlay["traffic"] = [hexc(c, "overlay.traffic[%d]" % i) for i, c in enumerate(ramp)]
    od = raw.get("outline_darken", 0.45)
    if not _V.is_num(od) or not 0 <= od <= 1:
        errors.append("palette.outline_darken: expected a number in [0, 1]")
        od = 0.45
    ip = raw.get("impassable_pattern", "strike")
    if ip not in PATTERN_NAMES or ip == "none":
        errors.append("palette.impassable_pattern: unknown pattern %r (known: %s)" % (ip, ", ".join(PATTERN_NAMES[1:])))
        ip = "strike"
    pal = Palette(base=hexc(raw.get("base"), "base"), regions=cols["regions"], lines=cols["lines"],
                  crossings=cols["crossings"], patterns=pats,
                  teams=[hexc(c, "teams[%d]" % i) for i, c in enumerate(teams)], overlay=overlay,
                  outline_darken=float(od), impassable_pattern=ip)
    if errors:
        raise SpecError(errors)
    _PALETTE_CACHE[path] = pal
    return pal


# ----------------------------------------------------------------------------- spec dataclasses


@dataclass
class Terrain:
    height_max: float = 400.0
    base_height: float = 40.0
    relief: float = 25.0
    relief_scale: float = 1200.0
    water_depth: float = 4.0
    detail: float = 6.0
    detail_scale: float = 250.0


@dataclass
class Team:
    id: str
    base: Point
    color: str
    name: str


@dataclass
class Region:
    index: int
    type: str
    shape: str
    id: str = ""
    seed: int = 0                        # feature seed: noise offset of this region (scatter region: the entry's seed)
    label: Optional[str] = None
    height: Optional[float] = None  # resolved: explicit or types.yaml default (None if the type has none)
    at: Optional[Point] = None
    r: float = 0.0
    rough: float = 0.0
    squash: float = 1.0
    angle: float = 0.0
    points: Optional[List[Point]] = None
    path: Optional[List[Point]] = None
    width: float = 0.0
    warp: Optional[float] = None         # None = shape default (resolved in geometry)
    warp_scale: Optional[float] = None
    fragment: float = 0.0
    fragment_scale: float = 150.0
    scatter: Optional["Scatter"] = None  # set on regions generated from a `scatter` entry
    label_at: Optional[Point] = None     # pinned label position
    edge: Optional[float] = None         # flatten/raise_flat blend radius, hills flank blur, metres (None: not set or not taken)
    edge_side: Optional[float] = None    # hills: compass direction of the flank that `edge` steepens (None = every flank)
    impassable: bool = False             # cells get cost infinity whatever the type (FLOWGRAPH_SPEC 13)
    build_site: Optional[Dict[str, float]] = None   # {"min_side": m, "max_slope": deg}: the region is a build site
    kind: Optional[str] = None           # what the region is (farmstead, village, orchard, a settlement's district kind)
    tags: List[str] = field(default_factory=list)
    site_team: Optional[str] = None      # team whose `staging` key generated this pad
    zone: Dict[str, Any] = field(default_factory=dict)  # terrain-toolkit keys given (ZONE_KEYS)


@dataclass
class Line:
    index: int
    type: str
    path: List[Point]
    width: float
    meander: float = 0.0
    id: str = ""
    label: Optional[str] = None
    width_var: float = 0.0
    meander_scale: float = 300.0
    join: Optional[str] = None           # id of the line this one flows into
    join_end: str = "end"                # which end of this line is moved onto the parent: start | end
    label_at: Optional[Point] = None
    seed: int = 0                        # feature seed: noise offset of this line
    wobble: float = 0.0                  # road/trail shaping amplitude, metres (0 = off)
    wobble_scale: float = 200.0          # wobble wavelength, metres
    smooth: bool = False                 # interpolating spline through the waypoints instead of Chaikin
    fixed: List[int] = field(default_factory=list)  # path indices that are point references (kept exactly under wobble)


@dataclass
class Scatter:
    index: int
    type: str
    coverage: float
    scale: float
    clump: float = 0.3
    avoid: float = 25.0
    within: Optional[List[Point]] = None
    on: List[str] = field(default_factory=list)   # explicit region types the scatter may also appear on
    id: str = ""
    seed: int = 0                        # feature seed: noise offset of this scatter entry
    impassable: bool = False             # the generated region gets cost infinity (like a region's `impassable`)


@dataclass
class Crossing:
    index: int
    type: str
    at: Point                            # disc centre; for a band, the middle of its path
    r: float                             # disc radius; for a band, width / 2
    id: str = ""
    path: Optional[List[Point]] = None   # band crossing: centreline (the crossing is the buffered, smoothed path)
    width: float = 0.0                   # band width, metres
    auto: bool = False                   # generated by `auto_crossings`
    note: Optional[str] = None           # what an auto crossing crosses


@dataclass
class Poi:
    id: str
    type: str
    at: Point
    r: float
    label: Optional[str] = None
    team: Optional[str] = None
    tier: Optional[int] = None


@dataclass
class Analysis:
    cell: float = 10.0
    speed: float = 5.0
    balance_tolerance: float = 0.15


@dataclass
class SplatBlend:
    """Opt-in soft splat edges plus seeded grass/dirt noise (output.splat_blend). Distances in metres."""
    edge: float = 3.0           # feather width of every region/line splat edge (gaussian sigma = edge / 2)
    road_edge: float = 4.0      # dirt shoulder beside road lines, fading to 0 at this distance
    noise_scale: float = 24.0   # feature size of the grass/dirt noise
    patches: float = 0.6        # max dirt share of a dirt patch in grass (0 = off)
    patch_reach: float = 45.0   # patches fade out over this distance from town/road ground
    tufts: float = 0.5          # max grass share of a grass tuft in town dirt (0 = off)
    seed: Optional[int] = None  # noise seed; None = derived from the map seed


SPLAT_BLEND_KEYS = ["edge", "road_edge", "noise_scale", "patches", "patch_reach", "tufts", "seed"]


@dataclass
class Output:
    render_px: int = 1536
    heightmap_res: int = 1025
    splat_res: int = 1024
    grid_step: float = 500.0
    splat_blend: Optional[SplatBlend] = None    # None = hard splat edges, no noise


@dataclass
class MapSpec:
    name: str
    brief: str
    size: Tuple[float, float]
    seed: int
    terrain: Terrain
    teams: Dict[str, Team]  # insertion-ordered
    regions: List[Region]
    lines: List[Line]
    crossings: List[Crossing]
    pois: List[Poi]  # explicit POIs only
    analysis: Analysis
    output: Output
    types: TypeTable
    palette: Palette
    scatter: List[Scatter] = field(default_factory=list)
    spec_path: str = ""
    spec_sha256: str = ""
    format_version: int = SPEC_FORMAT_VERSION
    scatter_applied: bool = False  # set by geometry.build_geometries once scatter regions are in `regions`
    auto_crossings: bool = True
    poi_keepout: Dict[str, float] = field(default_factory=dict)  # POI type -> landcover keep-out disc radius cap (m)
    noise_origin: Tuple[float, float] = (0.0, 0.0)  # map point where region, scatter and height noise has its origin (m)
    auto_applied: bool = False     # set by geometry.build_geometries once auto crossings are in `crossings`
    warnings: List[str] = field(default_factory=list)   # spec/geometry warnings, merged into the report
    points: Dict[str, Point] = field(default_factory=dict)  # named coordinates of the `points` section, spec order
    generated: List[str] = field(default_factory=list)      # ids of features expanded from a spec key, not written in the spec
    generated_paths: Dict[int, list] = field(default_factory=dict)  # generated line index -> its path as emitted (with references)
    settlements: List[Any] = field(default_factory=list)    # town.Settlement per `settlements` entry
    settlement_params: List[Dict[str, Any]] = field(default_factory=list)   # the entries with defaults applied

    def all_pois(self) -> List[Poi]:
        """Team bases (id `base_<team>`, type `base`) followed by the explicit POIs."""
        bases = [
            Poi(id="base_" + t.id, type="base", at=t.base, r=self.types.pois["base"]["r"], label=t.name, team=t.id)
            for t in self.teams.values()
        ]
        return bases + list(self.pois)

    def keepout_r(self, poi: Poi) -> Optional[float]:
        """The land-cover keep-out disc radius of a POI when one is set for its type, else None (the disc uses `r`):
        the spec's `poi_keepout[type]`, else the type's `keepout_r`, never more than the POI's own `r`."""
        cap = self.poi_keepout.get(poi.type)
        if cap is None:
            cap = (self.types.pois.get(poi.type) or {}).get("keepout_r")
        return None if cap is None else min(float(poi.r), float(cap))


# ----------------------------------------------------------------------------- validation helpers


REF_TARGETS = "a point reference names a POI, a spawn base or a `points` entry"
REF_PLACES = "point references are accepted only in region at/points/path, line path and crossing at/path"


def _splat_blend(v: "_V", raw: Any) -> Optional[SplatBlend]:
    """output.splat_blend: absent/false = off, true = defaults, a mapping = defaults overridden per key."""
    if raw is None or raw is False:
        return None
    if raw is True:
        return SplatBlend()
    p = "output.splat_blend"
    if not v.keys(raw, p, SPLAT_BLEND_KEYS, []):
        return None
    d = SplatBlend()
    seed = None
    if "seed" in raw:
        if isinstance(raw["seed"], int) and not isinstance(raw["seed"], bool) and raw["seed"] >= 0:
            seed = raw["seed"]
        else:
            v.err(p + ".seed", "expected an integer >= 0, got %r" % (raw["seed"],))
    return SplatBlend(
        edge=v.num(raw, "edge", p, d.edge, nonneg=True),
        road_edge=v.num(raw, "road_edge", p, d.road_edge, nonneg=True),
        noise_scale=v.num(raw, "noise_scale", p, d.noise_scale, positive=True),
        patches=v.num(raw, "patches", p, d.patches, lo=0.0, hi=1.0),
        patch_reach=v.num(raw, "patch_reach", p, d.patch_reach, positive=True),
        tufts=v.num(raw, "tufts", p, d.tufts, lo=0.0, hi=1.0),
        seed=seed,
    )


class _V:
    def __init__(self) -> None:
        self.errors: List[str] = []
        self.refs: Dict[str, Optional[Point]] = {}  # reference name -> position (None: target's own position is invalid)
        self.ref_kinds: Dict[str, str] = {}         # id of a feature without a position -> its kind

    def err(self, path: str, msg: str) -> None:
        self.errors.append("%s: %s" % (path, msg))

    def keys(self, d: Any, path: str, allowed: List[str], required: List[str]) -> bool:
        if not isinstance(d, dict):
            self.err(path, "expected a mapping, got %s" % type(d).__name__)
            return False
        for k in d:
            if k not in allowed:
                self.err("%s.%s" % (path, k) if path else str(k), "unknown key (allowed: %s)" % ", ".join(allowed))
        for k in required:
            if k not in d:
                self.err("%s.%s" % (path, k) if path else k, "missing required key")
        return True

    @staticmethod
    def is_num(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    def num(self, d: Dict[str, Any], key: str, path: str, default: float, lo: Optional[float] = None,
            hi: Optional[float] = None, positive: bool = False, nonneg: bool = False) -> float:
        if key not in d:
            return default
        v = d[key]
        p = "%s.%s" % (path, key)
        if not self.is_num(v):
            self.err(p, "expected a number, got %r" % (v,))
            return default
        if positive and v <= 0:
            self.err(p, "must be > 0 (got %s)" % v)
        elif nonneg and v < 0:
            self.err(p, "must be >= 0 (got %s)" % v)
        elif lo is not None and v < lo or hi is not None and v > hi:
            self.err(p, "must be in [%s, %s] (got %s)" % (lo, hi, v))
        return float(v)

    def integer(self, d: Dict[str, Any], key: str, path: str, default: int, minimum: int = 1) -> int:
        if key not in d:
            return default
        v = d[key]
        p = "%s.%s" % (path, key)
        if isinstance(v, bool) or not isinstance(v, int):
            self.err(p, "expected an integer, got %r" % (v,))
            return default
        if v < minimum:
            self.err(p, "must be >= %d (got %d)" % (minimum, v))
        return v

    def text(self, d: Dict[str, Any], key: str, path: str) -> Optional[str]:
        if key not in d or d[key] is None:
            return None
        v = d[key]
        if not isinstance(v, (str, int, float)) or isinstance(v, bool):
            self.err("%s.%s" % (path, key), "expected text, got %r" % (v,))
            return None
        return str(v)

    def resolve(self, name: str, path: str) -> Optional[Point]:
        """Position of the POI, spawn base or `points` entry `name`; None (and an error) if there is none."""
        if name in self.refs:
            return self.refs[name]
        kind = self.ref_kinds.get(name)
        if kind is not None:
            self.err(path, "'%s' is a %s id; %s" % (name, kind, REF_TARGETS))
        else:
            self.err(path, "unknown reference '%s' (%s)" % (name, REF_TARGETS))
        return None

    def point(self, v: Any, path: str, size: Tuple[float, float], ref: bool = False) -> Optional[Point]:
        if ref and isinstance(v, str):
            return self.resolve(v, path)
        if isinstance(v, str):
            self.err(path, "expected a point [x, y] of two numbers, got %r (%s)" % (v, REF_PLACES))
            return None
        if not isinstance(v, (list, tuple)) or len(v) != 2 or not all(self.is_num(c) for c in v):
            self.err(path, "expected a point [x, y] of two numbers, got %r" % (v,))
            return None
        x, y = float(v[0]), float(v[1])
        if x < -BOUNDS_TOLERANCE or x > size[0] + BOUNDS_TOLERANCE or y < -BOUNDS_TOLERANCE or y > size[1] + BOUNDS_TOLERANCE:
            self.err(path, "point [%s, %s] is outside the map [0..%s, 0..%s]" % (v[0], v[1], size[0], size[1]))
            return None
        return (x, y)

    def points(self, v: Any, path: str, size: Tuple[float, float], minimum: int, what: str,
               ref: bool = False) -> Optional[List[Point]]:
        if not isinstance(v, (list, tuple)):
            self.err(path, "expected a list of points, got %r" % (v,))
            return None
        if len(v) < minimum:
            self.err(path, "%s needs at least %d points (got %d)" % (what, minimum, len(v)))
        out: List[Point] = []
        ok = True
        for i, item in enumerate(v):
            pt = self.point(item, "%s[%d]" % (path, i), size, ref)
            if pt is None:
                ok = False
            else:
                out.append(pt)
        return out if ok and len(v) >= minimum else None

    def type_name(self, d: Dict[str, Any], path: str, table: Dict[str, Dict[str, Any]], kind: str) -> Optional[str]:
        t = d.get("type")
        if t is None:
            return None  # missing-key error already reported by keys()
        if not isinstance(t, str) or t not in table:
            self.err("%s.type" % path, "unknown %s type %r (known: %s)" % (kind, t, ", ".join(table)))
            return None
        return t


_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_NAME = re.compile(r"^[a-z0-9_]+$")
_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def _valid_id(x: Any) -> bool:
    return isinstance(x, str) and bool(_ID.fullmatch(x)) and len(x) <= ID_MAX_LEN


def _ident(v: "_V", d: Dict[str, Any], path: str) -> Optional[str]:
    """The item's id, or None (missing: reported by keys(); invalid: reported here)."""
    if "id" not in d:
        return None
    x = d["id"]
    if not _valid_id(x):
        v.err(path + ".id", "must match [a-z][a-z0-9_]* and be at most %d characters (got %r)" % (ID_MAX_LEN, x))
        return None
    return x


def _feature_seed_of(v: "_V", d: Dict[str, Any], path: str, fid: Optional[str]) -> int:
    if "seed" in d:
        x = d["seed"]
        if isinstance(x, bool) or not isinstance(x, int) or not 0 <= x <= SEED_MAX:
            v.err(path + ".seed", "expected an integer in [0, %d], got %r" % (SEED_MAX, x))
            return 0
        return x
    return feature_seed(fid) if fid is not None else 0

_REGION_COMMON = ["type", "shape", "label", "label_at", "id", "seed", "height", "edge", "warp", "warp_scale", "fragment",
                  "fragment_scale", "impassable", "build_site", "facing", "cliffiness", "wall_height", "preset",
                  "kind", "tags", "edge_side"]
SETTLEMENT_KEYS = ["id", "generator", "seed", "centre", "size", "params"]
ZONE_KEYS = ("facing", "cliffiness", "wall_height", "preset")   # terrain-toolkit intent; any of them makes the region a toolkit zone
ZONE_PRESETS = ("rocky", "quarry", "gorge")
SITE_DEFAULTS = {"min_side": 40.0, "max_slope": 5.0}
STAGING_R = 46.0            # m: default radius of a team's staging pad
STAGING_REACH = 90.0        # m: default distance of the pad from the base
_REGION_SHAPE_KEYS = {
    "blob": (["at", "r", "rough", "squash", "angle"], ["at", "r"]),
    "poly": (["points", "rough"], ["points"]),
    "band": (["path", "width", "rough"], ["path", "width"]),
}
LINE_KEYS = ["type", "path", "width", "meander", "meander_scale", "width_var", "id", "seed", "label", "label_at", "join",
             "join_end", "wobble", "wobble_scale", "smooth"]
LINE_REQUIRED = ["id", "type", "path"]
CROSSING_KEYS = ["type", "at", "r", "path", "width", "id"]
CROSSING_REQUIRED = ["id", "type"]
POI_KEYS = ["id", "type", "at", "label", "team", "tier", "r"]
POI_REQUIRED = ["id", "type", "at"]
SCATTER_KEYS = ["id", "seed", "type", "coverage", "scale", "clump", "avoid", "within", "on", "impassable"]
SCATTER_REQUIRED = ["id", "type", "coverage"]


def allowed_keys(kind: str, shape: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """(allowed keys, required keys) of a feature kind: region (with `shape`: blob | poly | band), line, crossing, poi, scatter.
    The editors derive their property tables from this, so the schema is the only place the key sets are written."""
    if kind == "region":
        extra, req = _REGION_SHAPE_KEYS[shape] if shape in _REGION_SHAPE_KEYS else ([], [])
        return _REGION_COMMON + extra, ["id", "type", "shape"] + req
    table = {"line": (LINE_KEYS, LINE_REQUIRED), "crossing": (CROSSING_KEYS, CROSSING_REQUIRED),
             "poi": (POI_KEYS, POI_REQUIRED), "scatter": (SCATTER_KEYS, SCATTER_REQUIRED)}
    allowed, req = table[kind]
    return list(allowed), list(req)


def _build_site(v: "_V", r: Dict[str, Any], path: str) -> Optional[Dict[str, float]]:
    """A region's `build_site`: absent/false = none, true = defaults, a mapping overrides min_side / max_slope."""
    raw = r.get("build_site", False)
    if raw is False:
        return None
    p = path + ".build_site"
    if raw is not True and not isinstance(raw, dict):
        v.err(p, "expected true, false or a mapping of min_side and max_slope, got %r" % (raw,))
        return None
    d = {} if raw is True else raw
    v.keys(d, p, list(SITE_DEFAULTS), [])
    return {k: v.num(d, k, p, dflt, positive=True) for k, dflt in SITE_DEFAULTS.items()}


def _zone(v: "_V", r: Dict[str, Any], path: str) -> Dict[str, Any]:
    """The terrain-toolkit keys given on a region."""
    out: Dict[str, Any] = {}
    if "facing" in r:
        out["facing"] = v.num(r, "facing", path, 0.0, lo=0.0, hi=360.0) % 360.0
    if "cliffiness" in r:
        out["cliffiness"] = v.num(r, "cliffiness", path, 0.0, lo=0.0, hi=1.0)
    if "wall_height" in r:
        out["wall_height"] = v.num(r, "wall_height", path, 0.0, positive=True)
    if "preset" in r:
        if r["preset"] not in ZONE_PRESETS:
            v.err(path + ".preset", "unknown preset %r (known: %s)" % (r["preset"], ", ".join(ZONE_PRESETS)))
        else:
            out["preset"] = r["preset"]
    return out


def _staging_at(base: Point, foes: List[Point], r: float, size: Tuple[float, float]) -> Point:
    """Default pad centre: STAGING_REACH from the base, away from the other bases; turned in 15 degree steps (nearest
    heading first) until the pad lies inside the map."""
    fx, fy = sum(p[0] for p in foes) / len(foes), sum(p[1] for p in foes) / len(foes)
    away = math.atan2(base[1] - fy, base[0] - fx)
    reach = max(STAGING_REACH, r + 40.0)
    at = base
    for k in range(25):
        a = away + math.radians(15.0 * ((k + 1) // 2) * (1 if k % 2 else -1))
        at = (round(base[0] + reach * math.cos(a), 1), round(base[1] + reach * math.sin(a), 1))
        if all(r + 5.0 <= c <= s - r - 5.0 for c, s in zip(at, size)):
            return at
    return at


def _expand_staging(v: "_V", raw: Dict[str, Any], teams: Dict[str, "Team"], size: Tuple[float, float],
                    add) -> Dict[str, str]:
    """Team `staging` keys -> a flattened build-site pad `build_<team>_staging` and the supply POI `supply_<team>`.
    Returns {pad id: team id}. `add(section, items, label)` appends the generated items."""
    pads: Dict[str, str] = {}
    for tid, team in teams.items():
        st = raw["teams"][next(k for k in raw["teams"] if str(k) == tid)].get("staging", False)
        p = "teams.%s.staging" % tid
        if st is False:
            continue
        if st is not True and not isinstance(st, dict):
            v.err(p, "expected true, false or a mapping of at, r and supply, got %r" % (st,))
            continue
        d = {} if st is True else st
        v.keys(d, p, ["at", "r", "supply"], [])
        r = v.num(d, "r", p, STAGING_R, positive=True)
        slug = tid.lower()
        if not _valid_id("build_%s_staging" % slug):
            v.err(p, "team id %r gives no valid feature id (needs letters, digits and underscores)" % tid)
            continue
        foes = [t.base for k, t in teams.items() if k != tid] or [(size[0] / 2.0, size[1] / 2.0)]
        at = v.point(d["at"], p + ".at", size) if "at" in d else _staging_at(team.base, foes, r, size)
        if at is None or r <= 0:
            continue
        rid = "build_%s_staging" % slug
        pads[rid] = tid
        add("regions", [{"id": rid, "type": "plateau", "shape": "blob", "at": list(at), "r": r, "rough": 0.2, "squash": 0.9,
                         "warp": 6, "height": 0, "edge": 18, "build_site": True}], p)
        sup = d.get("supply", True)
        if sup is False:
            continue
        if sup is True:     # on the pad's rim toward the base, clear of the flat square
            dx, dy = team.base[0] - at[0], team.base[1] - at[1]
            h = math.hypot(dx, dy) or 1.0
            sup = [round(at[0] + 0.85 * r * dx / h, 1), round(at[1] + 0.85 * r * dy / h, 1)]
        elif v.point(sup, p + ".supply", size) is None:
            continue
        add("pois", [{"id": "supply_%s" % slug, "type": "supply", "at": list(sup), "team": tid}], p)
    return pads


_SETTLEMENT_CACHE: Dict[str, Tuple[Any, Dict[str, Any]]] = {}     # arguments -> (settlement, its parsed spec fragment)


def _settlement(entry: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    """Generate an entry's settlement and its spec fragment (cached: the editors reload a spec on every edit).
    Raises SpecError with messages that start with the key they are about, or with `: `."""
    from . import town
    key = json.dumps(entry, sort_keys=True, default=str)
    if key not in _SETTLEMENT_CACHE:
        try:
            s = town.generate(entry["generator"], entry["seed"], entry["size"], entry["params"], entry["id"], entry["centre"])
        except town.ParamError as e:
            raise SpecError(["." + m for m in e.errors])
        except town.GenerationError as e:
            raise SpecError([": %s" % e])
        bad = town.check(s)
        if bad:
            raise SpecError([": check failed: " + m for m in bad])
        frag = yaml.load(town.emit_spec(s), Loader=_SpecLoader)
        kinds = {d.id: d.kind for d in s.districts}
        for r in frag["regions"]:
            r["tags"] = [s.id]
            if r["id"] in kinds:
                r["kind"] = kinds[r["id"]]
        while len(_SETTLEMENT_CACHE) >= 16:
            del _SETTLEMENT_CACHE[next(iter(_SETTLEMENT_CACHE))]
        _SETTLEMENT_CACHE[key] = (s, frag)
    return _SETTLEMENT_CACHE[key]


def _expand_settlements(v: "_V", raw: Dict[str, Any], size: Tuple[float, float], add) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """The `settlements` section: each entry is generated and its features appended to the spec's sections."""
    out: List[Any] = []
    entries: List[Dict[str, Any]] = []
    items = raw.get("settlements")
    if items is None:
        return out, entries
    if not isinstance(items, list):
        v.err("settlements", "expected a list")
        return out, entries
    for i, it in enumerate(items):
        p = "settlements[%d]" % i
        if not v.keys(it, p, SETTLEMENT_KEYS, ["id", "generator"]):
            continue
        n = len(v.errors)
        centre = v.point(it["centre"], p + ".centre", size) if "centre" in it else (size[0] / 2.0, size[1] / 2.0)
        frame = it.get("size", list(size))
        if (not isinstance(frame, list) or len(frame) != 2 or not all(v.is_num(c) for c in frame)
                or any(c > m for c, m in zip(frame, size))):
            v.err(p + ".size", "expected [x, y] metres, at most the map's size, got %r" % (frame,))
        params = it.get("params") or {}
        if not isinstance(params, dict):
            v.err(p + ".params", "expected a mapping of parameter to value, got %r" % (params,))
        for k in ("id", "generator"):
            if not isinstance(it.get(k), str):
                if k in it:
                    v.err("%s.%s" % (p, k), "expected text, got %r" % (it[k],))
        if len(v.errors) > n or "id" not in it or "generator" not in it:
            continue
        entry = {"id": it["id"], "generator": it["generator"], "seed": it.get("seed", 1), "centre": list(centre),
                 "size": [float(c) for c in frame], "params": params}
        try:
            s, frag = _settlement(entry)
        except SpecError as e:
            for m in e.errors:
                v.errors.append(p + m)
            continue
        pts = raw.get("points")
        if pts is None or isinstance(pts, dict):
            pts = dict(pts or {})
            for name, at in (frag.get("points") or {}).items():
                if name in pts:
                    v.err(p, "its generated point '%s' is already a `points` entry" % name)
                pts[name] = at
            raw["points"] = pts
        for sect in ("regions", "lines", "crossings", "pois"):
            add(sect, frag.get(sect) or [], p)
        out.append(s)
        entries.append(entry)
    return out, entries


def _path_middle(path: List[Point]) -> Point:
    """Point halfway along a polyline (by length)."""
    seg = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(path[:-1], path[1:])]
    half = 0.5 * sum(seg)
    acc = 0.0
    for (a, b), d in zip(zip(path[:-1], path[1:]), seg):
        if acc + d >= half and d > 0:
            t = (half - acc) / d
            return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        acc += d
    return path[0]


def _check_joins(lines: List[Line], v: "_V") -> None:
    """`join` must name another line (by id) and the join graph must have no cycle."""
    by_id: Dict[str, List[Line]] = {}
    for ln in lines:
        if ln.id is not None:
            by_id.setdefault(ln.id, []).append(ln)
    parent: Dict[int, int] = {}
    for ln in lines:
        if ln.join is None:
            continue
        p = "lines[%d].join" % ln.index
        cands = by_id.get(ln.join, [])
        if not cands:
            v.err(p, "no line with id '%s'" % ln.join)
        elif len(cands) > 1:
            v.err(p, "line id '%s' is not unique" % ln.join)
        elif cands[0] is ln:
            v.err(p, "a line cannot join itself")
        else:
            parent[ln.index] = cands[0].index
    for start in parent:
        seen = {start}
        cur = parent[start]
        while cur in parent:
            if cur in seen:
                v.err("lines[%d].join" % start, "join cycle through lines[%d]" % cur)
                break
            seen.add(cur)
            cur = parent[cur]


_NO_POSITION = (("regions", "region"), ("lines", "line"), ("scatter", "scatter entry"), ("crossings", "crossing"))


def _reference_table(raw: Dict[str, Any], size: Tuple[float, float]) -> Tuple[Dict[str, Optional[Point]], Dict[str, str]]:
    """Point-reference targets read from the raw spec: spawn bases, `points` entries and POIs, each mapped to its
    position (None when that position is itself invalid; its own error is reported where it is parsed), plus the
    ids of features that have no position, mapped to their kind. Targets are literal positions only: no chains."""
    quiet = _V()
    refs: Dict[str, Optional[Point]] = {}
    traw = raw.get("teams")
    if isinstance(traw, dict):
        for tid, tv in traw.items():
            refs.setdefault("base_" + str(tid), quiet.point(tv.get("base"), "", size) if isinstance(tv, dict) else None)
    praw = raw.get("points")
    if isinstance(praw, dict):
        for name, pv in praw.items():
            if _valid_id(name):
                refs.setdefault(name, quiet.point(pv, "", size))
    poraw = raw.get("pois")
    if isinstance(poraw, list):
        for it in poraw:
            if isinstance(it, dict) and _valid_id(it.get("id")):
                refs.setdefault(it["id"], quiet.point(it.get("at"), "", size))
    kinds: Dict[str, str] = {}
    for sect, kind in _NO_POSITION:
        items = raw.get(sect)
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and _valid_id(it.get("id")) and it["id"] not in refs:
                    kinds.setdefault(it["id"], kind)
    return refs, kinds


def _validate(raw: Any, types: TypeTable, palette: Palette) -> Tuple[Optional[MapSpec], List[str]]:
    v = _V()
    if isinstance(raw, dict):
        versions = ", ".join(str(x) for x in SPEC_FORMAT_VERSIONS)
        if "format_version" not in raw:
            v.err("format_version", "missing required key (this mapgen reads format versions: %s)" % versions)
        elif (not isinstance(raw["format_version"], int) or isinstance(raw["format_version"], bool)
              or raw["format_version"] not in SPEC_FORMAT_VERSIONS):
            v.err("format_version", "unsupported value %r (this mapgen reads format versions: %s)"
                  % (raw["format_version"], versions))
            return None, v.errors
    top = ["format_version", "name", "brief", "size", "seed", "terrain", "teams", "points", "regions", "lines", "crossings",
           "pois", "scatter", "analysis", "output", "auto_crossings", "poi_keepout", "noise_origin",
           "settlements"]
    if not v.keys(raw, "", top, ["name", "size", "teams"]):
        return None, v.errors

    name = raw.get("name")
    if "name" in raw and (not isinstance(name, str) or not _NAME.fullmatch(name)):
        v.err("name", "must match [a-z0-9_]+ (got %r)" % (name,))
        name = "invalid"
    brief = raw.get("brief")
    brief = "" if brief is None else str(brief)
    auto_crossings = True
    if "auto_crossings" in raw:
        if not isinstance(raw["auto_crossings"], bool):
            v.err("auto_crossings", "expected true or false, got %r" % (raw["auto_crossings"],))
        else:
            auto_crossings = raw["auto_crossings"]
    poi_keepout: Dict[str, float] = {}
    if "poi_keepout" in raw:
        pk = raw["poi_keepout"]
        if not isinstance(pk, dict):
            v.err("poi_keepout", "expected a mapping of POI type to metres, got %r" % (pk,))
        else:
            for t, m in pk.items():
                if t not in types.pois:
                    v.err("poi_keepout.%s" % t, "unknown POI type %r (known: %s)" % (t, ", ".join(sorted(types.pois))))
                elif not v.is_num(m) or m <= 0:
                    v.err("poi_keepout.%s" % t, "expected a positive number of metres, got %r" % (m,))
                else:
                    poi_keepout[t] = float(m)

    size = (3000.0, 3000.0)
    sz = raw.get("size")
    if "size" in raw:
        if not isinstance(sz, (list, tuple)) or len(sz) != 2 or not all(v.is_num(c) for c in sz):
            v.err("size", "expected [x, y] of two numbers, got %r" % (sz,))
        elif not all(200 <= c <= 20000 for c in sz):
            v.err("size", "each dimension must be 200..20000 metres (got %r)" % (sz,))
        else:
            size = (float(sz[0]), float(sz[1]))

    noise_origin = (0.0, 0.0)
    if "noise_origin" in raw:
        no = raw["noise_origin"]
        if not isinstance(no, (list, tuple)) or len(no) != 2 or not all(v.is_num(c) for c in no):
            v.err("noise_origin", "expected [x, y] of two numbers, got %r" % (no,))
        else:
            noise_origin = (float(no[0]), float(no[1]))

    seed = 0
    if "seed" in raw:
        if isinstance(raw["seed"], bool) or not isinstance(raw["seed"], int):
            v.err("seed", "expected an integer, got %r" % (raw["seed"],))
        else:
            seed = raw["seed"]

    # terrain
    terrain = Terrain()
    t = raw.get("terrain")
    if t is not None and v.keys(t, "terrain", ["height_max", "base_height", "relief", "relief_scale", "water_depth", "detail",
                                           "detail_scale"], []):
        terrain = Terrain(
            height_max=v.num(t, "height_max", "terrain", 400.0, positive=True),
            base_height=v.num(t, "base_height", "terrain", 40.0),
            relief=v.num(t, "relief", "terrain", 25.0, nonneg=True),
            relief_scale=v.num(t, "relief_scale", "terrain", 1200.0, positive=True),
            water_depth=v.num(t, "water_depth", "terrain", 4.0, nonneg=True),
            detail=v.num(t, "detail", "terrain", 6.0, nonneg=True),
            detail_scale=v.num(t, "detail_scale", "terrain", 250.0, positive=True),
        )

    # teams
    teams: Dict[str, Team] = {}
    traw = raw.get("teams")
    if "teams" in raw:
        if not isinstance(traw, dict):
            v.err("teams", "expected a mapping of team id -> team")
        else:
            if len(traw) not in (2, 3):
                v.err("teams", "needs 2 or 3 teams (got %d)" % len(traw))
            for i, (tid, tv) in enumerate(traw.items()):
                tid = str(tid)
                p = "teams.%s" % tid
                if not v.keys(tv, p, ["base", "color", "name", "staging"], ["base"]):
                    continue
                base = v.point(tv["base"], p + ".base", size) if "base" in tv else None
                color = palette.teams[i % len(palette.teams)]
                if "color" in tv:
                    if isinstance(tv["color"], str) and _HEX.match(tv["color"]):
                        color = tv["color"]
                    else:
                        v.err(p + ".color", "expected a hex colour like \"#3b6fd4\" (got %r)" % (tv["color"],))
                tname = v.text(tv, "name", p) or tid
                if base is not None:
                    teams[tid] = Team(id=tid, base=base, color=color, name=tname)

    # features expanded from spec keys, appended after the written items of their section (so written items keep their index)
    generated: Dict[Tuple[str, int], str] = {}      # (section, index) -> path of the key that generated the item
    raw = dict(raw)

    def add(sect: str, items: List[Dict[str, Any]], label: str) -> None:
        have = raw.get(sect)
        if have is not None and not isinstance(have, list):
            return      # reported by the section's own check
        have = list(have or [])
        for it in items:
            generated[(sect, len(have))] = label
            have.append(it)
        raw[sect] = have
    settlements, settlement_params = _expand_settlements(v, raw, size, add)
    pads = _expand_staging(v, raw, teams, size, add) if isinstance(traw, dict) else {}

    # points: named coordinates, the targets of point references besides POIs and spawn bases
    named: Dict[str, Point] = {}
    ptraw = raw.get("points")
    if ptraw is not None:
        if not isinstance(ptraw, dict):
            v.err("points", "expected a mapping of name -> [x, y], got %s" % type(ptraw).__name__)
        else:
            for pname, pv in ptraw.items():
                pp = "points.%s" % pname
                if not _valid_id(pname):
                    v.err(pp, "name must match [a-z][a-z0-9_]* and be at most %d characters (got %r)" % (ID_MAX_LEN, pname))
                    continue
                pt = v.point(pv, pp, size)
                if pt is not None:
                    named[pname] = pt
    v.refs, v.ref_kinds = _reference_table(raw, size)

    # regions
    regions: List[Region] = []
    rraw = raw.get("regions")
    if rraw is not None:
        if not isinstance(rraw, list):
            v.err("regions", "expected a list")
            rraw = []
        for i, r in enumerate(rraw):
            p = "regions[%d]" % i
            shape = r.get("shape") if isinstance(r, dict) else None
            if isinstance(r, dict) and shape in _REGION_SHAPE_KEYS:
                extra, req = _REGION_SHAPE_KEYS[shape]
                v.keys(r, p, _REGION_COMMON + extra, ["id", "type", "shape"] + req)
            else:
                v.keys(r, p, _REGION_COMMON + sorted({k for s in _REGION_SHAPE_KEYS.values() for k in s[0]}), ["id", "type", "shape"])
                if isinstance(r, dict):
                    if "shape" in r:
                        v.err(p + ".shape", "unknown shape %r (known: blob, poly, band)" % (shape,))
                continue
            rtype = v.type_name(r, p, types.regions, "region")
            rid = _ident(v, r, p)
            reg = Region(index=i, type=rtype or "", shape=shape, seed=_feature_seed_of(v, r, p, rid))
            if "warp" in r:
                reg.warp = v.num(r, "warp", p, 0.0, nonneg=True)
            if "warp_scale" in r:
                reg.warp_scale = v.num(r, "warp_scale", p, 1.0, positive=True)
            reg.fragment = v.num(r, "fragment", p, 0.0, lo=0.0, hi=1.0)
            reg.fragment_scale = v.num(r, "fragment_scale", p, 150.0, positive=True)
            reg.id = rid or ""
            reg.label = v.text(r, "label", p)
            if "impassable" in r:
                if not isinstance(r["impassable"], bool):
                    v.err(p + ".impassable", "expected true or false, got %r" % (r["impassable"],))
                else:
                    reg.impassable = r["impassable"]
            reg.build_site = _build_site(v, r, p)
            reg.site_team = pads.get(reg.id) if ("regions", i) in generated else None
            reg.zone = _zone(v, r, p)
            if "kind" in r:
                if _valid_id(r["kind"]):
                    reg.kind = r["kind"]
                else:
                    v.err(p + ".kind", "must match [a-z][a-z0-9_]* and be at most %d characters (got %r)" % (ID_MAX_LEN, r["kind"]))
            if "tags" in r:
                if isinstance(r["tags"], list) and all(_valid_id(t) for t in r["tags"]):
                    reg.tags = list(r["tags"])
                else:
                    v.err(p + ".tags", "expected a list of names matching [a-z][a-z0-9_]*, got %r" % (r["tags"],))
            if "label_at" in r:
                reg.label_at = v.point(r["label_at"], p + ".label_at", size)
            if rtype is not None and types.regions[rtype].get("height_mode") in ("raise_flat", "flatten"):
                reg.edge = v.num(r, "edge", p, float(types.regions[rtype].get("edge", 30.0)), positive=True)
            elif rtype is not None and types.regions[rtype].get("height_mode") == "add_noise":
                reg.edge = v.num(r, "edge", p, 0.0, positive=True) if "edge" in r else None
                if "edge_side" in r:
                    reg.edge_side = v.num(r, "edge_side", p, 0.0, lo=0.0, hi=360.0) % 360.0
                    if "edge" not in r:
                        v.err(p + ".edge_side", "needs `edge`")
            elif "edge" in r:
                v.err(p + ".edge", "region type '%s' does not take an edge (only raise_flat, flatten and add_noise types do)" % rtype)
            if "edge_side" in r and (rtype is None or types.regions[rtype].get("height_mode") != "add_noise"):
                v.err(p + ".edge_side", "region type '%s' does not take an edge_side (only add_noise types do)" % rtype)
            if "height" in r:
                h = v.num(r, "height", p, 0.0, nonneg=True)
                if rtype is not None and "height" not in types.regions[rtype]:
                    v.err(p + ".height", "region type '%s' does not take a height" % rtype)
                reg.height = h
            elif rtype is not None:
                reg.height = types.regions[rtype].get("height")
            if shape == "blob":
                reg.at = v.point(r["at"], p + ".at", size, ref=True) if "at" in r else None
                reg.r = v.num(r, "r", p, 0.0, positive=True)
                reg.rough = v.num(r, "rough", p, 0.3, lo=0.0, hi=1.0)
                reg.squash = v.num(r, "squash", p, 1.0, positive=True)
                reg.angle = v.num(r, "angle", p, 0.0)
            elif shape == "poly":
                reg.points = v.points(r["points"], p + ".points", size, 3, "polygon", ref=True) if "points" in r else None
                reg.rough = v.num(r, "rough", p, 0.0, lo=0.0, hi=1.0)
            else:
                reg.path = v.points(r["path"], p + ".path", size, 2, "path", ref=True) if "path" in r else None
                reg.width = v.num(r, "width", p, 0.0, positive=True)
                reg.rough = v.num(r, "rough", p, 0.35 if rtype == "mountain" else 0.2, lo=0.0, hi=1.0)
            regions.append(reg)

    # lines
    lines: List[Line] = []
    lraw = raw.get("lines")
    if lraw is not None:
        if not isinstance(lraw, list):
            v.err("lines", "expected a list")
            lraw = []
        for i, ln in enumerate(lraw):
            p = "lines[%d]" % i
            if not v.keys(ln, p, LINE_KEYS, LINE_REQUIRED):
                continue
            lid = _ident(v, ln, p)
            ltype = v.type_name(ln, p, types.lines, "line")
            path = v.points(ln["path"], p + ".path", size, 2, "path", ref=True) if "path" in ln else None
            default_w = float(types.lines[ltype]["width"]) if ltype else 10.0
            width = v.num(ln, "width", p, default_w, positive=True)
            meander = v.num(ln, "meander", p, 0.0, nonneg=True)
            width_var = v.num(ln, "width_var", p, 0.0, lo=0.0, hi=1.0)
            meander_scale = v.num(ln, "meander_scale", p, 300.0, positive=True)
            wobble = v.num(ln, "wobble", p, 0.0, nonneg=True)
            wobble_scale = v.num(ln, "wobble_scale", p, 200.0, positive=True)
            smooth = ln.get("smooth", False)
            if not isinstance(smooth, bool):
                v.err(p + ".smooth", "expected true or false, got %r" % (smooth,))
                smooth = False
            fixed = [j for j, tok in enumerate(ln["path"]) if isinstance(tok, str)]                 if isinstance(ln.get("path"), list) else []
            join = v.text(ln, "join", p)
            join_end = ln.get("join_end", "end")
            if join_end not in ("start", "end"):
                v.err(p + ".join_end", "must be 'start' or 'end' (got %r)" % (join_end,))
                join_end = "end"
            if "join_end" in ln and "join" not in ln:
                v.err(p + ".join_end", "needs `join`")
            label_at = v.point(ln["label_at"], p + ".label_at", size) if "label_at" in ln else None
            if ltype is not None and path is not None:
                lines.append(Line(index=i, type=ltype, path=path, width=width, meander=meander,
                                  width_var=width_var, id=lid or "", label=v.text(ln, "label", p),
                                  meander_scale=meander_scale, join=join, join_end=join_end, label_at=label_at,
                                  seed=_feature_seed_of(v, ln, p, lid), wobble=wobble, wobble_scale=wobble_scale,
                                  smooth=smooth, fixed=fixed))
    _check_joins(lines, v)

    # crossings
    crossings: List[Crossing] = []
    craw = raw.get("crossings")
    if craw is not None:
        if not isinstance(craw, list):
            v.err("crossings", "expected a list")
            craw = []
        for i, c in enumerate(craw):
            p = "crossings[%d]" % i
            if not v.keys(c, p, CROSSING_KEYS, CROSSING_REQUIRED):
                continue
            cid = _ident(v, c, p) or ""
            ctype = v.type_name(c, p, types.crossings, "crossing")
            default_r = float(types.crossings[ctype]["r"]) if ctype else 25.0
            if "path" in c:
                for bad in ("at", "r"):
                    if bad in c:
                        v.err("%s.%s" % (p, bad), "a band crossing (path + width) takes no `%s`" % bad)
                if "width" not in c:
                    v.err(p + ".width", "missing required key (band crossing with `path`)")
                cpath = v.points(c["path"], p + ".path", size, 2, "path", ref=True)
                cwidth = v.num(c, "width", p, 2.0 * default_r, positive=True)
                if ctype is not None and cpath is not None:
                    crossings.append(Crossing(index=i, type=ctype, at=_path_middle(cpath), r=cwidth / 2.0,
                                              id=cid, path=cpath, width=cwidth))
                continue
            if "width" in c:
                v.err(p + ".width", "`width` needs `path` (a disc crossing takes `at` and `r`)")
            if "at" not in c:
                v.err(p + ".at", "missing required key (give `at` for a disc or `path` + `width` for a band)")
            at = v.point(c["at"], p + ".at", size, ref=True) if "at" in c else None
            r = v.num(c, "r", p, default_r, positive=True)
            if ctype is not None and at is not None:
                crossings.append(Crossing(index=i, type=ctype, at=at, r=r, id=cid))

    # pois
    pois: List[Poi] = []
    praw = raw.get("pois")
    if praw is not None:
        if not isinstance(praw, list):
            v.err("pois", "expected a list")
            praw = []
        for i, pv in enumerate(praw):
            p = "pois[%d]" % i
            if not v.keys(pv, p, POI_KEYS, POI_REQUIRED):
                continue
            pid = _ident(v, pv, p)
            ptype = v.type_name(pv, p, types.pois, "POI")
            at = v.point(pv["at"], p + ".at", size) if "at" in pv else None
            default_r = float(types.pois[ptype]["r"]) if ptype else 20.0
            r = v.num(pv, "r", p, default_r, positive=True)
            team = pv.get("team")
            if team is not None:
                team = str(team)
                if team not in teams:
                    v.err(p + ".team", "unknown team '%s' (teams: %s)" % (team, ", ".join(teams)))
            tier = pv.get("tier")
            if tier is not None and (isinstance(tier, bool) or not isinstance(tier, int)):
                v.err(p + ".tier", "expected an integer, got %r" % (tier,))
                tier = None
            if pid is not None and ptype is not None and at is not None:
                pois.append(Poi(id=pid, type=ptype, at=at, r=r, label=v.text(pv, "label", p), team=team, tier=tier))

    # scatter
    scatter: List[Scatter] = []
    sraw = raw.get("scatter")
    if sraw is not None:
        if not isinstance(sraw, list):
            v.err("scatter", "expected a list")
            sraw = []
        for i, sc in enumerate(sraw):
            p = "scatter[%d]" % i
            if not v.keys(sc, p, SCATTER_KEYS, SCATTER_REQUIRED):
                continue
            sid = _ident(v, sc, p)
            stype = v.type_name(sc, p, types.regions, "region")
            coverage = v.num(sc, "coverage", p, 0.0, lo=0.0, hi=1.0)
            within = v.points(sc["within"], p + ".within", size, 3, "polygon") if "within" in sc else None
            on: List[str] = []
            if "on" in sc:
                if not isinstance(sc["on"], list) or not sc["on"]:
                    v.err(p + ".on", "expected a non-empty list of region types")
                else:
                    for k, t_on in enumerate(sc["on"]):
                        if not isinstance(t_on, str) or t_on not in types.regions:
                            v.err("%s.on[%d]" % (p, k), "unknown region type %r (known: %s)" % (t_on, ", ".join(types.regions)))
                        else:
                            on.append(t_on)
            imp = False
            if "impassable" in sc:
                if not isinstance(sc["impassable"], bool):
                    v.err(p + ".impassable", "expected true or false, got %r" % (sc["impassable"],))
                else:
                    imp = sc["impassable"]
            if stype is not None and (within is not None or "within" not in sc):
                scatter.append(Scatter(index=i, type=stype, coverage=coverage,
                                       scale=v.num(sc, "scale", p, 300.0, positive=True),
                                       clump=v.num(sc, "clump", p, 0.3, lo=0.0, hi=1.0),
                                       avoid=v.num(sc, "avoid", p, 25.0, nonneg=True), within=within, on=on,
                                       impassable=imp, id=sid or "", seed=_feature_seed_of(v, sc, p, sid)))

    # one id namespace over bases, points, regions, lines, scatter entries, crossings and POIs
    first: Dict[str, str] = {}
    for tid in teams:
        first["base_" + tid] = "teams.%s" % tid
    holders: List[Tuple[str, Any]] = [("points.%s" % k, k) for k in (ptraw if isinstance(ptraw, dict) else {})]
    for sect in ("regions", "lines", "scatter", "crossings", "pois"):
        items = raw.get(sect)
        if isinstance(items, list):
            holders += [(generated.get((sect, i)) or "%s[%d].id" % (sect, i), it.get("id") if isinstance(it, dict) else None)
                        for i, it in enumerate(items)]
    for p, fid in holders:
        if not _valid_id(fid):
            continue
        if fid not in first:
            first[fid] = p
        elif first[fid].startswith("teams."):
            v.err(p, "'%s' is reserved for the implicit base of team %s" % (fid, fid[5:]))
        else:
            v.err(p, "duplicate id '%s' (first used at %s)" % (fid, first[fid]))

    # analysis / output
    analysis = Analysis()
    a = raw.get("analysis")
    if a is not None and v.keys(a, "analysis", ["cell", "speed", "balance_tolerance"], []):
        analysis = Analysis(
            cell=v.num(a, "cell", "analysis", 10.0, positive=True),
            speed=v.num(a, "speed", "analysis", 5.0, positive=True),
            balance_tolerance=v.num(a, "balance_tolerance", "analysis", 0.15, nonneg=True),
        )
    output = Output()
    o = raw.get("output")
    if o is not None and v.keys(o, "output", ["render_px", "heightmap_res", "splat_res", "grid_step", "splat_blend"], []):
        hres = v.integer(o, "heightmap_res", "output", 1025, 3)
        if "heightmap_res" in o and isinstance(o["heightmap_res"], int) and not isinstance(o["heightmap_res"], bool):
            n = o["heightmap_res"] - 1
            if n < 2 or (n & (n - 1)) != 0:
                v.err("output.heightmap_res", "must be 2^n+1, e.g. 513, 1025, 2049 (got %d)" % o["heightmap_res"])
        output = Output(
            render_px=v.integer(o, "render_px", "output", 1536, 64),
            heightmap_res=hres,
            splat_res=v.integer(o, "splat_res", "output", 1024, 2),
            grid_step=v.num(o, "grid_step", "output", 500.0, positive=True),
            splat_blend=_splat_blend(v, o.get("splat_blend")),
        )

    if v.errors:
        return None, v.errors
    spec = MapSpec(name=name, brief=brief, size=size, seed=seed, terrain=terrain, teams=teams, regions=regions,
                   lines=lines, crossings=crossings, pois=pois, analysis=analysis, output=output, types=types,
                   palette=palette, scatter=scatter, auto_crossings=auto_crossings,
                   poi_keepout=poi_keepout, noise_origin=noise_origin,
                   format_version=raw["format_version"], points=named,
                   generated=[raw[sect][i]["id"] for sect, i in generated]
                   + [n.id for s in settlements for n in s.graph_nodes if n.kind == "choke"],
                   generated_paths={i: raw["lines"][i]["path"] for sect, i in generated if sect == "lines"},
                   settlements=settlements, settlement_params=settlement_params)
    return spec, []


class _SpecLoader(yaml.SafeLoader):
    """YAML where only true/false are booleans, so a key named `on` (scatter) stays the string "on",
    and a key repeated within one mapping is an error."""

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                try:
                    key = self.construct_object(key_node, deep=True)
                    hash(key)
                except Exception:
                    continue
                if key in seen:
                    raise _DuplicateKey("line %d: duplicate key %r" % (key_node.start_mark.line + 1, key))
                seen.add(key)
        return super().construct_mapping(node, deep=deep)


class _DuplicateKey(yaml.YAMLError):
    """A mapping key repeated within one mapping of the spec."""


_SpecLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}
_SpecLoader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                                  list("tTfF"))


def load_spec_text(data, path_hint: Optional[str] = None, palette_path: Optional[str] = None) -> MapSpec:
    """Parse and validate spec text (UTF-8 bytes, or a str that is encoded as UTF-8). Raises SpecError listing every
    problem found. `path_hint` becomes `spec_path` (made absolute); `spec_sha256` hashes the bytes."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    try:
        raw = yaml.load(data.decode("utf-8"), Loader=_SpecLoader)
    except yaml.YAMLError as e:
        raise SpecError(["<yaml>: %s" % str(e).replace("\n", " ")])
    spec, errors = _validate(raw, load_types(), load_palette(palette_path))
    if errors:
        raise SpecError(errors)
    if path_hint is not None:
        spec.spec_path = os.path.abspath(path_hint)
    spec.spec_sha256 = hashlib.sha256(data).hexdigest()
    return spec


def load_spec(path: str, palette_path: Optional[str] = None) -> MapSpec:
    """Load and validate a map spec file. Raises SpecError listing every problem found.
    `palette_path` selects a palette file (omitted keys fall back to the default palette)."""
    with open(path, "rb") as f:
        data = f.read()
    return load_spec_text(data, path, palette_path)

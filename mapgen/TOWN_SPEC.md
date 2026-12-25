# Town layout — procedural settlement generators

Status: slices 1-3 and the water overlay (§7.5) implemented (core model, JSON, checks, preview, spec and flowgraph emitters, `town` CLI, `radial`,
`voronoi` and `grid` generators). The `wall` line type and `gate` crossing type are a prepared contract addition awaiting an approved re-baseline
(§9.1). Slices 2-6 (§14) are design; each is a backlog item in the `mapgen`
workstream (mission: `docs/missions/town-layout/MISSION.md`, evidence: `docs/investigations/2026-11-20-town-layout-*.md`).
This file is the contract those items implement. It is self-contained: a cold implementer needs nothing else except
`MAPGEN_SPEC.md` (spec schema) and `FLOWGRAPH_SPEC.md` (edge derivation).

## 1. Purpose and scope

A **settlement** is the high-level plan of a human habitat on a map of 600-1500 m per side: districts, major roads,
walls, gates, a few landmarks (squares, a citadel) and the connectivity between them. A generator produces one from
a seed and a few parameters, deterministically. The author pastes the result into a map spec and adds buildings, minor
roads and alleys by hand or with other tools.

Out of scope: buildings, minor roads, alleys, gameplay balance, symmetry, terrain fit (a later phase, §14).
A settlement spans 250-700 m; a district is at least 1 600 m2 (about 40 m across); 6-30 districts per settlement.

Dependencies are the pinned ones (`numpy`, `scipy`, `shapely`, `networkx`, `pillow`); no new dependency. Python 3.8.

## 2. Concepts

- **District**: a polygon of the settlement with a `kind` (core, market, residential, craft, harbour, citadel, temple,
  slum, outskirt). Districts do not overlap; together they tile the footprint.
- **Road**: a polyline with a class (artery, ring, boulevard, bridge, approach) and a width. Major roads run on district
  borders or through districts; ring roads are closed polylines (first point repeated).
- **Wall**: a closed polyline (outer, inner, citadel). `open_shore` lists vertex ranges that carry no wall (water side).
- **Gate**: a point on a wall where a road passes through it. A gate is where movement crosses a wall.
- **Landmark**: a square, market, citadel, fortress, temple or docks at a position with a radius.
- **Movement graph**: nodes are squares and citadels (`zone`), gates and road junctions (`choke`); edges are the road
  segments between consecutive nodes. It is the settlement's projection onto a flowgraph (§9.2).
- **District graph**: nodes are districts plus `outside`; edges are shared borders (§5).
- **Settlement id** (`sid`): `[a-z][a-z0-9_]*`, at most 16 characters, default `town`. Every feature id the settlement
  produces starts with `sid_`.

## 3. Core model (`mapgen/town/model.py`)

Pure data (dataclasses), JSON-serialisable, `format_version: 1`. All coordinates are metres in the map frame (origin
south-west, x east, y north), rounded to 0.01 m (`model.r2`, `model.pt`; never `-0.0`).

```
Settlement
  id, generator, seed, params (resolved, echoed), size [x, y], centre [x, y]
  footprint      polygon: outer boundary of the walled area (ring, first point not repeated)
  districts[]    id, key, kind, polygon, area, label, inside_wall, waterfront, landmarks[]
  roads[]        id, class, polyline, width, nodes[]
  walls[]        id, kind, polyline (closed), thickness, open_shore[[first, last], ...]
  gates[]        id, wall, at, normal, road, kind (gate | postern | water_gate)
  landmarks[]    id, kind, at, r, district, label
  water          {} without water; with it: kind, angle, rivers[], bays[], islands[], bridges[], bridge_nodes[] (§7.5)
  graph          nodes[] (id, kind, at, districts[]), edges[] (id, a, b, class, road, length, passable)
  district_graph nodes[] (id, kind: district | outside), edges[] (id, a, b, kind: adjacent | wall | bridge, length, passable, gates[], roads[])
```

JSON file `settlement.json` (`Settlement.to_json()`): keys sorted, 2-space indent, LF, trailing newline. `road.class`,
`graph.edges[].class` use the key `class` (the Python field is `cls`). `Settlement.from_json` reads it back; a
`format_version` other than 1 is an error. `size` and `centre` plus `params`, `seed`, `generator` and `id` are the complete
inputs: `generate(generator, seed, size, params, id, centre)` reproduces the file byte for byte (§8 determinism check).

Polygons are counter-clockwise rings, first point not repeated, `area` in m2 equals the polygon area within 0.5 m2.
Districts are listed plaza first, then by annulus and spoke; `roads` and `graph` nodes and edges are sorted by id.

### 3.1 Identity

Ids are structural, never list positions, so a parameter change keeps the ids of untouched features stable for
`mapgen diff` and the editor.

| feature | id | key |
|---|---|---|
| district | `<sid>_d_<key>` | radial: `plaza`, `r<annulus>s<first spoke>`; later generators: voronoi `p<n>`, grid `x<i>y<j>` (suffix `a`, `b` for split cells), bsp the split path |
| spoke road | `<sid>_spoke_<s>` | |
| ring road | `<sid>_ring_<i>` (i from 1, innermost first) | |
| wall | `<sid>_wall_outer` (later `_wall_inner`, `_wall_citadel`) | |
| gate | `<sid>_gate_<s>` (s = the spoke it terminates) | also the movement-graph node id |
| junction | `<sid>_j_r<ring>s<spoke>` | movement-graph node id |
| landmark | `<sid>_plaza`, `<sid>_citadel`, ... | the plaza id is also its movement-graph node id |
| movement edge | `<a>~<b>` with the two node ids sorted | |
| district edge | `<a>~<b>` with the two ids sorted; `<district>~outside` for the wall | |

Generated ids never exceed 64 characters (`schema.ID_MAX_LEN`): `sid` is limited to 16 and keys to 16.

## 4. Parameters and seeds (`mapgen/town/params.py`)

A generator declares `DEFS: List[ParamDef]`. `ParamDef(name, type int|float|bool, lo, hi, doc, draw_lo, draw_hi, default)`:
`[lo, hi]` is the valid range of an explicit value; a parameter without `default` is **drawn** from the seed, uniformly in
`[draw_lo, draw_hi]` (default `[lo, hi]`; bool: `draw_hi` is the probability of true); a parameter with `default` is
never drawn. `resolve(defs, seed, sid, generator, overrides)` returns the full dict: override, else default, else draw.
Drawn parameters are drawn in `DEFS` order from the stream `stage_rng(sid, generator, seed, "params")` even when
overridden, so an override never shifts another draw. Unknown names, wrong types and out-of-range values are all
collected into one `ParamError(errors)`.

`stage_rng(sid, generator, seed, stage)` is `random.Random(int(sha256("<sid>|<generator>|<seed>|<stage>")[:8]))`. Every
generator stage (`params`, `spokes`, `gates`, `wall`, ...) owns its stream, so adding a draw in one stage leaves every
other stage untouched. Noise seeds come from a stage stream (`rng.randrange(1 << 30)`), never from list positions.

The echoed `Settlement.params` are the parameters after any fitting (§7.1), so regenerating from them is a fixed point.

## 5. Graphs (`mapgen/town/graph.py`)

Both graphs are derived from the geometry by shared functions; a generator never hand-writes edges.

**Movement graph.** The generator creates `GraphNode`s (`zone` for squares and citadels, `choke` for gates and junctions) at
road polyline vertices and lists each road's `nodes` in travel order (a closed ring repeats its first node at the end).
`movement_edges(roads, nodes)` makes one edge per consecutive pair along each road: `a`, `b`, `class` and `road` of the road,
`length` the polyline length between them (m), `passable: true`. A node must coincide with a polyline vertex (same
coordinates); a repeated node pair is an error. `attach_districts(nodes, districts)` fills `GraphNode.districts` with the
ids of districts within 1 m of the node.

**District graph.** `district_graph(districts, roads, walls, gates)`: two districts are adjacent when their boundaries share
more than 1 m. The edge is `adjacent` and `passable: true`, or, when a wall polyline lies on the shared border, `wall` and
`passable: false`. `roads` lists the roads running along the border (overlap above 1 m); `gates` lists, for wall edges, the
gates within 1 m of the border. A district whose boundary lies on an `outer` wall is joined to the node `outside` the same
way (kind `wall`). A wall edge is crossable exactly when `gates` is not empty.

## 6. Generator interface and registry (`mapgen/town/registry.py`)

```python
generate(generator: str, seed: int, size=(1000, 1000), params=None, sid="town", centre=None) -> Settlement
```

Validates arguments (`ParamError` with every problem: unknown generator, seed outside 0-4294967295, `sid` form, `size` each
400-20000 m, `centre` inside the map), resolves parameters, calls the generator. `centre` defaults to the map centre and every
generator builds around it; the `organic` hub lies `hub_offset * R` from it, so an organic settlement placed off the map centre
stores the requested centre as `origin` (`centre` in the JSON is the hub). The generator raises
`GenerationError` when no layout fits (for example a map too small for the settlement).

**Absolute size.** Every generator takes the parameter `radius`: the base radius in metres (at least 60) in place of the fraction of
the map's shorter half (`radius_frac`, `extent_frac` for `grid`), so a town keeps its size whatever the map's size. It is echoed
in `params` instead of the fraction; giving both is an error. A settlement that would come within 10 m of the map edge is shrunk
to fit (`organic`: the attempt is rejected). `town generate voronoi --size 2400 2000 --centre 1190 1090 --param radius=210` places a
town of 210 m mean radius at (1190, 1090).

`GENERATORS: Dict[str, Generator]`, `Generator(name, defs, build, doc)` with
`build(params, seed, size, centre, sid) -> Settlement`. A new generator is a module `gen_<name>.py` exporting `DEFS` and
`generate`, plus one registry entry. The `town generate <name>` choices and `town list` come from the registry. A
generator returns a complete Settlement: districts, roads, walls, gates, landmarks, both graphs; `check` must pass on it.

## 7. Generators

### 7.1 `radial` (implemented; `mapgen/town/gen_radial.py`)

A polar lattice: spokes at angles cut the walled area into wedges, ring roads cut it into annuli.

Parameters (`python -m mapgen town list` prints the live table):

| name | type | valid | drawn | meaning |
|---|---|---|---|---|
| `radius_frac` | float | 0.3-0.95 | 0.45-0.75 | wall diameter as a fraction of the map's shorter side; clamped so the wall (with irregularity and elongation) stays 10 m inside the map |
| `spokes` | int | 4-14 | 5-10 | spoke count |
| `rings` | int | 1-4 | 1-3 | ring roads inside the wall |
| `ring_spacing` | float | 0.6-2.0 | 0.8-1.4 | exponent of the level radii; above 1 packs rings toward the centre |
| `plaza_frac` | float | 0.06-0.3 | 0.10-0.18 | plaza radius / wall radius (minimum 25 m) |
| `angle_jitter` | float | 0-0.3 | 0-0.25 | spoke angle jitter, fraction of the spoke spacing |
| `spoke_dropout` | float | 0-0.8 | 0-0.4 | probability that a non-core spoke starts at an outer ring |
| `wall_irregularity` | float | 0-0.2 | 0.04-0.16 | radial noise amplitude (fraction of radius) of rings and wall |
| `wall_freq` | int | 1-8 | 2-5 | noise cells around the wall |
| `elongation` | float | 1-1.6 | 1-1.3 | stretch along the rotated x axis, area preserving |
| `rotation` | float | 0-360 | 0-360 | rotation of the whole layout, degrees |
| `gates` | int | 2-12 | 3-6 | gates in the outer wall (at most `spokes`) |
| `citadel` | bool | | P(true) 0.5 | the outer wedge farthest from every gate becomes a citadel |
| `min_district_area` | float | 100-20000 | default 1600 | m2 |
| `min_ring_gap` | float | 20-200 | default 40 | smallest radial gap between plaza, rings and wall, m |

Construction:

1. Levels. With `L = rings + 1`, wall radius `R`, plaza radius `rp`: `r_i = rp + (R - rp) * (i / L) ** ring_spacing` for
   `i = 0..L` (level 0 is the plaza edge, level L the wall).
2. Angles. Spoke `s` has `theta_s = 2*pi*(s + j_s) / spokes`, `j_s` uniform in `±angle_jitter` (stage `spokes`; `j_0 >= 0`).
   A shared vertex grid is the spoke angles plus every 5 degrees, minus grid angles within 1.5 degrees of a spoke. Every
   point of the settlement is a function `P(level, grid angle)`, so polygons, roads and walls share identical vertices.
3. Point. `rel = (r_i - rp) / (R - rp)`; `rr = r_i * (1 + wall_irregularity * n(theta) * rel)` with `n` = periodic fbm
   (`noise.fbm1_periodic`, `wall_freq` cells, 2 octaves, stage `wall`); the point is `(rr cos, rr sin)` stretched by
   `(sqrt(e), 1/sqrt(e))`, rotated by `rotation`, translated to the centre, rounded (`rel = 0` keeps the plaza round).
4. Core spokes: three evenly spaced spokes (`round(k * spokes / 3)`) always reach the plaza. Every other spoke, with
   probability `spoke_dropout`, instead starts at ring `k` (uniform 1..rings): it is a district border and road only from
   that ring outward, so the wedges next to it merge in the inner annuli. Every annulus therefore has at least 3 borders.
5. Districts. The plaza is the polygon at level 0 (`kind core`, key `plaza`). Annulus `i` (between levels `i` and `i+1`) is cut
   by its present spokes into wedges, key `r<i>s<first spoke>`; kind `market` (annulus 0), `craft` (outermost), else
   `residential`. Labels are `<Kind name> <n>`, numbered per kind in list order.
6. Citadel (if `citadel`): among outermost-annulus wedges, the one whose mid-angle is farthest from every gate spoke (ties:
   smallest key); kind `citadel`, a `citadel` landmark (r 45) at its representative point.
7. Gates. `g = min(gates, spokes)`; spoke indices `int((j + off) * spokes / g)` for `j < g`, `off` uniform (stage `gates`), bumped
   to the next free spoke on collision. A gated spoke's road runs to the wall, a gate at its end (road width 14, normal =
   the outward radial direction); other spokes end at the outermost ring (width 10, no road when that is also their start).
8. Roads. Spoke polyline: the centre (when it starts at the plaza), then `P(level, theta_s)` from ring `max(start, 1)` to its
   end; nodes: the plaza, junctions `j_r<i>s<s>`, the gate. Ring `i` is a closed polyline over the grid, starting at its first
   junction; its nodes are the junctions of the spokes present at that ring, first node repeated.
9. Wall: ring at level L, thickness 8, closed. Footprint: the same ring. Landmarks: `<sid>_plaza` (square, radius `rp`, the
   plaza district) and the citadel.
10. Fit. If a ring gap is below `min_ring_gap`, or any district (the plaza included) is below `min_district_area`, drop one
    spoke (down to 4), then one ring (down to 1), and rebuild; stop with `GenerationError` when nothing remains to drop.

Expresses: concentric and wedge cities, walled cores with irregular walls, spoke-and-hub towns (refs 7, 9, 6 of the mission).
Does not express: orthogonal order, outskirts outside the wall, water.

### 7.2 `voronoi` (implemented; `mapgen/town/gen_voronoi.py`)

Voronoi-cell districts with an angular wall.

| name | type | valid | drawn | meaning |
|---|---|---|---|---|
| `patches` | int | 8-30 | 12-24 | cells of the town before merging |
| `spiral_tightness` | float | 0.8-1.2 | 0.9-1.1 | seed angle step relative to the golden angle |
| `jitter` | float | 0-1 | 0.1-0.5 | seed displacement, fraction of the mean spacing |
| `lloyd` | int | 0-3 | 1-3 | Lloyd passes |
| `centre_bias` | float | 0.7-1.6 | 0.9-1.3 | above 1 packs smaller cells toward the centre |
| `anisotropy` | float | 1-1.6 | 1-1.3 | area-preserving stretch |
| `radius_frac` | float | 0.3-0.95 | 0.45-0.75 | mean town radius / half the shorter side, clamped to fit 10 m inside the map |
| `rotation` | float | 0-360 | 0-360 | degrees |
| `cell_warp` | float | 0-0.2 | 0-0.06 | smooth sinusoidal domain warp amplitude, fraction of the town radius |
| `gates` | int | 2-8 | 3-5 | gates in the wall |
| `plaza_frac` | float | 0.02-0.2 | 0.04-0.09 | minimum plaza area / town area |
| `merge_prob` | float | 0-0.5 | 0-0.25 | probability that a district merges with a neighbour |
| `citadel` | bool | | P(true) 0.5 | the wall district farthest from every gate becomes a citadel |
| `min_district_area` | float | 100-20000 | default 1600 | m2; smaller cells merge into the neighbour with the longest shared border |

Construction: seeds on a Vogel spiral (`r = ((i+0.5)/N)^(0.5*centre_bias)`, angle `i * golden * spiral_tightness`), jittered
(stage `seeds`; seed 0 stays on the origin), continued by ghost seeds and a far ring so every town cell is bounded, relaxed
by `lloyd` passes; the first `patches` cells are the town. Cells are normalised to unit mean radius, warped (stage `warp`),
rotated, scaled and rounded once per vertex so neighbours share bit-identical vertices. Cells that touch the plaza cell only at
a corner, and cells joined only through those, are dropped. With `radius` the normalisation is repeated on the cells that remain, so the
town has that mean radius and its centroid lies on the requested centre up to the warp; with `radius_frac` it is not, so a seed that drops
cells gives a smaller town beside the centre. Cell 0 absorbs neighbours until it reaches `plaza_frac`; cells under `min_district_area` merge; then each
district merges with a random neighbour with probability `merge_prob` (stage `merge`). District key `p<lowest cell index>`;
plaza `p0` (kind core). Kinds: nearest fifth market, wall districts of the outer quarter craft, citadel, else residential.
The wall is the exterior ring of the union, unsmoothed (so it lies exactly on district borders), thickness 8. Gates are wall
vertices nearest evenly spread angles (stage `gates`), at least 40 m apart, ids `<sid>_gate_<j>` by angle. Arteries are
Dijkstra routes over the district-border graph from each gate to the nearest vertex of the road network built so far, or, for
the first, to the plaza border followed by a straight link to the plaza centre; roads never overlap (`<sid>_artery_<j>`,
width 14, a gate whose vertex is already on the network gets no road of its own). Every road vertex is a movement-graph node
(`<sid>_j_p<a>p<b>p<c>` from the districts meeting there, numeric suffix on a collision), so flowgraph edges equal movement
edges. Arteries are not Chaikin-smoothed and there are no gate-to-gate arteries or landmark weights.
A layout that fails (unbounded cell, unmergeable sliver, holed or disconnected footprint) is redrawn from the next attempt
stream (`seeds1`, `merge1`, ...), up to 8 attempts, then `GenerationError`. A wall-less regime is not implemented.
Observed: the outermost cells are large and spiky at high jitter; `radial` is the tidier choice for compact walls.

### 7.3 `grid` (implemented; `mapgen/town/gen_grid.py`)

A rotated street lattice clipped by a convex superellipse outline, a market square with boulevards radiating from it, an
optional inner circular wall. Covers walled grid towns (Hearthmoor), Manhattan-style blocks with diagonal boulevards and planned
or imperial towns with a market hub (refs 10 and 12 of the mission).

Parameters (`python -m mapgen town list` prints the live table):

| name | type | valid | drawn | meaning |
|---|---|---|---|---|
| `extent_frac` | float | 0.3-0.95 | 0.4-0.7 | outline diameter as a fraction of the map's shorter side; scaled down to stay 10 m inside the map |
| `aspect` | float | 1-1.8 | 1-1.4 | outline length / width |
| `roundness` | float | 2-12 | 3-10 | superellipse exponent: 2 ellipse, above 8 nearly a rectangle |
| `rotation` | float | 0-360 | 0-360 | rotation of the whole layout, degrees |
| `block`, `block_ratio` | float | 40-250, 0.5-2 | 70-130, 0.7-1.4 | lattice spacing along u (m) and the v / u spacing ratio |
| `spacing_jitter` | float | 0-0.3 | 0-0.25 | per-street offset, fraction of the spacing |
| `lattice_phase` | float | 0-0.5 | 0-0.5 | lattice offset from the square, fraction of the spacing (0: a street through the hub) |
| `hub_offset` | float | 0-0.4 | 0-0.2 | square distance from the outline centre, fraction of the half size, in a seeded direction |
| `plaza_frac` | float | 0.05-0.3 | 0.08-0.14 | square radius / half width (minimum 25 m, at most 40 % of the distance to the outline) |
| `boulevards` | int | 2-8 | 2-5 | boulevards from the hub to the outline |
| `boulevard_twist` | float | 0-45 | 0-45 | angle of the boulevards to the lattice axes, degrees (45: diagonals, 0: axes) |
| `boulevard_jitter` | float | 0-0.3 | 0-0.15 | angle jitter, fraction of the angular spacing |
| `gates` | int | 2-12 | 3-6 | gates in the outer wall (at most the number of street ends on it) |
| `inner_wall` | bool | | P(true) 0.4 | circular inner wall around the square |
| `inner_wall_frac` | float | 0.3-0.8 | 0.4-0.65 | inner wall radius / distance from the hub to the outline (dropped when under square radius + 30 m) |
| `citadel` | bool | | P(true) 0.4 | the district farthest from every outer gate becomes a citadel |
| `min_district_area` | float | 100-20000 | default 1600 | m2; smaller faces merge into the neighbour with the longest shared border |
| `snap` | float | 1-12 | default 3 | crossings within this distance (m) of an existing vertex share it |

Construction:

1. Outline: a superellipse `|x/a|^n + |y/b|^n = 1` (`n = roundness`, `a = R sqrt(aspect)`, `b = R / sqrt(aspect)`, `R = extent_frac *
   min(size) / 2`) sampled at 120 angles in the layout frame, rotated by `rotation`, centred on the map centre. It is convex, is the
   footprint and the outer wall, and is scaled down uniformly until it lies 10 m inside the map.
2. Hub: the market square centre, at `hub_offset` along a seeded direction (stage `hub`). The square is a regular octagon of radius
   `rm`. An optional inner wall is a 32-gon of radius `inner_wall_frac * d`, `d` the hub's distance to the outline.
3. Lattice (stage `lattice`): u-streets are lines of constant `u = (k + lattice_phase) * block + jitter`, v-streets of constant `v`
   with `block * block_ratio`, in the layout frame centred on the hub, `k` a signed integer. Each line is clipped to the outline,
   then to the outside of the square; the pieces are `artery` roads of width 10. A piece shorter than 10 m, or running within 2 m
   of a boulevard for over half its length, is dropped.
4. Boulevards (stage `boulevards`): `boulevards` rays from the hub at `boulevard_twist + k * 360 / boulevards` degrees (plus jitter)
   in the layout frame, each running to the outline; class `boulevard`, width 16, through the square to the hub.
5. Vertices. Every crossing (street x street, street x boulevard, street or boulevard x square ring or inner wall, street end on the
   outline) is one registry vertex, shared by the roads, the rings and the district polygons that pass through it; a crossing within
   `snap` metres of an existing vertex reuses it. The outline, the square ring and the inner wall receive the crossing vertices.
6. Districts: `shapely.polygonize` over the street segments (boulevards omitted inside the square), the outline, the square ring and
   the inner wall. Faces below `min_district_area` merge into the neighbour with the longest border (never across the inner wall, the
   square only when nothing else touches them). Key `plaza` for the square; every other face `x<i>y<j>` where `i`, `j` count lattice
   lines from the cell containing the hub (negative as `n<i>`, e.g. `xn1y2`), with a letter suffix (`a`, `b`, ...) when a boulevard
   or the square splits a cell into several faces. Kinds: `core` (square), `market` (touches the square), `craft` (touches the outer
   wall), else `residential`; the citadel overrides.
7. Gates. The candidates are the street and boulevard ends on the outline; the first is picked from stage `gates`, each next one
   maximises its distance to the chosen ones (boulevard ends weighted 1.5), `gates` in all; the id is `<sid>_gate_<key>` where the
   key is the boulevard (`b0`) or the lattice line with the side of the end (`u0p`, `vn1n`). Every road crossing the inner wall is an
   inner gate `<sid>_igate_<road key>` (`_2` for a second crossing of the same road). Normals: the outline's outward normal; the radial
   direction for inner gates.
8. Roads and nodes: road ids `<sid>_av_<line key>[n|p]` (suffix when the square cuts the line into a negative and a positive part),
   `<sid>_blvd_b<k>`, `<sid>_ring_1` (the square's ring road, class `ring`). Nodes: the hub (`<sid>_plaza`, zone), gates, the octagon
   corners (`<sid>_rv_<k>`), street ends on the outline that are not gates (`<sid>_e_<key>`), and every crossing of two roads
   (`<sid>_j_<key a>_<key b>`, keys sorted). Every polyline vertex of every road is a node, so the spec fragment holds no literal
   vertices and the flowgraph derivation reproduces the movement edges exactly.
9. Fit. A layout that fails (duplicate movement edge between two nodes, an unsnapped vertex, a hole, an isolated sliver) first drops
   the lattice road involved when that is the cause, then retries with `block` * 1.15 and `snap` + 1.5, up to 10 times, then
   `GenerationError`. The echoed `block` and `snap` are the ones that worked, so regenerating from them is a fixed point.

Expresses: walled grid towns, Manhattan-style blocks cut by diagonal boulevards, planned towns with an inner wall. Does not express:
the L1 nearest-centre variant (§14 slice 3, second step), outline kinds other than the superellipse (octagon, hull, hand polygon),
water, a non-convex outline. Observed: a boulevard at a small angle to a street near the hub leaves a thin triangle of district. The
tests sweep 20 seeds at default size plus a Hearthmoor-like preset (`extent_frac 0.5, roundness 8, rotation 0, boulevards 4,
boulevard_twist 0, boulevard_jitter 0, gates 4, hub_offset 0, lattice_phase 0, spacing_jitter 0, inner_wall false`, 600 m map) and a
long-block preset (`aspect 1.7, roundness 12, block 120, block_ratio 0.5, rotation 29, boulevards 2, boulevard_twist 32`).

### 7.4 Shared helpers for later generators

Slice 1 contains these in `radial` or `graph`; later slices move the generic parts out when a second user needs them:
`finalize(...)` (roads sorted, `movement_edges`, `attach_districts`, `district_graph`, build the Settlement), `planar.py`
(PSLG snapping, `shapely.polygonize` faces, ring simplification, closed-ring Chaikin), `outline.py` (footprint and wall outline
strategies: polar noise, hull, superellipse, union of patches, hand polygon), `gates.py` (gate selection with minimum angular and
metric separation, snapping to external approach points), `landmarks.py` (square, market, citadel placement rules).

### 7.5 Water overlay (implemented; `mapgen/town/water.py`)

An add-on that acts on any generator's output (`radial`, `voronoi`, `grid`). Parameters are passed like generator parameters
(`--param water=river`); `town list` prints them. With `water=none` (the default) nothing changes and `water` stays `{}`.

| name | valid | meaning |
|---|---|---|
| `water` | none, river, bay, both, edge | `river`: a river through the settlement with bridges; `bay`: coast on one side with harbour, docks and an open-shore wall; `both`: a river that runs into the bay; `edge`: a river that rounds one side outside the wall (below) |
| `water_width` | 12-80 | river width in metres (drawn 24-40) |
| `water_angle` | 0-360 | river heading, or direction of the bay or the edge river from the centre, degrees (drawn) |
| `water_bay_size` | 0.2-0.7 | bay radius / settlement radius (drawn 0.35-0.5) |
| `water_island` | bool | reserve an island site in the bay (default false) |

Only the parameters given are echoed in `params`; the resolved geometry is in `water`.

Construction (the first of up to 100 seeded attempts, stages `water0`..., whose result passes every check):

1. River: a Catmull-Rom line through 7 control points past the footprint centre at a lateral offset of at least `width/2 + 0.16 R`
   (R = footprint radius), clipped to the map, buffered by `width/2` to the river polygon. Bay: a 64-vertex blob of radius
   `water_bay_size * R` centred just outside the footprint along `water_angle`, plus a channel to the map edge; the footprint becomes the
   dry rest (`footprint` follows the shore; the bay must remove 2.5-40 % of it). A landmark within 12 m of water, a gate in or within 4 m of
   the river, or a new bank or bridge node within 10 m of an existing node rejects the attempt.
2. Districts are clipped to dry land. A piece split by the river takes the suffix `a`, `b`, ... on id and key (label gets the letter);
   a piece smaller than `min_district_area` merges into the neighbour with the longest shared border (a citadel last), or is dropped.
3. Roads are cut at the banks. A road that crosses the water is split into pieces (`<road>`, `<road>_s2`, ...) joined by a
   `<sid>_bridge_<k>` road of class `bridge` between bank nodes `<sid>_bridge_<k>_a` and `_b` (a crossing longer than `2.2 * width + 30` m is not
   bridged). A road that ends in the water ends at a `<sid>_bank_<m>` node. A gate that falls in the bay becomes a `water_gate` at the shore
   point where its road now ends (same id). Banks or districts no road crosses to are joined by a straight `artery` link `<sid>_link_<k>a/b`
   plus a bridge. Bridges are `bridge` movement-graph edges and `bridge` district-graph edges (passable, `roads` lists the bridge).
4. Walls: every wall that touches water is split at the water boundary and the edges on or in the water form `open_shore` ranges
   (`[first, last]` vertex indices; edges `first..last-1` carry no wall; the ring is rotated to start at a dry vertex). The outer wall of a bay
   settlement follows the shore. `wall_runs(wall)` returns the solid polylines; the emitters and the preview draw only those.
5. Bay: districts touching water get `waterfront`; the waterfront district with the longest shore that is not core, citadel, temple or a
   plaza district becomes the single `harbour` district; a `docks` landmark (`<sid>_docks`, r 25) sits in it near the shore.
6. After the layers (registry stage, rivers only) every bridge end meets the road network and no dry road touches the river:
   `attach_bridges` gives a bridge end that no non-bridge road reaches at a graph node a straight `street` connector `<sid>_conn_<k>` (at most 120 m, not through
   water or a wall) to the nearest road node on its bank; `trim_banks` cuts every non-bridge road end within 3 m of the river back to 6 m from it (a node
   at that end moves with it when no other road uses it; an end whose cut-away part holds a junction of another road stays), because the map renderer draws a bridge
   wherever a road reaches a river. `check` reports `bridge <id>: end <node> is not on a road` for a bridge end without a non-bridge road at its node; the
   layer check tolerates a layer street that ends up to 7 m short of a river.
7. `water` JSON: `kind`, `angle`, `rivers[]` (`id`, `polyline`, `width`, `polygon`), `bays[]` (`id`, `polygon`, `at`, `r`), `islands[]`,
   `bridges[]` (bridge road ids), `bridge_nodes[]`.

Edge river (`water=edge`): the river lies outside the settlement. Its lane is the footprint, small bays closed, widened by 16 m of
quay plus half the river width; the river follows that outline, sampled every 6 m, over 50-75 degrees to either side of
`water_angle` and leaves the map on both ends on a 40 m curve and a straight, 35-55 degrees further round, less where the straight would
run into the settlement. The nearest bank is 6-24 m from the footprint, for any settlement size. The river is clipped to the map, so
where the settlement reaches the map edge on that side it is cut there and only the part nearest the settlement remains. Districts, roads, walls and gates stay as generated, with no bridges. Districts whose
outline lies within about 26 m of the river are `waterfront`; the one with the longest frontage (not core, citadel, temple or a plaza
district) becomes the `harbour` district with the `docks` landmark. A gate on that side opens onto the quay; a road the map spec leads
across the river gets its crossing from the map (`MAPGEN_SPEC.md` 4.7). `water` holds `kind: edge`, one river and empty `bridges`.
Checks: a harbour district and a docks landmark exist and the river does not touch the footprint.

Island hook: with `water_island=true` the bay holds `islands[]` = `{id, at, r, polygon, fort: false, link: "none"}` (a 28 m or larger
disc clear of the shore). It is a reserved site only: the fort add-on may set `fort: true` and `link` to
`bridge` or `ferry` and add its district; the water overlay adds no districts or edges there. An island is emitted as a `clearing`
region over the `lake`.

Emission: the bay is a `lake` region (`shape: poly`), the river a `river` line (`smooth: true`), bridge roads are ordinary `road`
lines that cross it plus an explicit `bridge` crossing `<bridge id>_x` at the bridge midpoint (`r = width/2 + 15`); a wall with open
shore is emitted as one `wall` line per solid run (`<wall id>`, `<wall id>_2`, ...). Preview: water is a dark grey with light
horizontal lines, shown under the districts.

Checks (`check_water`, part of `check`): no district overlaps the water (1 m2); the districts tile the footprint minus the water; no gate
lies in the water and a `water_gate` is within 1 m of it; a non-bridge road runs at most 0.5 m through water; a bridge is class `bridge`,
has two nodes on the banks, spans water and is a movement-graph edge; every `open_shore` range starts and ends on the shore and lies on
the water, every other wall edge is dry; a bay has a `harbour` district, a `docks` landmark within 80 m of the water and an outer wall with
an open shore; islands lie inside the bay. `water_gate` gates are exempt from the "lies on a wall edge" check, whose wall edges exclude
open shore. Connectivity across bridges is the ordinary reachability check: the movement graph is connected only through the bridges.

Known limit: `flowgraph check --strict` binds a node to a `points` entry within 30 m, so two bridge or bank nodes of different roads closer
than 30 m (dense `grid` lattices) can derive wrong edges; the generator rejects only a bank or bridge node within 10 m of an existing node.

Does not express: ferries and island links (the hook only), tidal flats, quays and moles, a river fork, a river leaving through a
gate, terrain height along the banks.

### 7.6 Fort add-on (implemented; `mapgen/town/fort.py`)

A post-processing step on any generator's Settlement, selected by parameters that every generator accepts (they are not part of
the generator's own parameter set and are echoed in `params` only when active):

| parameter | values | meaning |
|---|---|---|
| `fort` | `none` (default), `corner`, `centre`, `peninsula`, `island` | placement of the main fort |
| `fort_shape` | `auto` (default), `rectangle`, `star` | `auto` is a star on `voronoi`, else a rectangle |
| `fort_size` | 0.08-0.45, default 0.22 | fort half extent as a fraction of the settlement radius (floor: area >= 3000 m2) |
| `fort_outposts` | 0-4, default 0 | extra detached fortified sites outside the outer wall |

Placements. `corner`: the polygon sits on an outer-wall vertex, pointing at it from the centre, clipped to the footprint. `centre`:
an interior site clear of the plaza and of every gate by 40 m; when none exists it falls back to `corner`. `peninsula`: the polygon
straddles the outer wall, the footprint and the `outer` wall ring grow to the union. `island`: a detached fort outside the footprint
(no water exists without the overlay; the site is reached by an `approach` road from an unused outer gate). Candidates are drawn from
the `fort` stage stream (60-360 attempts, sizes 1.0, 0.8, 0.6) and the first that passes `check` wins; none fitting raises `GenerationError`.

Inner fort (`corner`, `centre`, `peninsula`). The polygon F is subtracted from the districts; remainder pieces under
`min_district_area`, and a whole district that holds F as a hole, are absorbed into F; larger pieces stay districts (a split gets the
suffix `_b`, `_c`, ... on id and key). F becomes district `<sid>_d_fort` (kind `citadel`, label `Fortress`), landmark `<sid>_fort`
(`fortress`, also the `zone` node), wall `<sid>_wall_fort` (kind `citadel`, thickness 7, `towers`). A candidate is rejected when F
(or the absorbed F) lies within 8 m of a gate, meets a non-outer wall or covers the plaza or core. Roads crossing F are cut at its
wall; pieces with no node vanish; ids of the second and later pieces take the suffix `_b`, ... and a gate whose road was cut
points at the piece that carries it. Two gates are placed on road crossings: `<sid>_gate_fort_in` (nearest the plaza) and
`<sid>_gate_fort_out` (far from it); a gate without a crossing road gets a straight `artery` link `<sid>_fort_link_<in|out>` to the
nearest node. Road `<sid>_fort_road` (`artery`) runs gate in - fort node - gate out. New vertices are inserted into every ring that
passes through them (tolerance 0.02 m), so shared borders stay bit-identical. Movement graph nodes without a road are dropped,
components are joined by straight `artery` links `<sid>_fort_link<k>`, and both graphs are rebuilt.

Detached forts (`island`, `fort_outposts`). Placed 55-110 m beyond an unused outer gate along its normal, at least 30 m from the
footprint and 25 m from each other, inside the map margin; a gate with no room is skipped, so fewer outposts than requested can
result. Each is district `<sid>_d_o<n>` (kind `citadel`, `inside_wall` false, excluded from the footprint coverage check), wall
`<sid>_wall_o<n>`, gate `<sid>_gate_o<n>`, landmark and node `<sid>_o<n>`, and `approach` road `<sid>_apr_o<n>` from the outer gate. The
district graph joins it to `outside` by a non-passable `wall` edge that lists its gate.

Wall towers. `Wall.towers` (JSON key `towers`, omitted when empty) lists the convex corners of a fort wall turning by more than
30 degrees: rectangle corners, star bastion tips. `emit_spec` does not emit them; `fort_preview.render_fort` draws them as dark
squares and widens the view to outlying forts.

Not implemented: the `radial` `citadel` wedge as a fort placement, water-bound sites (the water overlay offers an island hook), and
wall towers in the spec fragment.

## 8. Checks (`mapgen/town/check.py`)

`check(settlement) -> List[str]` (empty = pass), also run by `town generate` before it writes anything and by `town check`:

- every district polygon is valid; `area` matches the polygon; area at least `params.min_district_area`;
- districts do not overlap (shared area at most 1 m2) and their union equals the footprint within 1 %;
- the footprint is valid and lies inside the map;
- each wall is a closed simple ring; exactly one `outer` wall; at least 2 gates on it;
- each gate lies within 1 m of its wall and of its road, and has a unit normal;
- every district is reachable from `outside` in the district graph (wall edges crossable only with gates); every gate lies
  on a wall edge of that graph;
- the movement graph is connected, every gate is one of its nodes;
- feature ids are unique; graph node ids do not clash with district, road or wall ids; every road node exists.

`check_determinism(settlement)` regenerates from the settlement's own inputs and compares `to_json()` byte for byte, and checks the
JSON round trip. Tests run both over 20 seeds per generator (§13). Every later generator adds its invariants here (for water:
every wall opening is a gate or an `open_shore` range (implemented, §7.5); every approach point lies within 30 m of a gate).

## 9. Mapping onto the map spec

### 9.1 Spec fragment (`emit_spec`, `town generate` writes `spec_fragment.yaml`)

Form A: an offline generator. The author pastes each list of the fragment under the same key of a spec. No spec schema
change. The text comes from a fixed template (numbers with at most 2 decimals), so the same settlement gives identical text.

Form B: the spec's `settlements` section (`MAPGEN_SPEC.md` 4.10) lists generator, seed, centre and parameters, and loading the spec
appends the same fragment, with `kind` and `tags` on the regions.

| settlement | spec feature |
|---|---|
| district | `regions` entry `{ id: <sid>_d_<key>, seed, type: town, shape: poly, points, rough: 0, label }`; `rough: 0` and the default `warp: 0` keep the planned polygon |
| road | `lines` entry, type `road`, `smooth: true`, `width`; `path` holds point references for nodes and `[x, y]` for other vertices (ring roads) |
| wall | `lines` entry, type `wall`, `width` = thickness, `path` = the closed polyline |
| gate | a `points` entry `<sid>_gate_<s>` and a `crossings` entry `{ id: <sid>_gate_<s>_x, type: gate, at: <sid>_gate_<s> }`; the crossing overrides the wall's impassable cost |
| junction | a `points` entry `<sid>_j_r<i>s<s>` |
| square, citadel, other landmarks | `pois` entry, type `landmark`, `r`, `label` (change to `keep_site` or `capture` to make an objective) |

`seed` of each region and line is `schema.feature_seed(id)`. District `kind` and `waterfront` travel in
`settlement.json` only; all districts use the `town` splat.

### 9.1 District naming

Only top-level (depth-0) districts are named, 3-5 per settlement; every deeper district is unnamed and keeps only its stable id
(`<sid>_d_...`) for checks, graphs and the spec. Implementation: `mapgen/town/naming.py` (`district_names`), used by `emit_spec` and the preview.

- Group: each emitted district belongs to its depth-0 ancestor (itself when not subdivided); a group's kind is its dominant kind by area.
- Selection: groups of kind `outskirt` are never named. The rest are ranked by `area x weight(kind)` (citadel 3, harbour 2.5, core and market 2, temple 1.5, craft 1.2, residential 1, slum 0.8; ties by id) and the first 5 are named; the others stay unnamed.
- Names: drawn per kind from a pool (`Market Quarter`, `Harbourside`, `Citadel`, `Old Town`, `Smiths' Quarter`, ...) in an order shuffled by a stream seeded from the settlement id, without repeats (a pool exhausted repeats a name with a numeric suffix).
- Carrier: the name is the `label` of the group's largest emitted district (ties by id), so each name appears once on the map. Every other `town` region is emitted without a `label` key (`label` is optional on regions in the spec format, so `validate` and `flowgraph check --strict` accept them). `settlement.json` keeps the generator labels.
- Flow nodes: only landmarks (`Central Plaza`, `Citadel`, `Fortress`) and gates carry a `name`; districts are not flow nodes. POI labels are unchanged.
- Preview: only named districts are labelled (name at the carrier's centroid); keys and layer ids are not drawn.

The type table has line type `wall` (cost inf, `los: true`, splat `rock`, width 8; palette `#f2e6c8`, drawn as a pale band on a
dark casing with crenellation ticks) and crossing type `gate` (cost 0.6, `r` 12; palette `#ffd23f`, drawn with an arch); both are
separated from `cliff` and `ramp` by lightness and shape, and `python -m mapgen palette` passes with them. The emitter always
writes `wall` and `gate`.

### 9.2 Flowgraph fragment (`emit_flow`, `flow_fragment.yaml`)

The movement graph as `nodes:` and `edges:` entries (node ids equal the spec feature ids, which is the default `bind`; `zone`
for squares and citadels, `choke` for gates and junctions; each edge's `name` is its road id). A flowgraph needs two spawn
nodes, which a settlement does not have, so this is a fragment: merge it into a `*.flow.yaml` that adds spawns and links
them to gates. Rule: the flowgraph edge derivation pairs consecutive resolved vertices of each `road` line (`FLOWGRAPH_SPEC.md`
§4); the emitted paths use point references for every node, so the derived edges are exactly the movement edges. Literal ring
vertices resolve to the nearest node within 30 m, which `min_ring_gap` (40 m) keeps from reaching a different ring. Citadels are
`landmark` POIs and so never count as extra nodes under `flowgraph check --strict`.

District nodes are not emitted (an artery runs on district borders, not through district centres); they stay in
`settlement.json`. A `flowgraph check` extension for district nodes is a candidate follow-up.

## 10. Preview (`mapgen/town/render.py`)

`render_png(settlement, px=900) -> PIL.Image`, `render_sheet([settlements], px=700)` (side by side). Colour-blind safe:
district kinds differ by grey level and pattern (core lightest; market dots; residential plain; craft hatch; harbour grid;
citadel dark crosshatch), roads are white on a dark casing, the wall is a dark band with a light core, gates are white
diamonds, the plaza a ring with a cross, each district shows its key. View: the settlement's footprint plus 12 % margin.

## 11. CLI (`mapgen/town/cli.py`, wired in `__main__.py`)

```
town generate <generator> [--seed N=1] [--size X Y=1000 1000] [--centre X Y=map centre] [--id SID=town] [--param NAME=VALUE ...] [--out DIR]
town check    <settlement.json>...
town preview  <settlement.json>... --out <png> [--force]
town list
```

`generate` resolves and builds, runs `check`, and writes `settlement.json`, `preview.png`, `spec_fragment.yaml` and
`flow_fragment.yaml` into `--out` (default `out/town_<id>_<generator>_<seed>`, files overwritten: `out/` is derived). It prints
`OK: ...` and exits 0. Exit 1: argument or parameter errors (all listed), `GenerationError`, a failing check. `check` runs
`check` plus `check_determinism` per file (`OK:` or `FAIL:` with the failures; exit 1 on any failure, a missing file or a
file that is not a settlement). `preview` refuses an existing `--out` without `--force`. `list` prints every generator with its
parameter table.

## 12. Module layout (`mapgen/town/`)

```
__init__.py     public API: generate, check, check_determinism, emit_spec, emit_flow, render_png, render_sheet, ...
model.py        dataclasses, to_dict/from_dict/to_json/from_json, rounding helpers
params.py       ParamDef, resolve, stage_rng, ParamError
graph.py        movement_edges, attach_districts, district_graph
check.py        check, check_determinism
registry.py     GENERATORS, generate
gen_radial.py   slice 1
gen_voronoi.py  slice 2
gen_grid.py     slice 3
water.py        water overlay (§7.5): rivers, bays, bridges, open-shore walls, harbour, island hook
emit_spec.py    Settlement -> spec YAML fragment
emit_flow.py    Settlement -> flowgraph fragment
render.py       preview PNG
cli.py          `town` command group
fort.py         fort add-on (�7.6): fortress, wall towers, outlying forts
fort_preview.py preview with towers and outlying forts
layers.py       layer subdivision (TOWN_LAYERS_SPEC.md): apply, stitching, boundary streets, junction nodes
layers_params.py `layers` parameter: dict and CLI string forms, validation, echo
layerfill.py    fill contract (Fill, SubRoad, Frame, Unfit) and the shared tail of every fill
fill_grid.py, fill_radial.py, fill_voronoi.py   polygon fills used by layers
(later)         planar.py, outline.py, gates.py, landmarks.py, gen_bsp.py, gen_hybrid.py
```

## 13. Tests (`tests/test_town_*.py`)

Slice 1 (`tests/test_town_radial.py`): checks and determinism over 20 seeds; identical JSON for the same seed; different seeds
differ; parameter resolution, overrides do not shift other draws, bad arguments; JSON round trip; structure counts; each
check catches a deliberately broken settlement; the emitted fragment inside a full spec loads (`schema.load_spec_text`) and,
with two spawn nodes linked to gates, passes `flowgraph check --strict`; emitter determinism; preview sizes; CLI exit codes and
byte-identical output for the same seed. Every later generator repeats the 20-seed sweep, the determinism test and the
fragment round trip. Nothing under `maps/` or `tests/baselines/` changes; fragments become committed maps only after the owner
approves a baseline.

## 14. Slices (waves for the remaining generators)

Each slice is independently mergeable and adds a generator to the registry plus its tests; slices 2-4 depend only on slice 1.

2. **`voronoi`** (implemented, section 7.2; original design: Watabou style). Seeds on an outward spiral, jittered, 1-3 Lloyd iterations
   (`scipy.spatial.Voronoi`, clipped with shapely); the N inner cells form the town, each cell (or a merge of small ones) a
   district `p<n>`; arteries are shortest paths (`networkx.astar_path`) over the Voronoi edge graph from each gate to the plaza and
   between gates, Chaikin-smoothed; the wall is the simplified, smoothed exterior ring of the union; gates are wall vertices at
   spread angles. Parameters: patch count 8-30, spiral tightness, jitter, Lloyd iterations, centre bias, anisotropy, wall on/off,
   gate count, plaza size, merge probability, landmark weights; "chaotic" = high jitter, one Lloyd pass, domain warp. Extracts
   `planar.py`, `outline.py`, `gates.py`, `landmarks.py` and `finalize` from `gen_radial`. Roads here run on district borders, so
   junction nodes sit at Voronoi vertices (ids `j_p<a>p<b>p<c>`).
3. **`grid`** (Manhattan; implemented, §7.3). The L1 variant (nearest-centre labels under the L1 metric, vectorised with
   `skimage.measure.find_contours`) is a second step, not implemented; so are the octagon, hull and hand-polygon outlines. Optional
   `bsp` generator (recursive splits, split depth decides road versus border) shares the outline code.
4. **Fort add-on** (implemented as `fort.py`, �7.6): rectangle with corner towers or star bastions; placements `corner`, `centre`, `peninsula`, `island`; own `citadel` wall with inward and outward gate, `citadel` district, `fortress` landmark, outlying forts.
5. **Water overlay** (implemented as `water.py`, §7.5): river with bridges, bay with harbour and open-shore wall, island-site hook for the fort add-on.
6. **Organic and hybrid**. A road-first generator (hub points connected by weighted shortest paths over a cost grid, faces by
   `shapely.polygonize`) and composition (core partition A inside a disc, outskirts partition B in the annulus, core arteries
   continued to the outer wall; overlay of boulevards or a second wall). Terrain fit (nestle against a mountain, wrap a bay: footprint
   from slope, lattice aligned with contours) comes after.

7. **Layers** (implemented; design and status in `TOWN_LAYERS_SPEC.md`): `--param layers=...` subdivides districts of any generator with a grid, radial or Voronoi fill, to depth 3; a settlement without `layers` is unchanged.

## 15. Implementation notes

- Shared vertices: every coordinate is rounded at the point function, so adjacent districts, ring roads and the wall
  contain bit-identical vertices; adjacency, `roads` along borders and gate-on-wall tests rely on it.
- The elongated plaza polygon is an ellipse while the plaza landmark radius is `rp`; the landmark is a position and radius for
  downstream tools, not an outline.
- A spoke that starts at an outer ring (`spoke_dropout`) still owns junctions on every ring it crosses; an ungated spoke whose start
  equals the outermost ring has junction nodes but no spoke road.

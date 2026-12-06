# JIS mesh cells and log-scale panels — design (TASK-26)

Date: 2026-12-06. Status: draft for North's approval. Builds on `qgis_compose_panels`
(TASK-22, v1.16; v1.24 at time of writing) and follows `qgis_make_grid` (v1.25) for writing
cell polygons.

## Intent

Mesh-grid maps were the most common gap in the 2026-10-30 recon. GUFM had about 10 scripts
(Oct 5–13), including the UMFM study-area paper figure. PFLOW had GPS, Docomo and census
validation maps. Both projects draw 500 m and 1 km Japan Standard Mesh (JIS X 0410) cells by
hand in matplotlib, as rectangles or as square dots at cell centres, because no tool turns a
mesh-code column into polygons. Only the 1 km grid exists as a file (`assets/zones_mesh_l3.gpkg`).

The first figure is for the PFLOW validation section of the BigData 2026 paper
(`PFLOW/20_taxi/papers/bigdata2026`, §"Level 2: Tachograph Bands and the GPS Contrast",
`\label{sec:gpsval}`). The text reports "R² = 0.43 on a 500 m mesh" between simulated taxi
pickups and GPS road-vehicle origins, and calls the GPS panel "diffuse" and "commute-shaped".
No figure draws the 500 m comparison; Fig. 4 (`fig_gps`) shows it only by ward and by hour.
The new figure shows it directly. The current stand-in, `gps_val/figures.py::mesh_choropleth`,
draws square dots with a separate colour bar per panel, so its colours cannot be compared.

## Goals

1. **`qgis_mesh_cells`**: a new tool that writes a polygon file (`.gpkg` or `.geojson`) with
   one square per JIS mesh code found in a CSV column. Levels 3 (1 km, 8 digits) and 4
   (500 m, 9 digits). The key field holds the code text, so the cells join back to the same
   CSV.
2. **`qgis_compose_panels(scale="log")`**: a log colour scale, shared like the linear one.
3. **`qgis_compose_panels(boundary_paths=[...])`**: thin outlines of any line or polygon
   files drawn over every panel.
4. **`qgis_compose_panels(map_crs=...)`**: draw every panel in a chosen projection. Today a
   panel is drawn in the zones' own CRS, so cells in degrees come out about 23% too wide at
   Tokyo's latitude (1/cos 35.7°). North chose this fix on 2026-12-06 (option b).
5. **The figure**, as acceptance: 1 × 2 panels, simulated pickups | GPS road-vehicle origins.
   500 m cells over the 武三 area (23 wards + Musashino + Mitaka, 139.56–139.92 E,
   35.50–35.82 N), each side as its share (%) of its own total, one shared log colour bar,
   light grey where a panel has no value, thin 23-ward outlines, borderless cells, drawn in
   JGD2011 / Japan Plane Rectangular CS IX (EPSG:6677) so cells keep their ground shape,
   vector PDF.

## Non-goals

- **Counting points into cells.** PFLOW counts both sides with `gps_val/spatial_bin.py`, the
  code behind R² = 0.43. The tool never reads raw points. (`qgis_aggregate_to_zones` over the
  cells could count non-personal points later; not in scope.)
- Mesh levels other than 3 and 4 (80 km, 10 km, 250 m, 125 m). The decoder can grow later.
- A full grid over an extent, including empty cells. Cells exist only for listed codes.
- Outlines for Musashino and Mitaka (option c, a later download; `boundary_paths` takes any
  file, so no code change).
- The PFLOW script that writes the input CSV: a separate PFLOW task (see Acceptance).
- Compound mode: full mode only, like the other recent tools.
- A log scale with `difference_columns`: differences can be negative, so the combination is
  refused.

## Anti-goals (failure even if it "works")

- A drawn grid that drifts from the one the R² was computed on. The decoder must agree with
  PFLOW's `spatial_bin` and GUFM's `mobility.vocab` on every pinned code.
- The tool ever reading raw GPS or survey points.
- A log scale that silently drops values. Values ≤ 0 or non-finite are reported in the
  result, not hidden.
- Overwriting `assets/zones_mesh_l3.gpkg` (refused, as `qgis_make_grid` refuses it).

## Constraints

- `qgis_mcp_workflows_plugin/` stays Python 3.9- and PyQt6-compatible. Enums go through
  `compat.py`.
- The decoder is pure Python, kept as twin copies in `src/qgis_mcp_workflows/` and
  `qgis_mcp_workflows_plugin/`, with a test that checks the texts match. `grid.py` sets this
  pattern, because the server wheel does not ship the plugin package and QGIS does not import
  the server package.
- Every error ends with `Next:`. Paths go through `user_abs`. Outputs go through
  `_geometry_output` (`.gpkg` / `.geojson`).
- Provenance:
  - the cells file is a written file (`MeshCellsResult` gets a `WRITTEN_BY_MODEL` entry);
  - `value_csv` is an input;
  - `boundary_paths` must join `INPUT_LIST_ARGS` in `provenance.py`, because the drift guard
    requires every path-like argument to be registered.
- Personal data: the inputs are k-anonymised aggregates (`k_anonymity = 10`; GPS cells under
  10 trips are dropped upstream). The tool sees mesh codes and numbers only.

## Approaches (North picked A, 2026-12-06)

- **A. A new tool that writes the grid as a file (picked).** `qgis_mesh_cells` writes the
  cells. `qgis_compose_panels(zones_path=<cells>, join_field="mesh")` draws them as it draws
  any zones.
  - One decoder serves this figure, GUFM's maps, the choropleth and spatial join.
  - Provenance links the figure to the cells file, so `qgis_export_session` replays the chain.
  - Cost: two calls instead of one.
- **B. A mesh mode inside the panel tool** (`mesh_level=4` instead of `zones_path`, cells built
  in memory). One call, no extra file, but only the panel tool gains mesh support. Rejected:
  GUFM's single maps and category maps would need it again elsewhere.
- **C. Both** (A now, B as a shortcut). More to build and test for no gain on this figure.
  Rejected for now.

## Design (decided)

### `qgis_mesh_cells`

```
qgis_mesh_cells(
    value_csv: str,                # CSV with a mesh-code column
    output_path: str,              # .gpkg or .geojson (absolute)
    mesh_field: str = "mesh",      # column holding the codes
) -> MeshCellsResult
```

- **Codes are text.** A code must be 8 digits (level 3) or 9 digits (level 4), with valid
  digit ranges:
  - first-order lat ≥ 30, lon from 22 to 53;
  - second-order digits 0–7;
  - third-order digits 0–9;
  - the quadrant digit 1–4 (1 SW, 2 SE, 3 NW, 4 NE).

  Blank cells are skipped and counted. Anything else is refused with up to 5 samples (e.g.
  `533946113.0`, `5339461`). The hint says codes must be written as text, matching the panel
  tool's text keys ("13101 is not 13101.0"). Duplicate codes collapse to one cell.
- **One level per file.** A column mixing 8- and 9-digit codes is refused with counts of
  each.
- **Geometry.** Each cell is the exact rectangle of its code:
  - level 3: 1/120° lat × 1/80° lon;
  - level 4: half of each;
  - SW corner from the standard formula, the same arithmetic as `spatial_bin.mesh_centroid`
    minus the half-cell offset.
- **CRS: EPSG:6668** (JGD2011 geographic, the datum JIS X 0410 is defined on). QGIS draws it
  with the EPSG:4326 ward file through a sub-metre transform. *(Claude's call; see the list
  at the end.)*
- **Fields:**
  - the key field, named like `mesh_field` (default `mesh`), string, the code text, so
    `join_field=mesh_field` works against the same CSV;
  - `level` (3 or 4).
- **Limits:**
  - `grid.MAX_CELLS` (250,000) applies;
  - `output_path` must not be `assets/zones_mesh_l3.gpkg`;
  - a CSV without `mesh_field` raises `FieldNotFoundError`;
  - a CSV with no valid codes is refused.
- **Result** `MeshCellsResult`:
  - `output_path`, `n_output`, `level`, `cell_size_deg` (`[dlon, dlat]`);
  - `extent` (lon/lat), `crs`, `id_field`;
  - `n_blank`, `n_duplicate`.
- **Plugin side.** A new handler builds a memory layer and writes it with the existing
  `_write_features`, as `make_grid` does. The server sends the validated codes; the plugin
  decodes them with its copy of the decoder.

### `qgis_compose_panels(scale="log")`

- New argument `scale: Literal["linear", "log"] = "linear"`. Linear behaviour is unchanged.
- **Under log:**
  - a value ≤ 0 or non-finite counts as "no value" for that zone (grey under
    `unmatched="nodata"`, hidden under `"hide"`);
  - the result reports how many were dropped per panel;
  - a blank cell (no row, or an empty value, such as a k-masked GPS cell) is "no value" as
    under linear and is not counted as dropped;
  - `vmin` defaults to the group's smallest positive value, and an explicit `vmin` must be
    greater than 0;
  - `cap_percentile` is taken on the group's positive values (the ones the log scale keeps),
    and the cap is then logged;
  - `PanelGroup` reports vmin, vmax and data max in real units, not log10.
- **Mechanism.** The server sends the plugin log10 values and log10 bounds. The plugin's
  linear colour mapping then becomes a log scale with no plugin change. Tick labels are
  formatted from the real values with `tick_format`.
- **Ticks** fall on powers of ten inside the scale (e.g. 0.01, 0.1, 1). If fewer than two
  decades fall inside, `n_ticks` log-spaced ticks are used instead. A capped scale keeps its
  top tick at the cap, labelled `≥ x`.
- **Refused:** `scale="log"` with `difference_columns`; `scale="log"` with a group whose
  values are all ≤ 0 (`Next:` hint: use linear, or fix the inputs).
- `PanelGroup` reports `scale`.

### `qgis_compose_panels(boundary_paths=[...])`

- New arguments:
  - `boundary_paths: list[str] | None = None`;
  - `boundary_width_mm: float = 0.25`;
  - `boundary_color: str = "#333333"`.
- Each file (line or polygon) is drawn above the data in every panel, as outline only (no
  fill), in the boundary file's own CRS, reprojected to the panel CRS by QGIS.
- Boundaries do not change the default extent: it stays the zones drawn plus 2%.
- An unreadable file is refused before drawing, naming the file (`LayerNotFoundError` with
  `Next:`).
- `boundary_paths` joins `INPUT_LIST_ARGS`, so the sidecar records each file.

### `qgis_compose_panels(map_crs=...)`

- New argument `map_crs: str | None = None`, for example `"EPSG:6677"`. A bare integer is an
  EPSG code. `None` keeps today's behaviour: each panel is drawn in the zones' CRS, so
  existing figures do not change.
- Every map item is drawn in `map_crs`. QGIS reprojects the zone copies and the
  `boundary_paths` layers on the fly.
- `extent` and `panel_extents` stay in the zones' CRS, as documented today. They are
  transformed to `map_crs` as bounding boxes. The default extent (zones drawn plus 2%) is
  computed the same way, and the 2% pad is applied in `map_crs`.
- An invalid `map_crs` is refused with a `Next:` hint before anything is drawn.
- **An old plugin must not silently ignore it.** A QGIS Desktop session started before the
  update would swallow `map_crs` and `boundary_paths` in `**kwargs` and draw the stretched,
  outline-free map without an error. So the plugin echoes `map_crs` and `n_boundaries` in its
  result. When either was requested and is missing from the result, the server raises the
  restart-QGIS hint, as `get_field_values` does for an old plugin (TASK-24).
- `PanelsResult` reports `map_crs` (authid or WKT).
- `scale="log"` needs no plugin change (the server sends log10 values), so it needs no echo.

### Borderless cells

500 m cells read best without cell borders. The panel tool's `outline_color` is expected to
accept `"transparent"` already (QGIS reads colour names). The build adds a test that renders
`outline_color="transparent"` and checks a cell edge pixel. If it fails, the fix is to map
`"transparent"` (and `"none"`) to no stroke in `_panel_layer`.

## Acceptance

1. Unit tests for the decoder: digit-range refusals, mixed levels, blanks and duplicates. The
   rectangle for each pinned code must match:
   - PFLOW `spatial_bin.to_mesh_code` / `mesh_centroid`;
   - GUFM `mobility.vocab.mesh_code` / `mesh_code_l4`.

   The pinned vectors are computed once by running those functions read-only, and recorded
   in the test with their source named. Include `533946113` (Tokyo Station, NW) and one code
   per quadrant.
2. FakeExecutor tests for `qgis_mesh_cells` arguments and dispatch. Live tests:
   - a written `.gpkg` and `.geojson` load in QGIS with the right count, CRS and key text;
   - a cell's bounds equal its decoded rectangle.
3. Panel tests for `scale="log"`:
   - decade ticks;
   - drop counts;
   - `vmin` refusal;
   - log + difference refused;
   - live: a value one decade above another maps to the expected ramp position.
4. Panel tests for `boundary_paths`: outline drawn over a panel (pixel check), extent
   unchanged, sidecar lists the file; borderless test as above.
5. Panel tests for `map_crs`:
   - live: one 500 m cell drawn under `map_crs="EPSG:6677"` has a page width:height ratio
     within 2% of its ground ratio (about 1.22), against about 1.5 without `map_crs`;
   - `extent` given in the zones' CRS still frames the same area;
   - an invalid CRS is refused;
   - a plugin result without the `map_crs` echo raises the restart hint (FakeExecutor).
6. **The figure**, end to end on synthetic data, through the MCP layer:
   - `qgis_mesh_cells` on a CSV of 500 m codes over 武三;
   - then `qgis_compose_panels` with 1 × 2, `scale="log"`, `unmatched="nodata"`,
     `boundary_paths=[assets/zones_tokyo23.gpkg]`, `outline_color="transparent"`,
     `map_crs="EPSG:6677"`, `width_mm=88.9` (IEEE column);
   - PDF written, sidecars chain (`made_by`), replay works.
7. Docs, version 1.27.0, tool count 37 (36 workflow + `qgis_eval`); full suite and pinned
   ruff green; plugin parses as 3.9.

**Follow-up in PFLOW (separate task, North's go-ahead needed to write there).** A script
writes `mesh, sim_share_pct, gps_share_pct` from the same inputs as the R² = 0.43 result.
GPS comes from `road_surface_mesh_hour.csv` summed over hours, already k-masked; the
simulated side comes from the seed runs' pickups, counted with `spatial_bin.to_mesh_code`.
The build first confirms which GPS surface the paper's R² used. Claude then renders
`fig_gps_mesh.pdf` with the tools, and North places it.

## Left to the builder

- Decoder internals; generating the pinned vectors from PFLOW and GUFM (read-only).
- Thinning a decade tick that would collide with a capped `≥ x` top tick.
- Exception class names, and whether a dedicated `MeshCodeError` is worth adding.
- Whether the plugin handler reuses `_write_features` as is or needs a small variant.
- Splitting into commits. Contract §3.3 (2026-11-28) prefers one coherent PR; both halves are
  needed for the figure, so the plan should aim for one PR.

## Calls Claude made (for North to check)

1. **CRS EPSG:6668** for the cells, the standard's datum, instead of EPSG:4326 to match the
   ward file. The difference is under 1 m at 500 m cells.
2. **Percent shares come from the CSV** (`sim_share_pct`), with ticks formatted `.2g`
   (0.01 · 0.1 · 1) and the bar labelled "share (%)". This avoids adding a percent formatter
   for log ticks.
3. **Strict code text**: `533946113.0` is refused, not repaired.
4. **Mixed levels are refused**, not split into two files.
5. **Under log, the cap percentile is taken on the positive values**, then logged. Blank
   cells are not counted as dropped values.
6. **Key field named like `mesh_field`**, so one name joins both sides.
7. **One PR, version 1.27.0.**
8. **`map_crs` defaults to None** (today's drawing), and `extent` / `panel_extents` stay in
   the zones' CRS, so no existing call changes meaning. EPSG:6677 is the figure's choice, not
   a tool default.

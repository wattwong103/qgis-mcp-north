# Changelog

All notable changes to qgis-mcp-workflows are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## v1.30.0 — 2026-12-18 — trajectory lines, length in zones, area

### Added

- `qgis_trajectory_lines`: one line per trip from a trajectory CSV. Column
  defaults match `qgis_render_trajectory` (`lon`, `lat`, `datetime`,
  `trip_id`, optional mode). Points stay in file order. The CSV is streamed
  and refused past 2,000,000 kept points. `sample_rate` below 1 is the only
  downsample. `qgis_render_trajectory` still draws the PNG.
- `qgis_length_in_zones`: metres of line inside each polygon, as one field
  on the polygons. A geographic line is measured in a projected CRS and the
  polygons are written in their own CRS. A line that crosses a boundary is
  split for the sum. `qgis_aggregate_to_zones` stays count, sum, or mean.
- `qgis_polygon_area`: square metres on each polygon, measured in a projected
  CRS and written on the source CRS. `$area` in `qgis_expression` stays
  layer units. The committed zone assets are not rewritten.

Full mode only. No Processing. The open project is unchanged. Calls that
omit arguments on tools that already existed dispatch the same body as before.

### Fixed

- A non-UTF-8 byte in a trajectory CSV body is an encoding error. An ASCII
  header no longer lets that failure ask for a different `sample_rate`.
- `qgis_clip` writes a polygon that only shares a boundary with the study
  area as that shared edge. `qgis_erase` still drops a line left over from
  a polygon difference.

## v1.29.0 — 2026-12-17 — field summary, key join, raster sample, nearest, erase

### Added

- `qgis_field_summary`: min, max, sum, mean, and population stdev of one field
  on a file, or distinct values when the field is text. The open project is
  unchanged. Upstream `get_field_statistics` needs a layer already in QGIS.
- `qgis_attribute_join`: copy a CSV or table onto points, lines, or polygons
  by a shared key and write GeoPackage or GeoJSON. `13101` matches `13101.0`.
  The first row for a key wins. Upstream `add_table_join` only joins inside
  the open project.
- `qgis_sample_raster`: write each point with the raster value under it.
  Sampling uses the raster CRS; the file stays in the point CRS.
- `qgis_nearest`: copy the nearest feature and the distance in metres.
  A geographic layer is measured in a projected CRS and written back in the
  source CRS. `qgis_spatial_join` still has no nearest predicate.
- `qgis_erase`: drop the part of each feature inside a polygon mask.
  `qgis_clip` still keeps the inside.

Full mode only. No Processing. Calls that omit arguments on tools that
already existed dispatch the same body as before.

### Fixed

- `qgis_attribute_join` keeps a leading zero in a key. `013101` does not
  match `13101`, and `011002` does not match `11002` or `11002.0`. A trailing
  `.0` still matches (`13101`, `13101.0`, `"13101.0"`).
- `qgis_field_summary` stops a text field at 200,000 values when the layer
  does not know its feature count, instead of loading the whole CSV.
- A blank cell in a text field counts as null, so a column of numbers with
  empty cells stays a numeric summary.
- A missing field name on `qgis_field_summary`, `qgis_attribute_join`, and
  `qgis_nearest` reports that field and the names that exist.
- A CSV path with a space or a `?` cannot change the delimited-text options,
  and type detection stays off so a leading zero in a key survives.
- `qgis_attribute_join` and `qgis_nearest` write the source CRS even when it
  has no EPSG code. A raster value past the raster edge stays null.
  `qgis_erase` writes nothing when the overlay cannot be transformed or
  unioned, and it does not keep a line left over from a polygon.

## v1.28.1 — 2026-12-17 — Mac and Windows launcher and install

### Fixed

- Headless on Windows chooses the highest QGIS version under `%ProgramFiles%`
  (`3.40.14` before `3.40.9`). Text sort had been keeping the older patch. The
  glob uses the `ProgramFiles` variable, so an install whose Program Files is
  not on `C:` is found. `M:\QGIS LTR` is still first when that file exists.
- Headless on macOS also looks in `~/Applications`. QGIS-LTR there is used
  before a current-release `QGIS.app` in `/Applications`. A newer bundle in
  either folder wins over an older one in the other (`4.10` before `4.2`).
  A QGIS 4 `QGIS-LTR.app` (`Contents/MacOS/python`) is still chosen before
  other QGIS 4 bundles. A date-only name such as `QGIS-nightly-20261217` is
  not a version and does not beat `QGIS-final-4_4_0`.
- `install.py` on Windows treats a directory junction as the plugin link. A
  second install no longer runs `rmtree` on it (that raises, or deletes the
  plugin tree). A junction target read back as `\\?\C:\...` or `\??\C:\...`
  still counts as this checkout, so the second run leaves the link in place.
  If a symlink is denied, the junction is created with the mount-point reparse
  API. `cmd /c mklink` is not used: a path containing `&` or `%` was a command
  line. A failed junction stops the installer instead of printing `Linked`.
  The QGIS profile argument has to be a single folder name.
- A desktop client's stored `uv` path is not taken from the current directory.
- MCP configs written for one machine store the absolute `uv` / `uvx`, so a
  desktop client can spawn the server when it does not inherit the shell PATH.
  Configs that sync with the repo still say `uv`. The Grok TOML fallback
  writes a Windows path so a backslash is not read as a TOML escape.

## v1.28.0 — 2026-12-07 — deadlines, scaled previews, open-project snapshot

From the Mapsuke 1.6.2 review (TASK-29, `docs/mapsuke-evaluation.md`).

### Added

- `qgis_project_inspect` (TASK-35): the project already open, in one
  read-only call. Layers in Layers-panel order with id, type, provider,
  redacted source, CRS, validity and visibility; vector geometry, feature and
  selection counts and fields; layouts with page counts and atlas state; map
  themes; the canvas view in plugin transport. Caps (`max_layers` 50,
  `max_fields` 30) are reported. Compound: `qgis_inspect(kind="open_project")`.
- Map renders end at the call's deadline (TASK-34). Both transports send
  `deadline_s`; the plugin cancels a render still drawing, saves nothing, and
  the server raises `RenderTimeoutError` while QGIS keeps its project.
  `batch_render` stops there and lists the values left. Layout exports cannot
  be cancelled and are not covered.
- A PNG over 1.5 MB gets a scaled preview (TASK-31): 1568 px on the long edge,
  PNG or JPEG under 1.5 MB, with a note giving both pixel sizes. Without
  Pillow (the `pptx` extra brings it) a note says why no image is attached.
- `qgis_eval`'s description lists crash traps reproduced on QGIS 3.34
  (TASK-32).
- `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT`: at least this many seconds per
  headless call; `0` or `off` for no deadline.

### Security

- A `config.toml` that exists but cannot be read, is not UTF-8, or does not
  parse no longer re-enables `qgis_eval`. It used to be dropped whole, so a
  Windows path in double quotes (`recipe_dir = "C:\Users\..."`, where `\U` is
  a TOML escape) silently lost `allow_python_eval = false`. Eval now fails
  closed unless `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1`. The same holds for
  a directory or a dangling link at the config path, a file over 1 MiB, and
  values `tomllib` cannot build (a 5000-digit integer, deep nesting). A
  non-boolean `allow_python_eval` (`"false"` in quotes) and the key written
  inside a `[table]` are refused too (TASK-27).
- `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL` set to anything but `1` or `0`
  (`false`, `off`, `yes`) now refuses `qgis_eval`. It used to be ignored, so
  `=false` with no key in the file left eval on.

### Fixed

- A headless call ignored its timeout and held the runner's lock, so one
  render that never ended blocked every later call (TASK-33). The runner's
  process tree is now stopped at the deadline, `HeadlessTimeoutError` says the
  loaded project is gone, and the next call starts a fresh runner.
- `qgis_eval` code calling `sys.exit()` or raising `KeyboardInterrupt` ended
  the headless runner and its project. It now returns `executed: false`
  (TASK-30).
- `qgis_render_from_duckdb` passed no timeout and got 30 s; it gets 120 s like
  the other renders.

- A UTF-16 `config.toml` no longer raises out of the config readers; a UTF-8
  byte-order mark is accepted. A `transport`, `host`, or `port` of the wrong
  type in the file (`port = 'abc'`, a deeply nested table) is ignored with a
  warning instead of stopping the server at startup.
- The eval refusal, the user-recipe refusal, and a new `qgis_diagnose`
  `config_file` check name the file, the TOML line and column, and the fix:
  single quotes or forward slashes for Windows paths.
- Tests pass on Windows: OS-neutral path assertions, and recipe tests write
  `recipe_dir` as a TOML literal string.
- The tracked `.mcp.json` no longer runs `uv run --isolated` (TASK-28). Each
  launch built a throwaway environment in uv's cache, and a client that kills
  the server never let uv delete it. On Windows the leaked environments pushed
  a cached file to NTFS's 1024-hard-link limit, and every launch then failed
  inside uv, shown only as "Connection closed". The server now runs with
  `uv run --frozen` and the pipeline extras on the machine's own `.venv`,
  which is Dropbox-ignored. Startup on win went from 18.9 s to 7.9 s.

## v1.27.0 — 2026-12-06 — JIS mesh cells, log-scale projected panels

### Added

- `qgis_mesh_cells` (TASK-26) writes one polygon per Japan Standard Mesh
  (JIS X 0410) code in a CSV column, as GeoPackage or GeoJSON.
  - Level 3 (1 km, 8 digits) or level 4 (500 m, 9 digits), one level per file.
  - Each cell is the exact rectangle of its code on JGD2011 (EPSG:6668). The
    key field holds the code text, so `qgis_compose_panels` joins the same CSV
    back.
  - Codes are text: `533946113.0`, padded codes and mixed levels are refused
    with samples. Blank cells and repeats are counted.
  - The twin decoder `jismesh.py` is pinned in tests to PFLOW `spatial_bin` and
    GUFM `mobility.vocab`.
- `qgis_compose_panels(scale="log")`: shared log colour scales with ticks on
  powers of ten.
  - Values of 0 or below are drawn as no value and counted per panel
    (`log_dropped`).
  - Refused: log with `difference_columns`, `vmin <= 0`, and a group whose
    values are all 0 or below.
- `qgis_compose_panels(boundary_paths=...)`: line or polygon files drawn as
  thin outlines over every panel (`boundary_width_mm`, `boundary_color`), such
  as the 23 wards, at most 8 files. They never change the frame.
- `qgis_compose_panels(map_crs=...)`: draw every panel in a chosen CRS. At
  Tokyo, degrees draw cells about 23% too wide. Under `EPSG:6677` a 500 m cell
  keeps its ground shape. `extent` and `panel_extents` stay in the zones' CRS.
  Only `EPSG:n` or `ESRI:n` (or a bare EPSG number) is accepted, so PROJ never
  reads a grid file or a URL named in the argument.
- An older plugin that would ignore `boundary_paths` or `map_crs` raises
  `PluginOutdatedError` instead of drawing the wrong map.

### Fixed

- `qgis_compose_panels(outline_color="transparent")` left white antialiasing
  seams between adjacent cells. Each cell now gets a stroke of at least 0.1 mm
  in its own colour.
- `uv.lock` named the package 1.25.0 while `pyproject.toml` said 1.26.0; both
  now say 1.27.0.

## v1.26.0 — 2026-11-18 — named recipes

### Added

- `qgis_recipe` writes a GeoPackage or GeoJSON from a named recipe:
  `reproject`, `centroids`, `explode`, `points_from_xy`, and `extent`.
  These are the PyQGIS operations `qgis_expression` and the geometry
  writers do not cover. The caller passes a name, not Python. Full mode only.
- A user recipe is `{recipe_dir}/{name}.json`. The directory stays off
  unless `recipe_dir` is set in `~/.config/qgis-mcp-workflows/config.toml`.
  `QGIS_MCP_WORKFLOWS_RECIPE_DIR` overrides the file. The JSON pins a
  built-in. A `code` key is refused. `qgis_export_session` leaves a user
  recipe out unless `trust_foreign=True`.
- `qgis_eval` stays available while `allow_python_eval` is true. Turning
  that flag off does not disable `qgis_recipe`. There is no Python sandbox.

## v1.25.0 — 2026-11-18 — fishnet polygons

### Added

- `qgis_make_grid` writes square polygons of `cell_m` metres over
  `[xmin, ymin, xmax, ymax]` in a projected CRS whose map units are metres.
  Cells align to the CRS origin, so the same `crs` and `cell_m` share
  `cell_id`. A partial edge cell is still a full square. More than 250,000
  cells is refused before a file is written. Output is GeoPackage or GeoJSON.
  Full mode only. No Processing.
- `assets/zones_mesh_l3.gpkg` is unchanged. JIS L3 stays
  `scripts/build_gufm_zones.py`. Passing that checkout path as `output_path`
  is refused. There is no `code="jis_l3"` mode.

## v1.24.0 — 2026-11-18 — layout type and panel frames

### Added

- `qgis_compose_layout` takes optional `width_mm` and `height_mm` (both, or
  neither; the page preset stays when both are omitted), `font_family`,
  `title_size_pt`, `legend_size_pt` and `legend_corner`
  (`top_left`, `top_right`, `bottom_left`, `bottom_right`). The font covers
  the title, the legend and the scale bar. A missing family is listed in
  `fonts_missing` and the default font draws. Omitted, the title stays 18 pt
  bold and the legend stays inset from the top-right. An older plugin that
  ignores the new keys raises `PluginOutdatedError`. Compound
  `qgis_export(kind="compose_layout")` forwards the same arguments.
- `qgis_compose_panels` takes `difference_columns` (`name = left - right`,
  quotes optional). The subtraction is joined into the CSV before the scale.
  A blank operand leaves that zone out. Other expressions stay on
  `qgis_expression`.
- `qgis_compose_panels` takes `panel_extents`, one `[xmin, ymin, xmax, ymax]`
  per panel. Omitted, every panel still shares one frame. Together with
  `extent` it is refused. An older plugin that draws one frame anyway raises
  `PluginOutdatedError`.

## v1.23.0 — 2026-11-18 — geometry writers

### Added

- `qgis_buffer` writes a polygon around every point, line, or polygon.
  `distance_m` is metres. A geographic layer is measured in a UTM zone
  (EPSG:3995 or EPSG:3031 near the poles) and the file is written back in
  the source CRS. `measure_crs` names the CRS the distance was applied in.
  A projected layer in feet or another linear unit is buffered in that CRS
  after converting metres. `BufferCrsError` names the layer CRS when no
  projected CRS can be chosen.
- `qgis_dissolve` writes one feature, or one feature per field value. The
  geometry may be multipart. Attributes come from the first feature in the
  group.
- `qgis_clip` cuts points, lines, or polygons to a polygon study area. The
  overlay is unioned into one mask and transformed into the input CRS.
  `ClipEmptyError` names both layers' CRS and geometry types.
- `qgis_voronoi` writes Voronoi polygons with `QgsGeometry.voronoiDiagram`,
  the same call `qgis_render_catchment` uses. The catchment tool stays a PNG.
  At least 3 points. Each cell keeps the attributes of the point that falls
  in it. Output is GeoPackage or GeoJSON. Full mode only. No Processing.

## v1.22.0 — 2026-11-18 — categorical zonal stats

### Added

- `qgis_zonal_stats` accepts `majority` and `histogram`. `majority` is the most
  frequent cell value (`prefix + "majority"`), from `QgsZonalStatistics`.
  `mean` stays the numeric mean of the cell values.
- `histogram` writes one integer column per class id that occurs inside the
  zones, named `prefix + class id` (`lulc_1`, `lulc_2`, …). A class that does
  not occur has no column. A zone that lacks a class which occurs elsewhere
  stores 0. Nodata is not a class. On the JAXA LULC raster, built-up is class
  2, so `prefix="lulc_"` writes numeric `lulc_2`. A non-integer band is refused;
  use `mean` for a continuous raster.

## v1.21.0 — 2026-11-18 — line and point figure controls

### Added

- `qgis_render_trajectory`, `qgis_render_od_flows`, `qgis_render_link_density`,
  `qgis_render_diagram_map`, `qgis_render_catchment` and `qgis_render_from_duckdb`
  take the choropleth stroke, opacity and label arguments: `outline_color`,
  `outline_width_mm` (0 to 5; 0 is a one-pixel hairline) and `fill_opacity`
  (0 to 1). On a line the outline is the line. On a point it is the marker
  outline and the fill stays. Omitted arguments are not sent.
- Trajectory lines coloured by `mode_col` refuse a stroke that would replace
  those colours. Heatmap refuses stroke and opacity. A new `label_field`
  labels `trip_id`, `mode`, `speed_kmh`, another CSV column, or a GPX field
  (9 pt when the label type is omitted).
- OD width, when set, replaces the flow-scaled width. Omitted, the arcs still
  scale. OD labels stay 8 pt and link-density labels stay 7 pt when the new
  label arguments are omitted. Link-density colour, when set, replaces the ramp.
- Diagram stroke also sets the chart pen. Catchment opacity replaces the cell
  alpha of 90/255. DuckDB paints the graduated renderer, or the unstyled
  `#1f78b4` line and point.
- Compound `qgis_render` forwards these controls for those modes. `breaks`
  stays choropleth-only. An older plugin raises `PluginOutdatedError`.

## v1.20.0 — 2026-11-18 — aggregate points and lines onto polygons

### Added

- `qgis_aggregate_to_zones` counts, sums, or averages every point or line that
  intersects a polygon and writes the polygon layer plus one field. `count`
  needs no value field. `sum` and `mean` require `value_field` on the join
  layer. The predicate is intersects. A line that crosses several polygons
  counts once in each. `qgis_spatial_join` still copies the first match.
  Zero intersecting join features raise `AggregateEmptyError` and the message
  names both layers' CRS and geometry types. Full mode only. The new field is
  a `value_field` for `qgis_render_choropleth`.

## v1.19.0 — 2026-11-18 — QGIS expressions, eval still on

### Added

- `qgis_expression` writes a GeoPackage or GeoJSON from a QGIS expression:
  a calculated column (`field_name`), a filter, or both. The filter runs
  first. The open project is unchanged. Full mode only. `env` and profile
  Python expression functions are refused; fields, geometry, and built-in
  functions are allowed.
- `allow_python_eval` in `~/.config/qgis-mcp-workflows/config.toml` defaults
  to true, so `qgis_eval` stays available. `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL`
  (`1` / `0`) overrides the file. When the flag is false, `qgis_eval` raises
  `PythonEvalDisabledError` and points at `qgis_expression`.

## v1.18.0 — 2026-11-18 — choropleth and style figure controls

### Added

- `qgis_render_choropleth`, `qgis_style_graduated` and `qgis_style_categorized`
  take optional `outline_color` (`#RGB` or `#RRGGBB`), `outline_width_mm`
  (0 to 5; 0 is a one-pixel hairline) and `fill_opacity` (0 to 1). On a line
  layer the outline arguments are the line. Omitted arguments are not sent,
  so a v1.17.0 call draws the same figure.
- `breaks` on the choropleth and on `qgis_style_graduated`: explicit class
  edges (first lower bound, then each upper bound, length 2 to 16). The
  response `mode` is `"explicit"`. Values outside the outer edges are not
  drawn (`n_outside_breaks`). A field whose numbers all fall outside is refused
  with the data min and max. `diverging=True` together with `breaks` is refused.
- `colors` on `qgis_style_categorized`: one hex colour per `classes` entry.
  The grey "all other values" class stays grey.
- Choropleth labels take `label_size_pt`, `label_font`, `label_color`,
  `label_halo_mm` and `label_halo_color`, and they require `label_field`.
  With `label_field` and these omitted, the halo stays 9 pt, 1 mm and white.
  A missing font is listed in `fonts_missing` and the default font draws.
- Compound `qgis_style` and `qgis_render(mode="choropleth")` forward the same
  arguments. `breaks` on a categorized style, `colors` on a graduated style,
  and these controls on any other render mode are refused.
- An older plugin that ignores the new keys raises `PluginOutdatedError`.
  Plugin transport: restart QGIS. Headless: restart the MCP server.

## v1.17.0 — 2026-11-18 — first click, transport, and a join that works

### Fixed

- The installer summary, README, `PluginUnavailableError`, and the in-plugin
  help name the real control: toolbar **Run MCP**, Plugins menu **QGIS MCP**,
  and **Auto-start on startup** on that button (off until ticked). The help
  dialog no longer describes this plugin as half of upstream `nkarasiak/qgis-mcp`.
- `transport=auto` does not draw in an empty headless project when QGIS Desktop
  is running and port 9877 is closed. The call raises `PluginNotStartedError`
  (`Run MCP was not started`). Headless is still the fallback when Desktop is
  not running. A headless session already started stops being used if Desktop
  opens later and Run MCP is still off.
- Every tool that draws a map reports `transport` (`plugin` or `headless`).
- Tool paths expand `~` before `abspath`. The README quickstart joins the
  committed `assets/zones_tokyo23.gpkg` and `assets/tokyo23_home_counts.csv`.
  `docs/gufm-usage.md` no longer shows bare `~/Dropbox` paths.
  `docs/pflow-usage.md` no longer says "QGIS MCP North" or "Start Server".
- `qgis_figures_to_pptx` raises a typed error ending in `Next: uv sync --extra pptx`
  when python-pptx is missing, instead of a bare `ImportError` that mcp ≥ 2.1
  replaces with "Error executing tool".
- `install.py` syncs the `pptx`, `network`, `duckdb`, `drm`, and `trajectory`
  extras. Its next steps include `qgis_diagnose`.
- `~/.config/qgis-mcp-workflows/config.toml` is read (`transport`, optional
  `host` and `port`). Precedence is `--transport`, then
  `QGIS_MCP_WORKFLOWS_TRANSPORT`, then the file, then `auto`. The choice is
  logged at startup. Zed's generated entry sets
  `QGIS_MCP_WORKFLOWS_TRANSPORT=auto`, passes `--directory`, and does not pass
  `--no-sync` or `QGIS_MCP_TRANSPORT=stdio`.
- `HeadlessUnavailableError`'s `Next:` tells you to fix the launcher and
  restart with `--transport=headless`.

## v1.16.2 — 2026-11-10 — panel scales ignore CSV keys the zones lack

### Fixed

- `qgis_compose_panels` (TASK-24): CSV rows whose key no zone carries (a total
  row, keys from another zone system) were never drawn but still set every
  scale's vmin, vmax, cap percentile and data max, so the colours were
  compressed and `data_max` could report a value no panel shows. The server now
  reads the layer's keys first and leaves those rows out of every scale. The
  result reports them in `n_csv_keys_unmatched` and `csv_keys_unmatched_sample`
  (up to 5). A CSV with no key on the layer is refused with `JOIN_NO_MATCH`
  before anything renders, and so is one whose keys on the layer carry no
  number in any panel column.
- `qgis_compose_panels` on QGIS 3: a zone whose join key is NULL now joins as
  `""`, as on QGIS 4, instead of as the text of a NULL QVariant.

### Added

- `PanelGroup.empty`: true when filtering leaves a scale group with no value
  for any zone (e.g. a row whose only numbers sat on a total row). The figure
  still renders; that group's panels draw no values, its colour bar is flat,
  and its vmin, vmax and data max are placeholders. A warning names the group.
- Plugin command `get_field_values(path, field)`: a layer's distinct join keys
  as text, from the helper `compose_panels` joins on. A NULL key reads as `""`
  on QGIS 3 (NULL QVariant) as on QGIS 4. A plugin older than 1.16.2 gets a
  restart-QGIS hint instead of an unknown-command error.

## v1.16.1 — 2026-11-10 — unit enums through compat

### Fixed

- The plugin no longer names the unscoped `QgsUnitTypes` aliases
  (`LayoutMillimeters`, `RenderMillimeters`), which QGIS 4 may drop (TASK-23).
  `compat.py` resolves `LAYOUT_MM`, `RENDER_MM` and `RENDER_PIXELS` from
  `Qgis.LayoutUnit` / `Qgis.RenderUnit` (QGIS 3.30+) and falls back to the
  aliases on 3.28. Affects `qgis_compose_layout`, `qgis_compose_panels` and the
  diagram size in `qgis_render_diagram_map`. QGIS 4 itself is not yet run.
- `qgis_render_trajectory(render_mode="heatmap")` on QGIS 3.28–3.29 set its
  15-unit radius in map units, not pixels: the hand-written fallback passed 1,
  which is `RenderMapUnits` (`RenderPixels` is 2). QGIS 3.30+ was unaffected.

## v1.16.0 — 2026-11-10 — panel grids with linked colour scales

### Added

- `qgis_compose_panels` (TASK-22): a rows × cols grid of map panels of one
  polygon layer, one panel per CSV column, for camera-ready comparison figures
  such as PFLOW's simulated-vs-observed `fig_spatial`. Panels in a
  `share_scale` group (`row`, `column` or `all`) share one continuous colour
  scale and one colour bar. A scale runs from `vmin` (default `min(0, data
  min)`) to the `cap_percentile` percentile of the group's values; values
  above it take the top colour, and the top tick reads `≥ x`. Ticks use a
  Python format spec (`.1%`). Column titles, rotated row labels (line breaks
  and `R²` work), font family and sizes, zone outline width and colour, and the
  page size in mm are arguments, so the figure needs no editing afterwards.
  PDF and SVG stay vector. The result reports every group's scale (vmin, vmax,
  data max, capped), fonts that were not found, join counts, and the panel and
  colour-bar boxes. Full mode only.
  The default extent is the zones drawn in any panel, so hidden zones do not
  shrink the map. Refused with a `Next:` hint: a CSV that is not UTF-8, a CSV
  that repeats a key, and a page too small for its panels (`PAGE_TOO_SMALL`).
- Headless QGIS now finds installed fonts. Qt's offscreen platform sees only
  its bundled font (no Japanese glyphs), so `qgis_compose_panels` registers the
  OS font folders once per headless process (0.13 s for 724 files on Windows).
  QGIS Desktop is left alone.

## v1.15.4 — 2026-10-22 — output folders are created

### Fixed

- The render tools (`qgis_render_map`, `qgis_render_choropleth`, trajectory,
  OD flows, link density, diagram, catchment, DuckDB) and `qgis_figures_to_pptx`
  create the folder they write into, as spatial join, zonal stats and the atlas
  and batch exports already did (TASK-21). Before, a new folder failed with
  "Failed to save render … Next: inspect inputs", which hid the cause; a save
  that still fails now says what to check.

## v1.15.3 — 2026-10-20 — unstyled layers draw in a fixed colour

### Fixed

- A layer loaded with `qgis_load_layer` and rendered without styling no longer
  takes QGIS's random default colour (TASK-20): the same GeoPackage loaded twice
  and rendered twice came out green, then purple, so no replay of such a figure
  matched. An unstyled file layer now draws in ColorBrewer Set2, picked by
  `crc32` of its file name (NFC-normalised, so a Japanese name keys the same on
  macOS and Windows; `|layername=` included, `|subset=` ignored): one file, one
  colour, in every session, on every machine and in every replay.
  `qgis_compose_layout`'s `layer_paths` had the same random fill and get the
  same rule. A layer with its own default style (a `.qml` beside it, a style
  stored in the GeoPackage) keeps it, and so does a project that turned QGIS's
  random colours off. Files that share a name in different folders share a
  colour.

## v1.15.2 — 2026-10-20 — replays survive a GeoPackage switched to WAL

### Fixed

- A replay no longer refuses a GeoPackage (or any SQLite input) whose bytes
  changed only in the file header (TASK-19). QGIS switches a GeoPackage to WAL
  journal mode when it opens it for update, rewriting the header's version
  bytes, change counter and library stamp while every table stays the same;
  the byte sha256 then differed and every figure that read the file exited 2.
  Fingerprints of SQLite files now carry `sqlite_sha256` (the header's volatile
  fields zeroed); the replay accepts a match and prints a note, and a real data
  change still stops it. A match is not enough when a `-wal` or `-journal`
  beside the file holds writes that were not recorded (an edit committed after
  the switch can sit there while the main file differs only in its header), or
  when the header's format bytes are not a known journal mode. Sidecars without
  the field compare bytes, as before.

### Added

- A non-empty `-wal` file beside an SQLite input is fingerprinted as an
  implicit input (`<argument>:wal`), with a note: writes pending there are part
  of the data, and a later checkpoint changes the main file. A recorded `-wal`
  that is gone at replay (QGIS deletes it on close) is a note, not a refusal:
  the database's own check covers its data.
- `is_sqlite` and every fingerprint stat first, so a FIFO, device or pipe named
  by a tool argument is never opened; a NUL in a path is treated as missing.

## v1.15.1 — 2026-10-20 — fixes from the live trial

### Fixed

- The first figure of an MCP session no longer hangs the server on Windows
  (TASK-18). Its sidecar ran `git` with the server's stdin inherited; mcp's
  stdio transport always has a read pending there, so git blocked at startup
  until the client next wrote (often only its 1800 s tool-timeout cancel), and
  every other call queued behind it. git now runs with stdin closed and a timeout
  that holds on Windows (no second, unbounded wait after the kill), and a test
  requires `stdin=subprocess.DEVNULL` or `PIPE` on every subprocess the server or
  plugin spawns.
- Qualitative ColorBrewer palettes work. QGIS's default style has none of
  Set1/2/3, Paired, Dark2, Pastel1/2, Accent, so `qgis_style_categorized`'s own
  default `"Set2"` was always drawn as Spectral, and trajectory modes took QGIS's
  random default colours (no two renders, and no replay, matched). They now
  resolve to their ColorBrewer colours in categorized styles, diagram maps and
  trajectory modes; trajectory renders are byte-identical across runs.
- A palette that cannot be honoured is refused with a `Next:` hint instead of
  replaced: an unknown name in any tool (names are case-sensitive, so `"set2"`,
  which used to become Spectral, is now refused with the list of names), and
  more categories or graduated classes than a named qualitative scheme has
  (Set2: 8). A plugin error that carries its own `Next:` hint no longer gets a
  second, generic one.
- `qgis_render_from_duckdb` sends DECIMAL columns (DuckDB's type for literals
  such as `139.70`) as numbers, dates and times as ISO text, LIST/STRUCT/MAP as
  JSON with their items converted, a BLOB as `<BLOB n bytes>`, and other values
  JSON cannot carry (UUID, INTERVAL, ...) as text, instead of failing the render.

### Changed

- `qgis_style_categorized` has no fixed default palette: with none given the
  plugin uses Set2 for up to 8 categories, else Spectral, so a bare call on the
  23 wards still works. Trajectory modes follow the same rule, coloured by
  their sorted order: deterministic for one input, but a mode's colour can
  differ between files with different sets of modes.

### Tests

- `FakeExecutor` now JSON-encodes every dispatch like both real transports, so
  a tool that sends an unencodable value fails its unit tests.

## v1.15.0 — 2026-10-20 — figure provenance and upstream review fixes

Figure provenance (sidecars, qgis_export_session replay, the session ledger and eval gate, project and shapefile datasources), the DuckDB lockdown, and the fixes from the 2026-10 review of upstream nkarasiak/qgis-mcp. Each section below was one task.

### Provenance: project and shapefile datasources

#### Added

- Sidecars fingerprint the files an input brings along (TASK-16): a `.shp`'s
  `.dbf .shx .prj .cpg` siblings, and the local datasources a `.qgz`/`.qgs`
  references (`|layername=`, delimited-text `file:///` URLs, `dbname='…'`,
  `./` and `../` relative paths), as `<argument>:datasource` implicit inputs, so
  a replay stops when a project's data changed. Databases and web services are
  recorded as `remote` with credentials, URL userinfo and query strings
  redacted (GDAL/OGR connection strings such as `PG:` included); out-of-root,
  missing, linked and unparsed sources are noted, and a malformed source never
  costs the call its sidecar. The project XML
  is read from the single `.qgs` member with a 64 MB cap enforced by reading;
  only QGIS's own fixed DOCTYPE is accepted, and UNC / `file://host/` paths are
  never opened.

### Provenance state ledger and eval replay

#### Added

- State-reading figures are replayable (TASK-15). `qgis_render_map` and exports of
  the loaded project record the loads, style calls (all of them, in order), project
  load and successful `qgis_eval` calls that built their state in `depends_on`.
  `qgis_export_session` replays each such figure as a block: a fresh QGIS, those
  calls (loaded layer ids rebound to the replayed load), then the figure. A script
  with evals prints each eval's sha256 and first lines and exits 3 unless run with
  `--allow-eval`; `include_evals=False` drops them, and evals from figures outside
  `DROPBOX_ROOT` need `trust_foreign=True`. The result reports `n_evals`. Any
  figure made after an eval, and state-reading figures recorded over the plugin
  transport, say so in `unrecorded_state`.
- Replay scripts print each eval's size and a "N more lines not shown" marker,
  `--show-evals` prints the full numbered code, and sidecar notes are printed only
  after that decision. A replayed eval that fails stops the run (exit 1).
  `trust_foreign` is decided from where a sidecar was found, not what it claims;
  sidecars in shared folders inside `DROPBOX_ROOT` still count as local.

#### Fixed

- On Windows, an export of the project that is already open now reuses it, with
  its session styles, as documented; the plugin compared QGIS's forward-slash
  `fileName()` with the server's backslash path and re-read the file every time.
- Replay export refuses every Windows network spelling (`\/host`, `/\host`,
  `\??\UNC\`, `\\?\UNC\`) and GDAL `/vsi…` paths, so neither the export nor
  the script contacts another host.

### DuckDB queries reach only the database

#### Security

- `qgis_render_from_duckdb` queries can no longer read or write other files
  through DuckDB, download extensions or reach the network (TASK-17). `read_only` protected only the database itself:
  `read_text`/`read_csv`/`ST_Read` read any file the user can, `COPY ... TO`
  wrote files (reachable by closing the LIMIT wrapper's parenthesis), and
  `INSTALL` downloaded extensions. The connection now loads the locally
  installed spatial extension (so `ST_AsText(geom)` keeps working), then sets
  `enable_external_access = false` and locks its configuration, with extension
  autoinstall/autoload off; the query must be exactly one `SELECT`. A query
  refused for reading outside the database says so, with a Next: step. Known
  gap: PROJ behind `ST_Transform` opens files itself (`+init=<file>:<key>`).

### Figure provenance (sidecar core)

#### Added

- Every file a tool writes through MCP gets `<file>.provenance.json`: the call
  with all arguments, inputs fingerprinted before the call (sha256 up to 256 MB),
  the file's own sha256 (a later overwrite shows as a stale sidecar; files above
  the hash cap carry size + mtime only), `made_by`
  links verified by fingerprint, a result summary and the environment (package,
  git commit, extras, QGIS/plugin version when the call used QGIS). Paths under
  `$DROPBOX_ROOT` are portable across machines. Disable with
  `QGIS_MCP_WORKFLOWS_PROVENANCE=0`.
- `qgis_export_session(output_py, figures=…|folder=…)` writes a standalone
  replay script from those sidecars (TASK-13). It follows `made_by` chains back
  to source data and runs one step per recorded call, producers first. The
  script is built as an AST from a fixed skeleton, so sidecar values only ever
  become literals. A sidecar is untrusted, so only tools that record sidecars
  are replayed (never `qgis_eval`; recorded DuckDB queries neither), and a
  call's path arguments must match its recorded inputs and outputs. An input
  counts as re-made by an earlier step only when the hashes match. Before
  running, the script checks every source input (sha256, else size) and exits 2
  on a mismatch unless `--force`. Outputs go under `replay_<date>/` beside the
  script (`--out-dir` to choose; `--in-place --yes` to overwrite, refused when
  an output is also an input, and limited to the declared outputs). Figures it
  cannot replay are listed with a fixed reason (`no sidecar`, `malformed
  sidecar`, `unknown tool`, `network path`, `runs a recorded query`, `arguments
  disagree with sidecar`, `unsafe file name`, `stale sidecar: figure changed`,
  `needs session state` for `qgis_render_map` until TASK-15).
- `install.py` writes `DROPBOX_ROOT` into GUI MCP client configs (never into the
  tracked `.mcp.json`).

### Batch render and project reads

#### Fixed

- `qgis_batch_render` filters the right layer: `layer=` (name or id), else the
  top-most visible vector layer in the template's layer tree, named in the new
  `target_layer` field. The old "saved active layer" step could never apply
  (QGIS does not save the active layer), so it fell back to registry order —
  layer ids sorted by name — and could filter a hidden or unrelated layer.
- Without a layout, `qgis_batch_render` draws the template's visible layers in
  layer-tree order; it used to draw every layer, hidden ones included.
- A filter the provider refuses is now an error for that value. The ignored
  `False` used to leave the layer unfiltered and save the whole map under the
  value's file name. The field is quoted with `QgsExpression.quotedColumnRef`,
  the value as an SQL literal (OGR subset strings are SQL).
- An unavailable top-most layer is no longer skipped in favour of the next one
  down: without `layer=`, `qgis_batch_render` stops with `LAYER_UNAVAILABLE`.
- Values name files inside `output_dir` only: path separators and characters
  Windows forbids become `_` in the file name (`ko	o` -> `ko_to.png`); a
  value such as `../x` used to write outside `output_dir`.
- The template's own filter on the filtered layer is restored after the batch;
  it used to be cleared for the rest of the session.
- Project reads (`qgis_project_load`, `qgis_export_layout`, `qgis_export_atlas`,
  `qgis_batch_render`) no longer block on QGIS Desktop's modal "Handle
  Unavailable Layers" dialog (upstream 44ae681); the missing layers are kept as
  unavailable and reported in a new `unavailable_layers` field. A failed read
  now carries QGIS's own error text.

### Tool errors on mcp 2.x

#### Fixed

- Tool errors keep their message and `Next:` hint on mcp >= 2.1, which shows
  clients only "Error executing tool <name>" for any exception that is not the
  SDK's `ToolError`. `QgisMcpWorkflowsError` now subclasses `ToolError` (import
  shim for 1.x/2.x), and the 25 bare `ValueError` argument checks in the
  compound tools, `qgis_render_link_density`, `qgis_figures_to_pptx` and the
  network router raise `InvalidArgumentError` (still a `ValueError`) with a
  `Next:` hint. Missing input files (CSV, figure, template, network) raise
  `InputFileNotFoundError` (still a `FileNotFoundError`) before anything opens
  them, and a plugin socket that drops mid-command raises
  `PluginUnavailableError` instead of a bare `ConnectionError`. Installs from
  `install.py --remote` resolve mcp 2.x; the locked 1.26 was unaffected.

#### Tests

- The suite passes on mcp 2.3 as well as the locked 1.26: result fields are
  read through `tests/mcp_compat.py` (2.x renamed `mimeType` / `structuredContent`
  / `isError` to snake_case).

### Upstream review fixes

#### Fixed

- `qgis_export_atlas` with `format="pdf"` no longer fails after writing the PDF.
  The static `QgsLayoutExporter.exportToPdf(atlas, ...)` returns `(result,
  error)`; the handler compared the tuple and then crashed formatting its own
  message. A PDF atlas now reports `n_pages` as its page count (was 1, the
  file count), and the instance-export fallback that could write a single
  non-atlas page is gone. PNG atlases are exported one page at a time (each
  page once, from `atlas.first()`) and the result lists exactly the files this
  run wrote; the old path exported every page twice and returned an extra one.
  Page names that differ only in case get a suffix instead of overwriting each
  other on NTFS / default APFS.
- `qgis_style_categorized(classes=[...])` now applies the subset: listed values
  in the given order, every other value and NULL in one grey "all other values"
  class. The plugin used to swallow `classes_subset` and render every value.
- `qgis_render_od_flows` no longer sends the unused `od_csv` to the plugin;
  `scripts/weekly_figures.py` demo mode sends `render_link_density` the
  aggregated `density` dict it takes instead of pre-v1.2 trajectory params.

#### Tests

- `FakeExecutor` checks every dispatch against `plugin.py`'s command table
  (read from the AST): unknown commands, missing required params, and keys a
  handler would swallow in `**kwargs` now fail the test. The violation is a
  `BaseException`, so a tool's `except Exception` cannot hide it. That check
  found the three dispatch bugs above.
- Live headless regression tests for the atlas and categorized-subset fixes
  (`tests/test_plugin_live_fixes.py`, skipped without a QGIS launcher). They
  read the colour each feature actually draws with from the renderer, and
  count the PDF's pages.

### macOS QGIS 4

#### Fixed

- Headless on macOS finds QGIS 4 bundles (`<QGIS*.app>/Contents/MacOS/python`,
  the wrapper that sets `PYTHONHOME`). QGIS 3 `bin/python3` stays preferred.
- `_bundle_env` handles the QGIS 4 layout: `PROJ_LIB`/`PROJ_DATA`/`GDAL_DATA`
  from `Resources/qgis/`, `QGIS_PREFIX_PATH` = the `.app` (the QGIS 3 value broke
  `pkgDataPath`). A user value in either PROJ variable now leaves both alone.
- The headless runner uses the `QGIS4` profile under QGIS 4.x (was always `QGIS3`).
- `install.py` also links the plugin into the QGIS4 profile when QGIS 4 is
  installed (its `QGIS/QGIS4` settings tree exists); uninstall removes both.
- Map furniture (scale bar, title, legend, north arrow) no longer fails under
  PyQt6: scoped enums and `horizontalAdvance()` in `_overlay_map_furniture`.
- Render tools no longer report a validation error after a successful render.
  The PNG preview wrapper returned a bare `[text, image]` list while the tool
  kept its model return type, so FastMCP rejected it (`validation error for
  ChoroplethResult`) whenever a real PNG under 1.5 MB existed. It now returns a
  `CallToolResult` with the image block and the structured result (wrapped as
  `{"result": ...}` for the compound tools, whose return type is a Union).

#### Changed

- Minimum `mcp` raised to 1.21.1 (was 1.20.0). The server does not import on
  1.20.0 or 1.21.0 (FastMCP `InvalidSignature` on the tools' `Annotated`
  forward references); 1.21.1 through 1.30.0 pass the suite. `uv.lock` also
  picks up the package's own version (1.14.0), which it had left at 1.13.0.
- `--transport=auto` with no plugin and no headless launcher starts degraded
  instead of exiting: tools raise `TransportUnavailableError` and re-probe the
  plugin port on each call. Explicit `--transport=headless` still exits.

## v1.14.0 — 2026-09-13 — GUFM DRM routing

GUFM already routed in matplotlib (`scripts/figures/routing.py`). This fork only
drew those CSVs. v1.14 is the MCP workflow.

### Added

- `qgis_route_on_network` — snap consecutive stops onto a line network
  (GUFM `drm_inner_tokyo.tsv` / `rail_inner_tokyo.tsv`, or GeoJSON/GPKG).
  Writes `trip_id,seq,lon,lat,mode,datetime,link_id` for
  `qgis_render_trajectory`. Straight-line fallback when snap > 3 km or the
  graph is disconnected. `[network]` extra. Prompt `prompt_gufm_route`.

## v1.13.1 — 2026-09-12 — GUFM live-test fixes

Live 23-ward choropleth and routed-trajectory renders showed three gaps.

### Fixed

- `qgis_render_choropleth` now actually paints `title` and `legend` on the PNG
  (the MCP args existed but were never sent to the plugin).
- Vector `basemap_paths` no longer use QGIS default opaque brown fill — polygons
  get a light GUFM underlay, lines a pale rail grey.
- Trajectory polylines split on jumps > ~8 km so unrouted teleport legs stop
  blowing the map extent.
- `tokyo23_home_counts.csv` is filtered to the 23 special wards (13101–13123).
- Plugin module has `from __future__ import annotations` so 3.9-LTR can load
  the PEP 585 annotations already in the class body.

## v1.13.0 — 2026-09-12 — GUFM leftovers

Closes DESIGN.md §8 items 3, 5, 6, 9, 13 using GUFM as the primary figure
pipeline (not PFLOW MFS).

### Added

- `assets/zones_tokyo23.gpkg` / `assets/zones_mesh_l3.gpkg` / `tokyo23_home_counts.csv`
  from GUFM UKG shapefiles (`scripts/build_gufm_zones.py`). Ward `zone_id` is
  KSJ `N03_007` (same as GUFM `home_zone`).
- `assets/sekilab_blank.pptx` — default `qgis_figures_to_pptx` template
  (Sekimoto-lab widescreen, empty). `scripts/make_sekilab_blank.py`.
- JAXA HRLULC 15-class palette (`colormaps.JAXA_LULC_CLASSES`). `basemap_paths`
  now loads rasters; `*lulc*` / `*jaxa*` / `*2024jpn*` get that palette.
- Graduated/categorized palette `gufm` (Theory Companion colours).
- `docs/gufm-usage.md`. Prompt `prompt_gufm_wards`.

### Changed

- Weekly-figure defaults and DESIGN §10 inventory are GUFM-first.
- PPTX layout indices fall back when a template has fewer than 7 layouts.

## v1.12.0 — 2026-09-12 — spatial join + zonal stats

Next GitHub-shaped slice: nkarasiak's analysis tools (`spatial_join`,
`zonal_statistics`, `get_unique_values`) as atomic workflows, not a
Processing dump.

### Added

- `qgis_spatial_join` — join attributes by location (`QgsSpatialIndex` +
  geometry predicates; no Processing). Writes GeoPackage / GeoJSON / shapefile.
  `SpatialJoinEmptyError` when nothing overlaps.
- `qgis_zonal_stats` — raster statistics per polygon via `QgsZonalStatistics`
  (qgis.analysis). GeoPackage or CSV. The path for JAXA LULC (or any raster)
  onto zone polygons before a choropleth.
- Prompts `prompt_spatial_join` / `prompt_zonal_stats`.

### Changed

- `qgis_layer_inspect` fills `n_unique` per field when the layer has ≤ 10 000
  features (the unique-value counts DESIGN already documented). Larger layers
  stay `n_unique=None` so trajectory CSVs stay cheap.

## v1.11.0 — 2026-09-12 — resources, atlas, remaining furniture

Next GitHub-shaped slice: upstream's resource URIs (slimmed), atlas export as one
workflow, and scale-bar overlay on the remaining renderers.

### Added

- MCP resources `qgis://status`, `qgis://project`, `qgis://basemaps` (read-only
  context packs, same idea as nkarasiak's 8 URIs / Aaa2122 `qgis_context`).
- `qgis_export_atlas` — every atlas page from a pre-authored .qgz layout
  (PNG per feature or one multi-page PDF). `AtlasDisabledError` when the layout
  has no coverage layer. Compound: `qgis_export(kind="atlas")`.
- Prompt `prompt_atlas`.
- Scale bar / north arrow overlay on DuckDB/WKT, diagram-map, and catchment renders.

### Fixed

- `get_project_info` no longer crashes on layers that have no layer-tree node
  (attribute-only tables) — same class of bug as upstream v0.9.2.

## v1.10.0 — 2026-09-12 — map furniture + agent prompts

What GitHub QGIS MCP servers and the QGIS print-layout docs both do that this
fork's fast PNG path did not: scale bar, north arrow, and recipe prompts.

### Added

- `scale_bar` / `north_arrow` on `qgis_render_map`, `qgis_render_choropleth`,
  `qgis_render_trajectory`, `qgis_render_od_flows`, `qgis_render_link_density`.
  Painted onto the PNG with `QgsDistanceArea` (true ground length). Off by
  default so existing figures stay byte-identical. Basemap attribution is drawn
  when a tile layer is present.
- MCP prompts: `prompt_choropleth`, `prompt_w17`, `prompt_section_load`.
- Server instructions now start with ping/diagnose and name the publication flags.

## v1.9.0 — 2026-09-12 — section load + OD/link labels

Closes the last two v1.4 cartography leftovers.

### Added

- `qgis_assign_section_load` — all-or-nothing assignment of an OD CSV onto a line network (GeoJSON or GeoPackage). Snaps zone centroids to nearest nodes, writes `link_id,volume`. New `[network]` extra (`networkx`, `scipy`). Chain: `qgis_render_link_density(load_csv=...)`.
- `qgis_render_link_density(..., load_csv=)` accepts that volume CSV instead of trajectory files.
- Haloed `label_field` on OD arcs (`origin` / `destination` / `trip_count`) and link-density lines.

## v1.8.0 — 2026-09-12 — figure pipeline fidelity

Closes two DESIGN.md leftovers that made weekly-deck figures worse than they needed to be.

### Added

- `qgis_render_trajectory` tile `basemap=` / `basemap_opacity` (same presets + `qms:<id>` as choropleth/OD). Plugin reprojects to EPSG:3857 when a tile layer is present so XYZ tiles stay aligned.
- `qgis_figures_to_pptx` layouts that used to alias `title_only`:
  - `two_column` — pairs consecutive figures on one slide, caption under each.
  - `title_image_caption` — title on top; a newline in `captions[i]` becomes body text under the figure.

## v1.7.0 — 2026-09-12 — agent reliability

Make the MCP actually usable from Claude Desktop, Claude Code, Codex, and Grok.

### Fixed

- Hollow Dropbox `.venv` (missing pydantic sources) killed the stdio process on import, so clients reported a handshake failure even when QGIS was listening on :9877. Recreate with `uv sync`. The server now prints that hint to stderr if the MCP SDK fails to import.
- `install.py` only printed a Claude Code command, and the printed local command still used `src/qgis_mcp_workflows/server.py` (`ModuleNotFoundError: mcp`). Uninstall named the server `qgis` while add named it `qgis-workflows`.

### Added

- `qgis_ping` / `qgis_diagnose` (plugin handlers were already there; they are now MCP tools, both tool modes).
- `install.py` actually runs `claude mcp add -s user`, `codex mcp add`, and `grok mcp add` for `qgis-workflows`. Grok falls back to `~/.grok/config.toml` if the CLI is missing. Launch command is always `uv run --directory <repo> qgis-mcp-workflows-server`.
- Compound mode dispatches post-v1.0 tools (`link_density`, `diagram_map`, `catchment`, `duckdb`, `compose_layout`, `list_basemaps`) and v1.4 params (`diverging`, `basemap`, `arc_style`, `label_field`).
- PNG render/export tools attach MCP `ImageContent` when the written file exists and is under 1.5 MB. `output_path` stays canonical.
- `mcp[cli]>=1.20.0,<3` plus a FastMCP / MCPServer import fallback.

## v1.6.0 — 2026-08-31 — v0.3 roadmap salvage

Closes the two items the v0.3 roadmap flagged and v1.x never shipped. With these
done the roadmap doc holds nothing DESIGN.md doesn't already carry.

### Fixed: the plugin was broken on Python 3.9 (i.e. on macOS)

`_convert_to_python_type` and `_convert_attribute` used
`isinstance(value, int | float | str | bool | type(None))`. Runtime type unions
are 3.10+, so under the Python 3.9 QGIS-LTR bundles on macOS this raised
`TypeError: unsupported operand type(s) for |` on *every* call that converted an
attribute — `get_layer_features` was simply unusable there. Pre-existing on main
and found while testing the WKT work.

Neither `compileall` nor ruff catches this: it is valid syntax that fails only
when executed. `tests/test_macos_support.py` now walks the plugin's AST for
runtime unions in `isinstance`/`issubclass`; mutation-verified.

### Added: real WKT geometry

`get_layer_features(geometry_format="wkt")` returns actual geometry for polygons
and lines, not just the `wkt_summary` point count. `geometry_precision` and
`simplify_tolerance` control size — measured on a 400-vertex ring: 401 vertices /
8.7 KB at tolerance 0, 26 vertices at 0.001, 5 at 0.01. The default stays
`"summary"`, so existing callers are unaffected.

### Added: qgis_render_from_duckdb (19 tools total)

Queries a DuckDB file and renders the result with no CSV intermediate. Geometry
via `geometry_column` (WKT text) or `lon_column`/`lat_column`.

The connection is opened **read-only** and the query is wrapped in a LIMIT, so a
mistaken `SELECT *` against a multi-GB database can neither mutate it nor pull it
into memory; `row_limit_hit` reports truncation rather than hiding it. New
plugin primitive `render_wkt_features` does the rendering and is
transport-agnostic — anything holding WKT can use it.

New optional extra: `duckdb`.

**Verified against real PFLOW data** (corrected — the v1.6.0 PR claimed this
was not possible on macOS; it was, the files were simply under a different
path). `~/Dropbox/PFLOW/output/viz/kichijoji.duckdb` (1.1 GB) renders:
`density_hourly` at hour 8 → 5,981 points, quantile-graduated by `weight` over a
QuickMapServices basemap, showing Tokyo's rail corridors; and `waypoints`
(9,975,290 rows) correctly capped at `max_features` with `row_limit_hit=True`,
in ~1s — the LIMIT wrapper doing exactly its job on a table far too large to
materialise.

One path remains synthetic-only: **no PFLOW table carries a WKT geometry
column** — every one is lon/lat pairs — so `geometry_column` is exercised only by
`tests/test_render_from_duckdb.py`. That is a property of the data, not a gap in
the testing, and it will stay that way until a table with WKT exists.

231 passed, 2 skipped.

## v1.5.0 — 2026-08-31 — QuickMapServices basemaps + preset repair

### Fixed: three basemap presets silently rendered watermarked tiles

`positron`, `dark_matter` and `voyager` pointed at `basemaps.cartocdn.com`, which
CARTO has since put behind an API key. Nothing detected it — the CDN answers HTTP
200 with a well-formed PNG reading "API KEY REQUIRED" in every tile, so
`isValid()` passes and the response reports a live basemap. Figures looked
plausible and encoded a watermark.

Presets are now named for **role** rather than vendor — `light`, `dark`,
`streets`, `imagery` — because the vendor changing under us is exactly the
failure mode. Old names remain accepted as aliases, and the response reports the
canonical name so it says what was actually drawn.

- `light` → Esri World_Light_Gray_Base, `dark` → Esri World_Dark_Gray_Base
- `streets` → OpenStreetMap (where `voyager` and `osm` now resolve)
- `imagery` → Esri World_Imagery

`voyager` had no keyless like-for-like replacement, so it resolves to the nearest
honest equivalent rather than an Esri service pretending to be it. Attribution
strings are copied verbatim from each provider's own metadata (the ArcGIS REST
`copyrightText` field), which also corrects the imagery credit — it named Maxar
after Esri had switched the source to Vantor.

### Added: QuickMapServices as a basemap source

`basemap="qms:<id>"` draws any usable source from the QuickMapServices catalog
installed in the QGIS profile — 55 of ~100 on a stock install, against the 4
built-in presets. QMS need not be loaded or even enabled; only present on disk,
so it works in headless mode.

- `qgis_mcp_workflows_plugin/quickmapservices.py` — the single implementation.
  Nothing else parses QMS INIs.
- `qgis_list_basemaps` (new tool, 18 total) — presets plus the catalog, filterable
  by `group` and `keyless_only`, with `qms_rejected` explaining every exclusion.

Resolution happens **plugin-side**, not in the MCP server: the catalog lives in
the QGIS user profile, which exists wherever QGIS runs and not necessarily on the
machine running the server — under `--transport=plugin` against another host,
MCP-side resolution would read the wrong profile or none.

Sources are filtered to what a bare `type=xyz` provider URI can honestly draw,
and each rejection is reported with a reason rather than silently omitted:
non-EPSG:3857 sources (they would draw misregistered — plausible and wrong),
MVT/WMS entries that need a different provider, and providers whose terms
restrict tile access to their own apps. Resolution mirrors QMS's own loader:
zoom defaults, the `{y}`→`{-y}` rewrite for bottom-origin schemes, and the
`=`/`&` percent-escaping without which any URL carrying a query string is
corrupted.

Unknown ids suggest near matches. `BasemapNotFoundError` is new.

### On detecting a dead basemap at runtime: not possible

Documented at `_load_basemap_layer` rather than left to be re-derived. A
key-walled tile is a valid 200 PNG; no status code or QGIS call separates it from
a real one. Only the pixels do. `tests/test_basemap_liveness.py` (`pytest -m
network`, deselected by default) fetches a real tile per preset and asserts
colour complexity — 21-24 distinct colours for the watermarked CARTO tile against
179-724 for working services. Mutation-verified. Sample dense urban tiles only: a
uniform tile reads as broken on every provider, working or not.

Also clears the two long-standing RUF001 lint errors, so `ruff check src/ tests/`
is clean.

202 passed, 3 skipped; 8 network tests pass live.

## v1.4.1 — 2026-08-31 — macOS support

The server and both transports now run on macOS. Previously the headless
transport resolved its launcher to `sys.executable` (the uv venv's Python 3.12,
which has no PyQGIS), so headless mode could not start at all on a Mac.

Added:
- macOS launcher auto-detection in `HeadlessExecutor`: `/Applications/QGIS-LTR.app`,
  then `QGIS.app`, then any `/Applications/QGIS*.app`, resolving to
  `Contents/MacOS/bin/python3`. Homebrew's `python3` is deliberately skipped — no PyQGIS.
- `HeadlessExecutor._bundle_env()` — derives `PROJ_LIB`, `GDAL_DATA` and
  `QGIS_PREFIX_PATH` from the launcher's `.app` bundle and injects them into the
  subprocess. Values already set in the environment are left alone.
- `tests/test_macos_support.py` (10 tests) — launcher precedence, env derivation,
  user-override precedence, non-bundle launchers, and a guard against Python
  3.11+ constructs in the plugin package.

Fixed:
- **Graduated renders silently produced one flat colour for every class.** QGIS
  derives the user profile from Qt's organization/application name; unset, it
  resolved to `~/Library/Application Support/profiles/default` instead of
  `.../QGIS/QGIS3/profiles/default`, so `QgsStyle.defaultStyle()` loaded zero
  color ramps and the palette lookup fell through. `headless_runner.py` now sets
  the same org/app names QGIS Desktop uses, before constructing `QgsApplication`.
- **Every CRS came back invalid under headless on macOS.** Without `PROJ_LIB`,
  PROJ cannot open `proj.db` — `QgsCoordinateReferenceSystem("EPSG:4326").isValid()`
  returned `False`, so renders reprojected wrong rather than failing loudly.
- `qgis_mcp_workflows_plugin/plugin.py` used `datetime.UTC` (Python 3.11+), which
  raised `ImportError` under the Python 3.9 that QGIS-LTR bundles on macOS. Now
  `timezone.utc`. The plugin package runs in QGIS's interpreter, so it is pinned
  to the oldest Python any supported QGIS ships.
- `.mcp.json` invoked `uv run --no-sync src/qgis_mcp_workflows/server.py` — a bare
  venv plus `--no-sync` plus a script path meant `ModuleNotFoundError: No module
  named 'mcp'` and the client saw the connection close. Now uses the
  `qgis-mcp-workflows-server` console entrypoint and syncs.
- Server startup banner logged a hardcoded `v1.3.0` while `pyproject.toml` said
  `1.4.0`. Now read from installed package metadata.
- `.gitattributes` added (`* text=auto eol=lf`) so a Windows checkout cannot flip
  the repo to CRLF. `main` is clean, but the unmerged
  `feat/choropleth-diverging-colormaps` branch shows the failure mode: 72 tracked
  files rewritten, a small feature commit turned into a 20k-line diff, and
  `.python-version` — which uv reads to pick an interpreter — among the casualties.

Verified on QGIS-LTR 3.40.5 (Apple Silicon): headless choropleth render with a
correct YlOrRd graduated ramp, `EPSG:4326` and `EPSG:6677` both resolving.

## v1.3.0 — 2026-05-22 — Vault integration (v0.6 milestone)

Closes the v0.6 milestone from DESIGN.md §7. This codebase now feeds the obsidian-vault knowledge system end-to-end.

Added:
- `scripts/weekly_figures.py` — renders the weekly figure set (`choropleth`, `trajectory`, optional `link_density`) into `H:/Dropbox/obsidian-vault/wiki/qgis/figures/weekly/<date>/` + writes a `manifest.json`.
- `docs/vault-integration.md` — terse README pointing at the `/kb-*` workflow.
- `tests/test_weekly_figures.py` (3 tests).

Vault-side changes (separate commits in `obsidian-vault`):
- `wiki/qgis/index.md` updated for the rename, refreshed concept-page links.
- `wiki/qgis/{tool-surface,transports,big-data-discipline,error-taxonomy,zone-id-systems,compound-mode,drm-network}.md` produced by `/kb-compile qgis` from `raw/qgis/dev/`.
- `wiki/qgis/src-{overview,architecture,recent-changes}.md` source summaries.
- `wiki/pflow/applications-qgis.md`, `wiki/gufm/applications-qgis.md` — Tobler-bridge cross-links.
- First `reports/qgis/v1.3-ship-readout.md` produced.

Vault skill registry updated: `kb-ingest`, `kb-compile`, and `kb-report` now accept `qgis` as a valid project slug (previously rejected — the vault was pre-seeded for `qgis` but the skills hadn't been opened up to it yet).

Scheduling: weekly run at `0 9 * * 1` (Monday 09:00 local) — configurable via `/schedule`. Documented in `docs/vault-integration.md`; first scheduled run is manual until the user opts in.

Unchanged: tool surface (14 tools), response shapes, error taxonomy. No runtime dependency changes; the weekly script uses only the existing MCP tools.

## v1.2.0 — 2026-05-22 — qgis_render_link_density

New tool for DRM-link traffic-density choropleths from PFLOW trajectories.

Added:
- `qgis_render_link_density(trajectory_csvs, drm_network_path, output_png, ...)` — streams trajectory CSVs row-by-row, aggregates per-link counts/sums, renders graduated line layer. Big-data ready (works on multi-GB inputs without loading them fully).
- `scripts/build_drm_network.py` — one-time prep script. Reads `drm_*.tsv` (47 prefecture shards), writes `assets/drm_network.gpkg` indexed by `link_id`. Requires `[drm]` extra (`pyogrio` + `geopandas`).
- `LinkDensityResult` pydantic model. `DRMNetworkNotFoundError` exception.
- `[drm]` optional extra (`pyogrio>=0.7`, `geopandas>=0.14`) — used only by the prep script; tool runtime has no new deps.
- Plugin handler `render_link_density` (graduated line symbology over the DRM GeoPackage). Uses existing `QgsGraduatedSymbolRenderer(field)` + `_CLASSIFICATION_METHODS` pattern for consistency with `render_choropleth`.
- W17 demo `--with-link-density` flag (`scripts/demo_w17.py`).
- Unit tests: `tests/test_render_link_density.py` (7), `tests/test_link_density_aggregate.py` (6), `tests/test_build_drm_network.py` (5), `tests/test_errors_drm.py` (1). Slow integration: `tests/test_build_drm_network_gpkg.py` (2).
- `pythonpath = ["."]` added to `[tool.pytest.ini_options]` so `from scripts.build_drm_network import ...` works in test discovery.

Unchanged:
- Existing 13 tools, response shapes, error taxonomy, transports.
- No new runtime deps for `qgis-mcp-workflows` itself — pyogrio + geopandas are only the prep-script's deps.

Resolves DESIGN.md §8 open question #8.

## v1.1.0 — 2026-05-22 — Rename to qgis-mcp-workflows

Pure rename release. The package, plugin, console script, env vars, and MCP-client config key all change to make the fork's positioning ("workflow tools, not 51 PyQGIS primitives") the literal name. No behavior changes; 99-test suite green before and after.

Renames:
- Package: `qgis-mcp-north` → `qgis-mcp-workflows`
- Plugin folder: `qgis_mcp_north_plugin/` → `qgis_mcp_workflows_plugin/`
- Console script: `qgis-mcp-north-server` → `qgis-mcp-workflows-server`
- Python package: `qgis_mcp_north` → `qgis_mcp_workflows`
- Env vars: `QGIS_MCP_NORTH_*` → `QGIS_MCP_WORKFLOWS_*` (HOST, PORT, TRANSPORT, TOOL_MODE, QGIS_LAUNCHER, REPO_ROOT, LOG_FILE, LOG_LEVEL)
- MCP-client config key in installer: `qgis-north` → `qgis-workflows`
- Error base class: `QgisMcpNorthError` → `QgisMcpWorkflowsError`
- Logger: `QgisMcpNorthServer` → `QgisMcpWorkflowsServer`
- Plugin LOG_TAG: `MCP-NORTH` → `MCP-WORKFLOWS`

Unchanged:
- Socket port `9877` (still distinct from upstream's 9876)
- Co-existence guarantee with upstream `nkarasiak/qgis-mcp`
- Plugin class name `QgisMCPServer` (internal; inherited from upstream)
- Tool names (`qgis_layer_inspect`, `qgis_render_choropleth`, etc.)
- Tool response shapes, error message format, escape-hatch behavior
- Historical completion-report docs (`docs/v0.3-*`, `docs/v0.4-*`, `docs/v0.5-*`, `docs/v1.0-*`) — frozen snapshots

Migration: see [README §v1.1.0 rename migration](README.md#v110-rename-migration).

Latent-bug fix folded in: `src/qgis_mcp_workflows/helpers.py:38`'s `importlib.metadata.version("qgis-mcp")` (looked up upstream's package name) is now `version("qgis-mcp-workflows")` — pre-existing diagnose mismatch.

## [1.0.0] — 2026-05-14

### Added
- **Tool surface complete.** Final 3 stubs shipped:
  - `qgis_style_categorized` — categorical (one color per unique value) symbology with per-class feature counts.
  - `qgis_style_graduated` — graduated (value-binned) symbology with `mode ∈ {quantile, equal_interval, natural_breaks, pretty}` and explicit breaks array.
  - `qgis_eval` — arbitrary PyQGIS escape hatch with `return_vars` capture (unbound names omitted; complex types repr-ified via `_json_safe`).
- **Compound mode.** `QGIS_MCP_NORTH_TOOL_MODE=compound` env var collapses 13 standalone tools to 5 grouped tools (`qgis_inspect`, `qgis_style`, `qgis_render`, `qgis_export`, `qgis_eval`) for token-constrained LLMs.
- **Benchmarks scaffolding.** `tests/benchmarks/` with cold-start, trajectory-scaling (1k/10k/100k/500k), choropleth, and transport-parity benchmarks. Opt-in via `pytest -m bench`. `[bench]` extra adds `pytest-benchmark>=4.0`.
- **End-to-end W17 demo.** `scripts/demo_w17.py` runnable standalone, plus `tests/integration/test_w17_demo.py` with fake / plugin / headless modes.
- **Installer tests.** 13 tests covering `qgis_plugins_dir`, `install_plugin`, `uninstall_plugin`, `configure_client`, and CLI arg parsing.
- **Docs.** `README.md` full rewrite (no longer describes upstream's 51-tool surface). New: `docs/v0.5-completion-report.md`, `docs/v1.0-completion-report.md`, `docs/pflow-usage.md`, `docs/benchmarks-v0.5.md`, `CHANGELOG.md`. `CLAUDE.md` updated to reflect 13/13 tools + compound mode.
- **134-zone synthetic fixture** at `tests/benchmarks/fixtures/scaled_zones_134.geojson` (built by `scripts/build_scaled_zones.py`).
- **`assets/screenshots/w17_demo.png`** — produced by the W17 demo; embedded in README.

### Changed
- `qgis_mcp_north_plugin/plugin.py`:
  - `set_layer_style` now returns rich response (`n_classes`, `classes:[{value, color, n_features}]`, plus `breaks` + `mode` for graduated). Honors `mode` arg via existing `_CLASSIFICATION_METHODS` dict.
  - `execute_code` accepts `return_vars` + uses new `_json_safe()` helper.
  - Both handlers gracefully degrade when running in headless transport (no `iface.layerTreeView()` call).
- `install.py` — added missing `main()` invocation under `if __name__ == "__main__":` (caught by the new test suite).

### Tested
- 99 unit tests pass + 3 skips (movingpandas, plugin E2E, headless E2E — gated on tooling availability) + 11 deselected (benchmarks).
- Ruff clean across `src/`, `tests/`, `scripts/`, `install.py`.

### Support claim
- **Windows-only for v1.0.** Linux/macOS may work via PyQGIS-on-PATH but is unverified. Refinement deferred until a non-Windows user reports.

### Out of scope (deferred to v2+)
- DuckDB integration (`qgis_render_from_duckdb`).
- DRM-link aggregation (`qgis_render_link_density`).
- WMS/WFS map servers.
- deck.gl JSON-spec output.

## [0.5.0] — 2026-05-14

### Added
- 5 of 8 stubbed v0.5 tools shipped:
  - `qgis_render_trajectory` — lines/points/heatmap from PFLOW CSV (or GPX). Stride sampling + `max_points` ceiling. Optional `movingpandas` speed-binned line rendering via `[trajectory]` extra.
  - `qgis_render_od_flows` — centroid arcs over a zones layer with data-defined stroke width. Unmatched origin/destination counts surface in response.
  - `qgis_project_load` — loads `.qgz`/`.qgs`, returns layers + layouts; stateful for downstream tools.
  - `qgis_export_layout` — PNG/PDF/SVG via `QgsLayoutExporter`. Loads `qgz_path` internally if not already loaded.
  - `qgis_batch_render` — fan-out per attribute value. Active-layer convention (saved-active → first vector fallback). Manifest + per-value errors. `subset_string` reset in `finally`.
- New typed errors: `EmptyAfterFilterError`, `ProjectLoadError`, `LayoutNotFoundError` — each ending in "Next: …" recovery hints.
- 37 new unit tests (66 total).
- Synthetic test fixtures: `tests/fixtures/tiny_trajectory.csv` (30 rows × 3 trips), `tiny_od.csv` (6 OD pairs), `tiny_zones.geojson` (4 polygons).

### Changed
- All 5 new plugin handlers ship with both plugin AND headless transports for free, per v0.4's stub-iface architecture.

## [0.4.0] — 2026-05-01

### Added
- Headless transport. PyQGIS subprocess executor (`src/qgis_mcp_north/executors/headless.py`) re-uses the plugin's `QgisMCPServer.execute_command` via a stub `iface`.
- `--transport={plugin,headless,auto}` CLI flag with auto-probe of port 9877.
- `qgis_load_layer(crs=...)` wired through plugin's `set_layer_crs` with rollback on failure.
- New errors: `HeadlessUnavailableError`, `CrsMismatchError`.
- 4 new integration tests for headless executor.

## [0.3.0] — 2026-04-30

### Added
- v0.3 MVP — 5 of 13 MCP tools implemented end-to-end against the plugin transport:
  - `qgis_layer_inspect`, `qgis_load_layer`, `qgis_render_map`, `qgis_render_choropleth`, `qgis_figures_to_pptx`.
- Plugin: `render_layers_to_path` and `render_choropleth` (atomic load+style+render+cleanup).
- Executor abstraction at `src/qgis_mcp_north/executors/plugin.py`.
- Typed errors module with 5 initial classes.
- 25 unit tests.

## [0.1.0] — 2026-04-30

### Added
- Initial fork from `nkarasiak/qgis-mcp` v0.2.1.
- Cut to 12 workflow tools + 1 escape hatch (`qgis_eval`) — see `docs/DESIGN.md`.
- Renamed: package `qgis_mcp_north`, plugin folder `qgis_mcp_north_plugin`, default port 9877 (vs upstream 9876).
- 13 tool stubs registered with FastMCP.

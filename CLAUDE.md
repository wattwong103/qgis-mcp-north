# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`qgis-mcp-workflows` (v1.30.0) is a focused fork of `nkarasiak/qgis-mcp` for transportation-research figure pipelines (PFLOW, GUFM). Renamed from `qgis-mcp-north` in v1.1.0 to put the fork's positioning (workflow tools, not 51 PyQGIS primitives) in the name. It exposes QGIS to Claude over MCP via **two transports**: a TCP-socket plugin running in QGIS Desktop, and a long-lived PyQGIS subprocess (headless mode) for cron / CI / unattended renders. The fork rationale, full tool surface, response shapes, error model, and roadmap live in [`docs/DESIGN.md`](docs/DESIGN.md) — that document is the spec; if code disagrees with it, update the doc first.

Key differences from upstream:
- 45 workflow tools + 1 escape hatch (`qgis_eval`), not 51 PyQGIS-mirroring tools.
- Two transports: `plugin` (TCP socket → running QGIS) and `headless` (PyQGIS subprocess), selected via `--transport=auto|plugin|headless`.
- Plugin folder: `qgis_mcp_workflows_plugin/`. Python package: `qgis-mcp-workflows` (importable as `qgis_mcp_workflows`). Default socket port: **9877** (vs upstream 9876). Both servers can run side-by-side.

## Architecture

```
┌───────────────────────────────────────┐
│        MCP Server (FastMCP)           │
│   src/qgis_mcp_workflows/server.py        │
└───────────────┬───────────────────────┘
                │
   transport=plugin           transport=headless
                │                   │
                ▼                   ▼
   PluginExecutor          HeadlessExecutor
   (TCP socket :9877)      (subprocess Popen)
                │                   │
                ▼                   ▼
   QGIS Desktop plugin       headless_runner.py
   (QTimer poll loop,        (stdin/stdout JSON,
   QgisMCPServer class)      same QgisMCPServer class)
                │                   │
                └────────┬──────────┘
                         ▼
                    PyQGIS API
```

Both transports execute the **same** `QgisMCPServer.execute_command` from `qgis_mcp_workflows_plugin/plugin.py`. The headless runner instantiates the class with a stub `iface` (`_StubIface`) that no-ops UI calls and raises loudly for genuine Desktop-only operations. This keeps plugin and headless on one codebase — every command handler that doesn't touch `self.iface` works in both transports for free.

**Tools never speak transport directly.** They call `executors.get_executor().dispatch(command, params)`. The `Executor` Protocol is in `src/qgis_mcp_workflows/executors/__init__.py`; concrete implementations are `executors/plugin.py` and `executors/headless.py`. Tests inject a `FakeExecutor` via `executors.set_executor()`.

**Wire protocol.** Length-prefixed JSON. 4-byte big-endian uint32 length header + JSON payload. Both TCP (plugin) and stdin/stdout (headless) use the same framing — `qgis_mcp_workflows.helpers.HEADER_STRUCT`.

## Commands

```bash
# Run the MCP server with auto-detected transport (probes :9877, falls back to headless)
uv run --no-sync qgis-mcp-workflows-server

# Force a specific transport
uv run --no-sync qgis-mcp-workflows-server --transport=plugin
uv run --no-sync qgis-mcp-workflows-server --transport=headless

# Or via env (CLI takes precedence)
QGIS_MCP_WORKFLOWS_TRANSPORT=headless uv run --no-sync qgis-mcp-workflows-server

# Override the QGIS Python launcher (default: auto-detect from common Windows / OSGeo4W locations)
QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER='M:\QGIS LTR\bin\python-qgis-ltr.bat' uv run --no-sync qgis-mcp-workflows-server --transport=headless

# Run the multi-client installer (plugin symlink + MCP client config)
python install.py

# Unit tests (no QGIS needed — mocked executor)
uv run --no-sync pytest tests/ -v

# Lint
uv tool run ruff check src/ tests/
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `QGIS_MCP_WORKFLOWS_HOST` | `localhost` | Plugin transport: host of the QGIS plugin socket |
| `QGIS_MCP_WORKFLOWS_PORT` | `9877` | Plugin transport: port of the QGIS plugin socket |
| `QGIS_MCP_WORKFLOWS_TRANSPORT` | `auto` | `auto` / `plugin` / `headless`. CLI `--transport` overrides |
| `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER` | (auto-detected) | Headless transport: full path to `python-qgis(-ltr).bat` (Windows), `<QGIS.app>/Contents/MacOS/bin/python3` (macOS QGIS 3) or `<QGIS.app>/Contents/MacOS/python` (macOS QGIS 4), auto-detected from `/Applications` and `~/Applications`, or PyQGIS Python (Linux). Windows Program Files comes from `%ProgramFiles%`. Several installs: the highest version number, not text order. |
| `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT` | (per tool) | Headless transport: raises every call's deadline to at least this many seconds. `0` or `off`: no deadline. Anything else is refused. Read per call (TASK-33) |
| `QGIS_MCP_WORKFLOWS_REPO_ROOT` | (auto-derived) | Headless transport: repo root the runner adds to `sys.path` so it can import `qgis_mcp_workflows_plugin` |
| `QGIS_MCP_WORKFLOWS_LOG_FILE` | `~/.local/share/qgis-mcp-workflows/server.log` | Rotating log file (5MB × 3) — empty disables file logging |
| `QGIS_MCP_WORKFLOWS_LOG_LEVEL` | `INFO` | File log level. Console (stderr) is always WARNING+ |
| `QGIS_MCP_WORKFLOWS_PROVENANCE` | `1` | `0` disables `<file>.provenance.json` sidecars (read per call) |
| `QGIS_MCP_WORKFLOWS_PROVENANCE_HASH_MAX_MB` | `256` | Inputs above this get size + mtime instead of sha256 |
| `DROPBOX_ROOT` | (per machine) | Provenance stores paths under it as `${DROPBOX_ROOT}/…`; `install.py` passes it into GUI client configs |
| `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL` | (unset) | `1` enables `qgis_eval`; `0` or any other non-blank value refuses it. Overrides `allow_python_eval` in `config.toml` (default true). A `config.toml` that cannot be used, a non-boolean key, or the key inside a `[table]` refuses eval unless this is `1`. No CLI flag. Does not disable `qgis_recipe` |
| `QGIS_MCP_WORKFLOWS_RECIPE_DIR` | (off) | User recipe JSON directory. Overrides `recipe_dir` in `config.toml`. Empty, `0`, `off`, or `false` leaves user recipes off |

## MCP Tools (46 total as of v1.30; 5 grouped tools in compound mode. See `docs/DESIGN.md` §4 for full signatures.)

| Tool | Status | Notes |
|---|---|---|
| `qgis_ping` | ✅ v1.7 | Liveness: `{pong, transport}` against plugin or headless |
| `qgis_diagnose` | ✅ v1.7 | Stack health + plugin/server version match + `config_file` check (TASK-27) |
| `qgis_layer_inspect` | ✅ v0.3 | Read-only metadata; loads + removes transiently |
| `qgis_field_summary` | ✅ v1.29 | Min/max/mean/stdev or distinct values of one field on a file. Full mode only. |
| `qgis_load_layer` | ✅ v0.3 / v0.4 | `crs=` override (v0.4) wired through `set_layer_crs` with rollback |
| `qgis_project_load` | ✅ v0.5 | Loads .qgz; returns layers + layouts; stateful (subsequent `export_layout`/`batch_render` reuse the loaded project) |
| `qgis_project_inspect` | ✅ v1.28 | Read-only snapshot of the project already open (TASK-35): layers in Layers-panel order with id, type, provider, redacted source, CRS, validity, visibility; vector geometry, feature/selection counts and fields; layouts with page counts and atlas state; map themes; the canvas view in plugin transport only. `max_layers` (50) and `max_fields` (30) caps are reported. Plugin handler `project_snapshot`. Compound: `qgis_inspect(kind="open_project")`. |
| `qgis_style_categorized` | ✅ v1.0 | Categorical symbology via plugin's `set_layer_style(style_type="categorized")`; returns per-class feature counts + colors. |
| `qgis_style_graduated` | ✅ v1.0 | Graduated symbology with `mode ∈ {quantile, equal_interval, natural_breaks, pretty}`; returns explicit `breaks` array. v1.4: `diverging`+`center` (symmetric breaks for signed data) and scientific colormaps via `colormaps.py` (shared `_build_graduated_renderer`). |
| `qgis_render_map` | ✅ v0.3 | Plugin handler: `render_layers_to_path` |
| `qgis_render_choropleth` | ✅ v0.3 | Plugin handler: `render_choropleth` (atomic load+style+render+cleanup). v0.6: tile `basemap=`. v1.4: `diverging`+`center`, scientific colormaps, `label_field` (haloed labels). |
| `qgis_render_trajectory` | ✅ v0.5 / v1.8 | Lines/points/heatmap from PFLOW CSV or GPX; stride sampling + `max_points` ceiling; tile `basemap=`; optional `movingpandas` speed-binned line rendering when `[trajectory]` extra installed |
| `qgis_render_od_flows` | ✅ v0.5 | Centroid arcs over a zones layer; data-defined stroke width; unmatched origin/destination counts surface in response. v1.4: `arc_style ∈ {line,arrow,curved}` (QgsArrowSymbolLayer), tile `basemap=`. |
| `qgis_render_link_density` | ✅ v1.2 | DRM-link traffic density from PFLOW trajectories. Streaming MCP-side aggregation + plugin-side graduated line render. Requires one-time `scripts/build_drm_network.py` to produce `assets/drm_network.gpkg`. v1.4: tile `basemap=`, scientific colormaps. |
| `qgis_render_diagram_map` | ✅ v1.4 | Chart-in-map: pie/bar `QgsDiagramRenderer` glyphs per feature, one slice/bar per `value_field`; optional tile basemap. |
| `qgis_render_catchment` | ✅ v1.4 | Voronoi (Thiessen) service-area catchments around point features via `QgsGeometry.voronoiDiagram` (no Processing dep). |
| `qgis_export_layout` | ✅ v0.5 | PNG/PDF/SVG via `QgsLayoutExporter`; loads `qgz_path` internally if not already loaded; `LayoutNotFoundError` when layout missing |
| `qgis_compose_layout` | ✅ v1.4 / v1.24 | Programmatic `QgsPrintLayout`: titled map panel + linked legend / scale bar / north arrow, export PNG/PDF/SVG. v1.24: optional page millimetres, font, title size, legend size and legend corner. Omitted, the preset and the 18 pt title stay. |
| `qgis_compose_panels` | ✅ v1.16 / v1.24 | Rows × cols grid of one polygon layer, a panel per CSV column, on linked colour scales (`share_scale` row/column/all, `cap_percentile` with a `≥` top tick) with one colour bar per group. Fonts, sizes, outline weight and page mm are arguments; PDF/SVG stay vector. Scales computed server-side (`panels.py`); plugin handler `compose_panels`. v1.16.2: the layer's keys come first (`get_field_values`), so CSV keys no zone carries stay out of every scale and are reported (`n_csv_keys_unmatched`). v1.24: `difference_columns` (`name = left - right`) and `panel_extents` (one box per panel). v1.27: `scale="log"` (decade ticks; values <= 0 drawn as no value, counted in `log_dropped`), `boundary_paths` (outline layers over every panel), `map_crs` (e.g. EPSG:6677, true ground shape); old plugins raise `PluginOutdatedError`. Full mode only. |
| `qgis_batch_render` | ✅ v0.5 | Fan-out per attribute value; filters `layer=` or the top-most visible vector layer (named in `target_layer`); draws only visible layers; refused filters reported per value; template filter restored in `finally` |
| `qgis_figures_to_pptx` | ✅ v0.3 / v1.8 | Pure python-pptx. `two_column` pairs figures; `title_image_caption` splits a newline in the caption into title vs body. |
| `qgis_export_session` | ✅ v1.15 | Replay script from provenance sidecars (AST-built; input check; `--out-dir`/`--in-place`); follows `made_by` chains; state-reading figures replay their recorded loads/styles/evals (`--allow-eval` for evals); full mode only |
| `qgis_list_basemaps` | ✅ v1.5 | Discovery for `basemap=`: built-in presets + every usable QuickMapServices source in the QGIS profile, plus `qms_rejected` explaining what was filtered (non-3857 CRS, licence-restricted providers) and why. |
| `qgis_render_from_duckdb` | ✅ v1.6 | Query a DuckDB file and render the result — no CSV intermediate. Geometry via `geometry_column` (WKT text) or `lon_column`/`lat_column`. Connection is READ-ONLY and the query is LIMIT-wrapped, so a mistaken `SELECT *` against a multi-GB store (e.g. `output/viz/kichijoji.duckdb`, ~10M waypoints) can neither mutate nor OOM. v1.15: one SELECT over stored tables; DuckDB file readers, COPY, ATTACH, extension downloads and network are off and locked (local spatial preloaded); PROJ `+init=` file probing is a known gap. Plugin handler: `render_wkt_features`. |
| `qgis_export_atlas` | ✅ v1.11 | Export every page of a print-layout atlas (PNG per feature or one PDF). |
| `qgis_spatial_join` | ✅ v1.12 | Join attributes by location (`QgsSpatialIndex`); writes GeoPackage/GeoJSON. Copies the first match. |
| `qgis_aggregate_to_zones` | ✅ v1.20 | Count, sum, or mean points or lines onto polygons (`QgsSpatialIndex`). One new field for `qgis_render_choropleth`. Full mode only. |
| `qgis_buffer` | ✅ v1.23 | Buffer in metres. A geographic layer is measured in a projected CRS and written back in the source CRS. Full mode only. |
| `qgis_dissolve` | ✅ v1.23 | One feature, or one feature per field value. Full mode only. |
| `qgis_clip` | ✅ v1.23 | Cut points, lines, or polygons to a polygon study area. Full mode only. |
| `qgis_voronoi` | ✅ v1.23 | Voronoi polygons via `QgsGeometry.voronoiDiagram`, the same call as the catchment PNG. The PNG tool stays. Full mode only. |
| `qgis_attribute_join` | ✅ v1.29 | Join a CSV or table onto a layer by key and write GeoPackage/GeoJSON. Full mode only. |
| `qgis_sample_raster` | ✅ v1.29 | Raster value at each point, written back in the point CRS. Full mode only. |
| `qgis_nearest` | ✅ v1.29 | Nearest feature plus distance in metres. Full mode only. |
| `qgis_erase` | ✅ v1.29 | Cut out the part of each feature inside a polygon mask. Full mode only. |
| `qgis_trajectory_lines` | ✅ v1.30 | One line per trip from a trajectory CSV (same column defaults as `qgis_render_trajectory`). Full mode only. |
| `qgis_length_in_zones` | ✅ v1.30 | Metres of line inside each polygon. A crossing line is split. Full mode only. |
| `qgis_polygon_area` | ✅ v1.30 | Polygon area in square metres, measured in a projected CRS and written on the source CRS. Full mode only. |
| `qgis_make_grid` | ✅ v1.25 | Metre fishnet of square polygons over an extent. Cells align to the CRS origin; `cell_id` is the join field. Does not replace `assets/zones_mesh_l3.gpkg`. Full mode only. |
| `qgis_mesh_cells` | ✅ v1.27 | One polygon per JIS X 0410 code in a CSV column (8 digits = 1 km, 9 = 500 m; one level per file), exact rectangles on EPSG:6668. Key field = the code text, so `qgis_compose_panels(join_field=mesh_field)` joins the same CSV. Codes are text: `533946113.0` refused. Twin decoder `jismesh.py` pinned to PFLOW `spatial_bin` and GUFM `mobility.vocab`. Full mode only. |
| `qgis_expression` | ✅ v1.19 | Calculated column and/or filter from a QGIS expression; writes GeoPackage/GeoJSON. Built-ins only (`env` refused). Full mode only. |
| `qgis_recipe` | ✅ v1.26 | Named recipes: reproject, centroids, explode, points from lon/lat, extent polygon. User JSON recipes stay off unless `recipe_dir` is set, and those calls need `trust_foreign` to replay. Not a Python sandbox. Full mode only. |
| `qgis_zonal_stats` | ✅ v1.12 | Raster stats per polygon (`QgsZonalStatistics`); JAXA LULC onto zones. v1.22: `majority`, and a histogram column per class id that occurs (`lulc_2` is built-up). `mean` stays numeric. |
| `qgis_assign_section_load` | ✅ v1.9 | All-or-nothing OD assignment onto a line network (networkx). Writes `link_id,volume` for `qgis_render_link_density(load_csv=...)`. `[network]` extra. |
| `qgis_route_on_network` | ✅ v1.14 | Snap consecutive stops onto GUFM DRM/rail TSV (or a line GeoJSON/GPKG). Writes routed `trip_id,seq,lon,lat,mode,datetime,link_id` for `qgis_render_trajectory`. `[network]` extra. |
| `qgis_eval` | ✅ v1.0 | Arbitrary PyQGIS escape hatch with `return_vars` capture. Plugin's `execute_code` augmented with `_json_safe()` fallback (non-serializable values → `repr()`). v1.19: try `qgis_expression` first; `allow_python_eval` (default true) can refuse it. v1.26: try `qgis_recipe` for a reproject, centroids, explode, points, or an extent. |

## Key Details

- **Python**: 3.12. Package manager: `uv` (pyproject.toml). `.venv` is Dropbox-ignored (`com.dropbox.ignored` flag, set on win 2026-12-06), so each machine builds its own. On a machine without one, build it in a terminal before opening a session, since a cold build can outlast the client's 30 s connect window: `uv sync --frozen --all-extras` (add `--offline` only when uv's cache already holds the wheels; plain `uv sync` removes every extra and pytest). The tracked `.mcp.json` launches `uv run --frozen` plus the `install.py` pipeline extras on that `.venv`; `uv run` adds what is missing and removes nothing. On Windows a running server locks its files in `.venv`, so after a version bump or a `uv.lock` change, close the other sessions in this folder before starting one, or its sync can fail as "Connection closed". Never `--isolated` (TASK-28): each launch builds a throwaway env in uv's cache, a killed server never deletes it, and 862 leaked envs (494 of them this server's, from this repo and gufm) pushed a cached file to NTFS's 1024-hard-link limit, so every launch died in uv as "Connection closed".
- **Main deps**: `mcp[cli]>=1.21.1,<3` (1.20.0 and 1.21.0 cannot import the server: FastMCP `InvalidSignature` on the `Annotated` forward refs; `tests/test_dependency_floor.py`), `pydantic>=2.7`. Optional: `python-pptx` (`pptx` extra), `movingpandas` (`trajectory` extra), `networkx` (`network` extra).
- **Tools are sync `def`** (not async — the v0.4 dispatch path is synchronous; FastMCP supports both).
- **All response paths return `output_path` (absolute)**. PNG renders also attach MCP image content when the file exists: as it is up to 1.5 MB, a scaled copy above that (1568 px long edge, PNG or JPEG under 1.5 MB, with a note giving the original size; TASK-31). Scaling needs Pillow (the `pptx` extra); without it, or when scaling fails, a note says why there is no image. The file is never changed. No tool returns relative paths.
- **Errors must be actionable.** Every typed exception in `src/qgis_mcp_workflows/errors.py` ends with `Next: <suggested tool call>`. Add new error classes when a recovery hint changes.
- **Headless caveats**: handlers that genuinely need `iface` (canvas extent/refresh, layer-tree-view manipulation, message bar) raise loudly from the stub; switch to plugin transport for those. The v0.3 + v0.5 workflow tools shouldn't hit any of them.
- **macOS**: `HeadlessExecutor` auto-detects `QGIS-LTR.app` (then `QGIS.app`, then any `QGIS*.app`) under `/Applications` and `~/Applications` together, so the higher version wins in either folder (QGIS 4 bundles last, via their `Contents/MacOS/python` wrapper, never the raw `python3.12`; a QGIS 4 `QGIS-LTR.app` is still before other QGIS 4 names) and injects `PROJ_LIB`/`PROJ_DATA`, `GDAL_DATA`, `QGIS_PREFIX_PATH` from the bundle via `_bundle_env()` (QGIS 4 data lives under `Resources/qgis/` and its prefix is the `.app` itself). The runner picks the `QGIS3` or `QGIS4` profile by `Qgis.versionInt()`. The plugin must also run under QGIS 4's PyQt6: scoped enums only (`QPainter.RenderHint.X`, `Qt.AlignmentFlag.X`), and QGIS enums that moved into `Qgis` come from `compat.py` (`LAYOUT_MM`, `RENDER_PIXELS`, `GEOM_POLYGON`, …). The tripwire in `tests/test_macos_support.py` enforces this for unit enums only (`QgsUnitTypes.X`, `Qgis.LayoutUnit`, `Qgis.RenderUnit`). Two silent-corruption traps this avoids: without PROJ/GDAL paths every CRS is invalid; without Qt's org/app name set (`headless_runner.py`) the profile resolves wrong, `QgsStyle.defaultStyle()` has zero color ramps, and graduated renders collapse to one flat colour. **`qgis_mcp_workflows_plugin/` must stay Python 3.9-compatible** — QGIS-LTR on macOS bundles 3.9, while the MCP server runs 3.12.
- **`auto`** (`AutoExecutor` in `server.py`) uses the plugin when port 9877 is open. If QGIS Desktop is running and Run MCP was not clicked, tools raise `PluginNotStartedError` and do not draw in headless. If Desktop is not running, auto uses headless; if that launcher is missing too, tools raise `TransportUnavailableError` and each call re-probes the port. Explicit `--transport=headless` still exits at startup. Precedence: `--transport`, then `QGIS_MCP_WORKFLOWS_TRANSPORT`, then `~/.config/qgis-mcp-workflows/config.toml`. Drawn results include `transport`.
- **`config.toml` is TOML, so quote Windows paths with single quotes** (`recipe_dir = 'C:\Users\me\recipes'`) or use forward slashes (`"C:/Users/me/recipes"`). In double quotes `\U` starts a unicode escape and the file does not parse. Top-level keys go before the first `[table]` header. Only nothing at the path is "no file"; anything else unusable (directory, dangling link, unreadable, over 1 MiB, not UTF-8, parse error incl. `ValueError`/`RecursionError` from `tomllib`) falls back to defaults for transport, host, port, and `recipe_dir`, but **fails closed for `allow_python_eval`**: `qgis_eval` is refused unless `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1`, and so is a non-boolean `allow_python_eval`, the key inside a `[table]`, or an env value other than `1`/`0`. The refusals and `qgis_diagnose` (`config_file` check) name the file, the TOML line and column, and this hint. Readers: `_read_user_config` (three outcomes: missing, parsed, problem), `load_user_config` (defaults only), `python_eval_refusal` (the gate). Tests in `tests/test_user_config.py` write backslashes with `chr(92)`; a test that writes a path into TOML uses a literal string (TASK-27).
- **Subprocess lifecycle**: `HeadlessExecutor` lazy-spawns on first dispatch, holds the process open across the MCP session, sends `{"type": "shutdown"}` on `__del__`. `initQgis` costs ~1-2s per spawn — never restart it per call. Each call ends at its tool's `timeout` (TASK-33): a watchdog kills the runner's process tree, `HeadlessTimeoutError` says the loaded project is gone, and the next call spawns a fresh runner. Spawning has its own 120 s deadline. Tests: `tests/test_headless_deadline.py` (a fake stdlib runner, no QGIS). Map renders end sooner (TASK-34): both executors send `deadline_s` (the call less 15 %, 2 to 10 s), the plugin's `_wait_for_render` cancels the job, and `RenderTimeoutError` keeps QGIS and its project. Layout exports cannot be cancelled.

## Version Management

Two version files must stay in sync:
- `pyproject.toml` → `version = "X.Y.Z"` (MCP server / package)
- `qgis_mcp_workflows_plugin/metadata.txt` → `version=X.Y.Z` (QGIS plugin repository)

The QGIS plugin repository rejects re-uploads at the same version, so always bump both together.

## Plugin Installation

`python install.py` symlinks `qgis_mcp_workflows_plugin/` into the QGIS3 profile, plus the QGIS4 profile when `QGIS/QGIS4` exists (QGIS 4 Desktop has run once), and configures MCP clients. After QGIS restart, enable via the Plugins menu.

## Co-existence with upstream `nkarasiak/qgis-mcp`

Both can run side-by-side: different plugin folders, different ports (9877 vs 9876), different package names. Claude Desktop sees two MCP servers; the LLM picks per request based on tool descriptions. Use upstream when you need the long tail of PyQGIS primitives (feature editing, processing algorithms, layer-tree groups). Use this fork for the workflow tools above.

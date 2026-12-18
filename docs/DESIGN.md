# qgis-mcp-workflows — Design Doc

Status: **v1.30.0**, 2026-12-18
Owner: North
Upstream: forked from `nkarasiak/qgis-mcp` @ v0.2.1

This document is the spec. Implementation follows. If a tool's signature, response, or behavior diverges from this doc, the doc wins until updated. The doc is short on purpose — anything not stated is upstream behavior.

---

## 1. Why this fork exists

Three problems with upstream that the fork solves:

**Surface bloat.** Upstream ships 51 tools that mirror the PyQGIS API one-to-one. That's the wrong abstraction layer for an LLM. We cut to **45 workflow tools + 1 escape hatch (`qgis_eval`)**. Every remaining tool encapsulates an end-to-end action a user actually takes (render a choropleth, drop figures into a deck), not a single API call.

**No headless mode.** Upstream requires QGIS Desktop running with the plugin enabled. That's incompatible with scheduled overnight runs, CI, or any automation. We add a **PyQGIS-subprocess transport** alongside the existing plugin transport. Same tools, two backends, selected by config or CLI flag.

**No transportation primitives.** PFLOW choropleths, GUFM trajectories, and OD flow maps are the visualizations that actually appear in our weekly decks. Upstream gives you `set_layer_style` + `render_map` and tells you to compose. We add **`qgis_render_choropleth`**, **`qgis_render_trajectory`**, **`qgis_render_od_flows`**, **`qgis_batch_render`**, and **`qgis_figures_to_pptx`** as opinionated workflow tools.

Out of scope: replacing upstream as a general-purpose QGIS MCP. We intentionally do less. Both servers are installable side-by-side; reach for upstream when you need the long tail of primitives, reach for ours for the workflows we cover.

---

## 2. Architecture

```
                    ┌───────────────────────────────────────┐
                    │          MCP Server (FastMCP)         │
                    │   src/qgis_mcp_workflows/server.py    │
                    └───────────────┬───────────────────────┘
                                    │
                       ┌────────────┴────────────┐
                       │                         │
                   transport=plugin        transport=headless
                       │                         │
                       ▼                         ▼
        ┌───────────────────────┐   ┌──────────────────────────────┐
        │ TCP socket → port 9877│   │ subprocess → qgis_process or │
        │ → QGIS plugin (event  │   │   PyQGIS in standalone Python│
        │   loop, QTimer poller)│   │   with QGIS app initialized  │
        │   port-9877!          │   │   in offscreen render mode   │
        └───────────────────────┘   └──────────────────────────────┘
                       │                         │
                       ▼                         ▼
                  PyQGIS API                PyQGIS API (same)
```

**Two transports, one tool surface.** The MCP server exposes the same tools regardless of transport. A thin executor abstraction (`src/qgis_mcp_workflows/executors/{plugin,headless}.py`) hides the difference. Tools are written against the executor interface; they never directly speak socket or PyQGIS.

**Transport selection.** CLI flag `--transport={plugin,headless,auto}`, then `QGIS_MCP_WORKFLOWS_TRANSPORT`, then `~/.config/qgis-mcp-workflows/config.toml` (`transport`, and optionally `host` / `port`), then `auto`. The server logs the chosen value and where it came from at startup, before any tool call. `auto` uses the plugin when port 9877 accepts a connection. If the port is closed and a QGIS Desktop process is running, `auto` does **not** fall through to headless: the call raises `PluginNotStartedError` telling the user that Run MCP was not started (toolbar button; Plugins menu **QGIS MCP**; the button's menu has Auto-start on startup, off until ticked). That is the open project the caller meant. If Desktop is not running, `auto` uses headless. If headless is unavailable too, `auto` still starts: every tool call re-probes the plugin port, switches to the plugin once Run MCP is listening, and otherwise raises `TransportUnavailableError` naming both reasons. Exiting at startup instead would close the MCP connection before the client could show any error. An explicit `--transport=headless` still fails at startup with `HeadlessUnavailableError`, and that error's `Next:` stays on headless (fix `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER`, restart with `--transport=headless`).

**Writing `config.toml`.** It is TOML, read as UTF-8 (a leading byte-order mark is accepted). In a double-quoted TOML string a backslash starts an escape (`\U` begins a unicode escape), so `recipe_dir = "C:\Users\me\recipes"` does not parse. Write a Windows path in single quotes, which TOML keeps literal (`recipe_dir = 'C:\Users\me\recipes'`), or with forward slashes (`recipe_dir = "C:/Users/me/recipes"`). Top-level keys go before the first `[table]` header: TOML puts every key after a header into that table, so `allow_python_eval = false` written below `[recipes]` would not apply. Only nothing at the path counts as no file. A directory, a dangling or looping link, a file that cannot be read, one over 1 MiB, one that is not UTF-8 (Notepad's "Unicode" option writes UTF-16), or one that does not parse (including values `tomllib` cannot build, such as a 5000-digit integer or deep nesting) is ignored for `transport`, `host`, `port`, and `recipe_dir`, which then come from the environment or their defaults. In a file that parses, a `transport`, `host`, or `port` of the wrong type (a table, an array, `port = 'abc'` or `true`) is ignored with a warning too, so a bad file never stops the server before the MCP handshake; the environment values stay strict. It is not ignored for eval (next paragraph). `qgis_diagnose` reports it as a `config_file` check with status `error` (path, the TOML error with line and column, the quoting hint), and the overall status drops from `healthy` to `degraded` (TASK-27).

**Python eval.** The same `config.toml` reads `allow_python_eval`, default true, so `qgis_eval` stays available and a replay's `--allow-eval` switch is unchanged. `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL` overrides the file: `1` enables, `0` refuses, and any other non-blank value (`false`, `off`, `yes`) refuses too, naming the value. There is no CLI flag. Order: environment, then the file, then the default. The file fails closed: when `config.toml` exists but cannot be used (the cases in the previous paragraph), eval is refused, because the file may hold `allow_python_eval = false`; only `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1` turns it back on. A top-level `allow_python_eval` that is not a TOML boolean (`"false"` in quotes, `0`) is refused, and so is the key written inside any table instead of the top level, whatever its value. Before TASK-27 every one of these cases left eval on: an unknown environment value was ignored, and a Windows backslash path silently dropped `allow_python_eval = false`. A missing file, or a key found nowhere in the file, leaves eval on. When eval is refused, `qgis_eval` raises `PythonEvalDisabledError` before any code runs. The message gives the reason (the flag, the environment, the file and its TOML error, or the bad value) and names `qgis_expression`, `qgis_recipe`, and the fix.

**Named recipes.** The same `config.toml` may set `recipe_dir` to a directory of user recipe files. The directory is off when the key is missing, blank, `false`, not a string, or inside a `[table]`, and when the file cannot be used. In the last three cases the refusal of a user recipe names the file and the reason instead of saying the key is unset. `QGIS_MCP_WORKFLOWS_RECIPE_DIR` overrides the file; an empty value, `0`, `off`, or `false` turns the directory off even when the file names one. A user recipe is JSON that pins a built-in recipe. It is not Python, and this server does not sandbox Python. `allow_python_eval` does not enable the directory, and turning eval off does not disable the built-in recipes. A call that used a user recipe is left out of `qgis_export_session` unless `trust_foreign=True`, the same gate a foreign `qgis_eval` uses. A built-in recipe does not read the directory and replays without that flag.

**Headless runtime.** Standalone PyQGIS via `qgis_process` (CLI) for simple ops, with a long-lived Python subprocess holding `QgsApplication` for complex ops. Headless mode forces `QT_QPA_PLATFORM=offscreen` and disables any GUI calls. Render only — no project save, no plugin install, no UI mutation.

**Headless deadline (TASK-33).** Each headless call waits at most its tool's `timeout`, the same number the plugin transport's socket uses (30 s when a tool passes none; renders 60 to 180 s; long jobs and `qgis_eval` 300 s). Past it, a watchdog thread kills the runner and everything in its process tree (`taskkill /T` on Windows, where the launcher is a `.bat`; the runner's own process group elsewhere), so the blocked pipe read sees end of file. The read stays a plain blocking read: `select` does not work on pipes on Windows. The call raises `HeadlessTimeoutError`, which names the command and says the loaded project and layers are gone, and the next call spawns a fresh runner. A call waiting on the lock is held up only until then. The request write is inside the deadline too, so a runner that stops reading cannot block it. Spawning has its own deadline of 120 s for the runner's `ready`, outside the call's. `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT` raises every deadline, the spawn's included, to at least that many seconds; `0` or `off` turns them off; any other value is refused with `InvalidArgumentError`. The plugin transport has no watchdog: its socket gives up on the client side and QGIS Desktop carries on; the render deadline below ends the render itself.

**Render deadline (TASK-34).** Both executors send `deadline_s` in the request envelope, beside `type` and `params`: the call's seconds less a margin of 15 %, at least 2 s and at most 10 s (`helpers.render_deadline`; 60 s gives 51 s). The plugin turns it into a `time.monotonic()` deadline for that command. All ten map renders (`render_map_base64`, `render_layers_to_path`, `render_wkt_features`, `render_choropleth`, `render_trajectory`, `render_od_flows`, `render_catchment`, `render_diagram_map`, `render_link_density`, `batch_render`) wait through `_wait_for_render`: a local `QEventLoop` that the job's `finished` or a single-shot `QTimer` ends. At the deadline the job is cancelled (`job.cancel()`, which returns once the workers see the flag) and the plugin raises an error starting `Render cancelled at its deadline`. The partial image is never saved. The server maps that text to `RenderTimeoutError`: QGIS, its project and its layers stay; in headless the render ends before the watchdog, so the runner survives. `batch_render` stops at the deadline and returns what it drew, with each value left listed in `errors`. A plugin older than this ignores `deadline_s`, and a server older than this sends none; either way renders wait as before. A command never starts inside another: Qt does not deliver the socket timer's event again while `process_server` runs (checked live on Qt 5), `process_server` also returns while a command runs, and `execute_command` refuses a nested command as Busy. `tests/test_render_deadline_live.py` runs the real socket server in a QGIS Python with an event loop.

Layout exports (`QgsLayoutExporter` in `export_layout`, `compose_layout`, `compose_panels`, `export_atlas` and `batch_render` with a layout) have no cancel in QGIS, so they get no render deadline. In plugin transport a slow export still holds QGIS Desktop until it ends, and the socket gives up first. In headless the watchdog above stops the runner. Mapsuke's note that labels on very large polygons can hang an export was not reproduced, so no warning is given.

**Launcher resolution (headless).** `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER` always wins. Otherwise, by platform:

| Platform | Probed, in order |
|---|---|
| Windows | `M:\QGIS LTR\bin\python-qgis-ltr.bat`, `C:\OSGeo4W[64]\bin\python-qgis[-ltr].bat`, then glob `%ProgramFiles%\QGIS *\bin\python-qgis*.bat` (`ProgramFiles`, usually `C:\Program Files`) |
| macOS | QGIS 3 `Contents/MacOS/bin/python3`, then QGIS 4 `Contents/MacOS/python`. Within each: `QGIS-LTR.app`, then `QGIS.app`, then glob `QGIS*.app`. `/Applications` and `~/Applications` for one name are compared together |
| Linux | `sys.executable` (apt/conda PyQGIS is usually importable there) |

LTR is probed first on both Windows and macOS, in both macOS application folders: it is the version this fork targets, so a machine with both installed must not silently fall through to the current release. A QGIS-LTR in `~/Applications` is used before `QGIS.app` in `/Applications`. Homebrew's `python3` is never used on macOS — it has no PyQGIS.

When a glob matches more than one install, the highest version in the QGIS folder or `.app` name wins (`3.40.14` before `3.40.9`, `4.10` before `4.2`), including a newer app in `~/Applications` against an older one in `/Applications`. Text order does not: `3.40.9` sorts after `3.40.14`, and `4_2_2` sorts after `4_10_0`. The version is the last `major.minor` (dots or underscores) in the folder or `.app` name. A lone number is not one, so `QGIS-nightly-20261217` does not beat `QGIS-final-4_4_0`, and `QGIS-LTR` has no version. The same unversioned name prefers `/Applications`. A relative `%ProgramFiles%`, or one containing `* ? [`, is ignored and the probe uses `C:\Program Files`.

QGIS 4 bundles (vcpkg builds, e.g. `QGIS-final-4_2_2.app`) have no `bin/python3`. `Contents/MacOS/python` is a symlink to a wrapper script that sets `PYTHONHOME=<bundle>/Contents/Frameworks` and execs `Contents/MacOS/python3.12`. The raw `python3.12` is never used: its `sys.prefix` points at the CI build tree, so it fails with "Could not find platform independent libraries". Nor is the wrapper `realpath`ed, because it locates the bundle from its own `$0`.

**Bundle environment (macOS).** QGIS.app sets its own environment when launched normally; a subprocess spawned from outside the bundle inherits none of it. `HeadlessExecutor._bundle_env()` derives these variables from the resolved launcher and injects them, skipping any the caller already set (a user value in either `PROJ_LIB` or `PROJ_DATA` leaves both alone, since PROJ 9.1+ prefers `PROJ_DATA`). The data root is `<bundle>/Contents/Resources` on QGIS 3 and `<bundle>/Contents/Resources/qgis` on QGIS 4:

| Variable | Value | Without it |
|---|---|---|
| `PROJ_LIB`, `PROJ_DATA` | `<data root>/proj` | PROJ cannot open `proj.db`; **every** CRS is invalid (`QgsCoordinateReferenceSystem("EPSG:4326").isValid()` is `False`) and renders reproject wrong rather than failing |
| `GDAL_DATA` | `<data root>/gdal` | GDAL loses its data dictionary |
| `QGIS_PREFIX_PATH` | QGIS 3: `<bundle>/Contents/MacOS`; QGIS 4: the `.app` itself | `pkgDataPath` misresolves. The QGIS 3 value under QGIS 4 gives `.../MacOS/Contents/Resources/qgis`, which does not exist |

Separately, `headless_runner.py` must set Qt's organization/application name (`QGIS` / `qgis.org` / `QGIS3`, or `QGIS4` when `Qgis.versionInt() >= 40000`, matching what each Desktop major writes) *before* constructing `QgsApplication`. QGIS derives the user profile directory from those names, and the profile holds `symbology-style.db`. Left unset the profile resolves to a path that does not exist, `QgsStyle.defaultStyle()` returns **zero** color ramps, and every graduated render collapses to one flat colour for all classes — a choropleth that looks plausible and encodes nothing.

**Interpreter split.** Two Pythons are in play and they are not the same version. `src/qgis_mcp_workflows/` runs under the MCP server's interpreter (3.12+, per `requires-python`). `qgis_mcp_workflows_plugin/` and `executors/headless_runner.py` run under **QGIS's bundled interpreter** — Python 3.9 on QGIS-LTR for macOS. Anything in the plugin package must therefore stay 3.9-compatible; `tests/test_macos_support.py` guards the specific trap already hit (`datetime.UTC`, 3.11+). The plugin must also run under QGIS 4's PyQt6, which removed unscoped Qt5 enums: write `QPainter.RenderHint.Antialiasing`, `QFont.Weight.Bold`, `Qt.AlignmentFlag.AlignTop`, `QFontMetrics.horizontalAdvance()` (these should also be valid on the PyQt5 5.15 that QGIS 3.28+ ships; not yet run on a QGIS 3 build). `test_plugin_avoids_qt5_only_enums` guards the spellings already hit; `compat.py` holds the try-new-then-old shims.

**Co-existence with upstream.** To run side-by-side with `nkarasiak/qgis-mcp`:
- Plugin folder: `qgis_mcp_workflows_plugin/` (vs upstream `qgis_mcp_plugin/`)
- Default socket port: **9877** (upstream uses 9876)
- Python package: `qgis_mcp_workflows` (vs upstream `qgis_mcp`)
- pyproject `name`: `qgis-mcp-workflows`
- Server entry: `qgis-mcp-workflows-server` console script

Upstream's plugin and server stay untouched. If the user installs both, Claude Desktop sees two MCP servers and the LLM picks per request based on tool descriptions.

---

## 3. Naming conventions

- Tool prefix: `qgis_` (consistent with mcp-builder guidance, action-oriented).
- Tool names: `qgis_<action>_<object>` where the action is a verb (`render`, `load`, `style`, `inspect`, `batch`, `export`). Two exceptions: `qgis_eval` (escape hatch, intentionally short) and `qgis_figures_to_pptx` (the underscore-`to` is a deliberate workflow signal).
- Field names in tool responses: `snake_case`, never PyQGIS PascalCase. Translate at the executor boundary.
- Output paths: always absolute. Tools do not write relative paths. If the input is relative, resolve against the user's `cwd` or an explicit `output_dir` parameter.

---

## 4. Tool surface (45 workflow + 1 escape hatch)

For each tool: signature, what it does, response shape, and the typical chain.

### Connectivity (2)

#### `qgis_ping() → {pong: bool, transport: str}`

Liveness check against the active executor (plugin socket or headless subprocess). Always registered, including compound mode.

#### `qgis_diagnose() → {status, transport, checks}`

Plugin-side health checks plus `enrich_diagnose` (server vs plugin version match) and a `config_file` check: `ok` with `{path, present}`, or `error` with `{path, error, hint, effect}` when `config.toml` exists but cannot be read or parsed (§2), which also turns `healthy` into `degraded`. Always registered. Call this after an update, when a tool looks missing, or when `qgis_eval` is refused unexpectedly.

### Inspection & Loading (5)

#### `qgis_layer_inspect(path: str) → LayerInfo`

Read-only metadata for a vector or raster file on disk. **Does not load** the layer into any project. Use this before `render_*` so the LLM knows which fields exist.

```python
LayerInfo = {
    "path": str,
    "geometry_type": "point" | "line" | "polygon" | "raster" | "no_geom",
    "crs": str,            # EPSG code or proj string
    "n_features": int,
    "extent": [xmin, ymin, xmax, ymax],
    "fields": [{"name": str, "type": str, "n_unique": int | None}],
}
```

`n_unique` is filled when `n_features ≤ 10_000` (one extra no-geometry scan). Larger layers (trajectory CSVs) leave it `None` so inspect stays cheap.

Chains into: `qgis_load_layer`, `qgis_render_choropleth`, `qgis_render_trajectory`, `qgis_spatial_join`.

#### `qgis_load_layer(path: str, name: str | None = None, crs: str | None = None) → LoadedLayer`

Load a layer into the active project (plugin mode) or the headless QGIS app. Returns a layer_id used by styling and render tools. `crs` overrides the file's CRS if specified (e.g., for shapefiles missing `.prj`). An unstyled file layer (no `.qml` beside it, no default style stored in its GeoPackage) keeps QGIS's default symbol but takes its colour from ColorBrewer Set2 at `crc32` of its NFC file name (plus `|layername=`), so it looks the same in every session, machine and replay; QGIS's own default colour is random. The same applies to `qgis_compose_layout`'s `layer_paths`. A project with random colours turned off keeps its chosen default colour. Files that share a name (`A/links.gpkg`, `B/links.gpkg`) share a colour: style one explicitly.

```python
LoadedLayer = LayerInfo | {"layer_id": str}
```

Chains into: `qgis_style_*`, `qgis_render_map`.

#### `qgis_project_load(qgz_path: str) → ProjectInfo`

Load a saved `.qgz`/`.qgs`. All layers and styling come along. Useful for the W17 weekly deck pattern where the QGIS project is the source of truth and we just want to export figures.

```python
ProjectInfo = {
    "project_path": str,
    "crs": str,
    "extent": [xmin, ymin, xmax, ymax],
    "layers": [{"layer_id": str, "name": str, "geometry_type": str, "visible": bool}],
    "layouts": [{"name": str}],   # print composer layouts available for export
    "unavailable_layers": [str],  # layers whose data source is missing; kept, not drawn
}
```

Chains into: `qgis_export_layout`, `qgis_render_map`, `qgis_batch_render`.

#### `qgis_project_inspect(max_layers: int = 50, max_fields: int = 30) → ProjectSnapshot`

The project already open, in one read-only call (v1.28, TASK-35). Loads nothing and changes nothing. Before it, the `qgis://project` resource gave at most 10 layers with no fields, sources or layouts, `qgis_project_load` had to load a file first, and `qgis_layer_inspect` takes one file at a time. Most useful in plugin transport before `qgis_batch_render`, `qgis_export_layout` or `qgis_export_atlas`. A new tool rather than a wider `qgis_project_load`, because loading and describing differ in what they change; compound mode reaches it as `qgis_inspect(kind="open_project")`.

```python
ProjectSnapshot = {
    "project_path": str,           # "" for a project never saved
    "title": str,
    "crs": str,
    "n_layers": int,               # all of them, also past max_layers
    "layers": [{                   # Layers-panel order, groups flattened; then layers not in the panel
        "layer_id": str, "name": str,
        "type": str,               # vector, raster, mesh, vector_tile, point_cloud, annotation, group, tiled_scene
        "provider": str,
        "source": str,             # publicSource(), then redacted again server-side (datasources.redact)
        "crs": str, "valid": bool,
        "visible": bool,           # checked, with every parent group checked
        # vector only:
        "geometry_type": str, "n_features": int, "n_selected": int,
        "n_fields": int,           # all of them
        "fields": [{"name": str, "type": str}],   # the first max_fields
    }],
    "layers_truncated": bool,
    "layouts": [{"name": str, "n_pages": int, "atlas_enabled": bool}],
    "map_themes": [str],
    "canvas": {"extent": [xmin, ymin, xmax, ymax], "scale": float, "crs": str} | None,  # plugin transport only
    "transport": str,
}
```

`max_layers` is 1 to 500 and `max_fields` 0 to 500; other values raise `InvalidArgumentError`. A source keeps no password, user, key, token or query string and is cut at 200 characters. An older plugin without `project_snapshot` gets an error that names the restart.

#### `qgis_field_summary(path: str, field: str) → FieldSummaryResult`

Summarize one field on a vector file or CSV (v1.29). Upstream `get_field_statistics` needs a layer id already in the project. This reads the file and does not add it to the project. The handler does not touch `iface`.

A field QGIS marks numeric, or a text field whose non-null values are all numbers, returns `kind="numeric"`: `count`, `n_null`, `minimum`, `maximum`, `sum`, `mean`, and population `stdev` (divide by `count`, the same aggregate QGIS calls `stdev`). An all-null column is numeric with `count` 0. Blank text counts as null. Any non-numeric value returns `kind="text"`: `distinct_count` and up to 50 `distinct_values` in first-seen order. `distinct_capped` is true when the distinct count stopped at 10,000, and `distinct_count` is then that cap. A text field with more than 200,000 features is refused. When the layer does not know its feature count (a CSV often reports none), the scan counts and stops at 200,000 instead of reading the file to the end. Full mode only.

```python
FieldSummaryResult = {
    "path": str, "field": str, "kind": "numeric" | "text",
    "geometry_type": str, "crs": str,
    "n_features": int, "n_null": int, "count": int,
    "minimum": float | None, "maximum": float | None,
    "sum": float | None, "mean": float | None, "stdev": float | None,
    "distinct_count": int | None, "distinct_values": list[str] | None,
    "distinct_capped": bool,
}
```

Chains into: `qgis_style_graduated`, `qgis_attribute_join`, `qgis_render_choropleth`.

### Analysis (16)

GitHub analogue: nkarasiak `spatial_join` / `zonal_statistics` / `get_unique_values` / `add_table_join` / `sample_raster_values`. Wrapped as atomic workflows (load + compute + write + cleanup). No Processing toolbox. `qgis_buffer`, `qgis_dissolve`, `qgis_clip`, `qgis_erase`, `qgis_voronoi` and `qgis_make_grid` write a polygon or line file another tool can join. They do not call Processing. `qgis_make_grid` is a metre fishnet for cells that are not an existing zone layer. `assets/zones_mesh_l3.gpkg` stays the JIS L3 mesh from `scripts/build_gufm_zones.py`. `qgis_attribute_join` writes a key join. `qgis_sample_raster` writes a raster value onto each point. `qgis_nearest` copies the nearest feature and its distance in metres. `qgis_erase` keeps the outside of a polygon mask; `qgis_clip` keeps the inside. `qgis_trajectory_lines` writes one line per trip from a trajectory CSV. `qgis_length_in_zones` writes metres of line inside each polygon. `qgis_polygon_area` writes square metres on the source CRS. `qgis_aggregate_to_zones` still does not measure length. `$area` in `qgis_expression` stays layer units.

#### `qgis_spatial_join(target_path: str, join_path: str, output_path: str, predicate: str = "intersects", method: str = "one_to_one", join_fields: list[str] | None = None, prefix: str = "", keep_unmatched: bool = True) → SpatialJoinResult`

Join attributes by location. Target keeps geometry; join-layer attributes are copied onto matching features. `predicate ∈ {intersects, contains, within, touches, overlaps, crosses, equals}`. `method="one_to_one"` keeps the first match; `one_to_many` duplicates the target once per match. Collision names get a `_j` suffix. Raises `SpatialJoinEmptyError` when nothing overlaps. This copies attributes. Counting or summing every point or line onto the polygons is `qgis_aggregate_to_zones`.

```python
SpatialJoinResult = {
    "output_path": str,
    "n_target": int, "n_join": int,
    "n_matched": int, "n_unmatched": int,
    "n_output_features": int,
    "predicate": str, "method": str,
    "joined_fields": [str],
}
```

Chains into: `qgis_render_choropleth`, `qgis_style_categorized`, `qgis_layer_inspect`.

#### `qgis_aggregate_to_zones(target_path: str, join_path: str, output_path: str, statistic: str = "count", value_field: str | None = None, field_name: str | None = None) → AggregateToZonesResult`

Count, sum, or mean every join feature that intersects a target polygon. `qgis_spatial_join` with `method="one_to_one"` copies the first match; this tool uses every match. `target_path` is polygons. `join_path` is points or lines. The predicate is `intersects`: a point on the boundary counts, and a line that crosses several polygons counts once in each. One feature is one count. A line is not measured by its length. Metres of line inside each polygon are `qgis_length_in_zones`. This statistic list does not grow a length mode.

`statistic ∈ {count, sum, mean}`. `count` does not read `value_field` (a passed `value_field` is ignored). `sum` and `mean` require `value_field` on the join layer. Nulls, booleans, and values that are not numbers are skipped for `sum` and `mean`; they still count for `count`. A numeric string is read as a number. `sum` of no numbers is 0. `mean` of no numbers is null. A polygon with no match keeps `count` 0 and `sum` 0.

The join layer is transformed into the target CRS before the test, the same way `qgis_spatial_join` does. An empty result still names the CRS each file was opened with.

Zero join features that meet the predicate raise `AggregateEmptyError`. The message names both layers' CRS and geometry types. A target that is not polygon, or a join layer that is not point or line, raises `InvalidArgumentError` before any file is written, and that message names both geometry types and both CRS. The open project is unchanged. The handler does not touch `iface`, so plugin and headless both run it. Output is GeoPackage (`.gpkg`) or GeoJSON (`.geojson` or `.json`), keeps the polygon geometry, and adds one field. The field is `field_name`, or `count` / `sum` / `mean` when `field_name` is omitted. A name already on the target (compared case-insensitively) becomes `name_2`, `name_3`, and so on. The result's `field_name` is the name written. `n_with_value` is the number of polygons whose new field is not null: every polygon for `count` and `sum`, and only polygons with at least one numeric join value for `mean`. Full mode only. Compound mode does not grow a kind for it.

```python
AggregateToZonesResult = {
    "output_path": str,
    "n_target": int,
    "n_join": int,
    "n_with_value": int,
    "field_name": str,
    "statistic": str,
}
```

Chains into: `qgis_render_choropleth(zones_path=output_path, value_field=<field_name>)`.

#### `qgis_zonal_stats(zones_path: str, raster_path: str, output_path: str, stats: list[str] | None = None, prefix: str = "", raster_band: int = 1) → ZonalStatsResult`

Raster statistics per polygon. Numeric stats go through `QgsZonalStatistics` (qgis.analysis — works headless). `stats` may include `count`, `sum`, `mean`, `median`, `stdev`, `min`, `max`, `majority`, and `histogram`. Default `stats=["count","sum","mean"]`. An unknown name raises `InvalidArgumentError` before dispatch. `.gpkg` keeps geometry; `.csv` is attributes only.

`mean` stays the numeric mean of the cell values (`prefix + "mean"`). It is not a land-cover share. `majority` is the most frequent cell value, still from `QgsZonalStatistics`, in the field `prefix + "majority"`.

`histogram` is the class count. It writes one integer column per class id that occurs inside the zones, named `prefix + class id` (`lulc_1`, `lulc_2`, …). Columns are sorted by class id. A class that does not occur gets no column. A zone that lacks a class which occurs in another zone stores 0. The raster's nodata value is not a class. Class ids are whole numbers; a band that is not integer is refused, and the message says to use `mean` for a continuous raster. A histogram field name already on the zones layer is refused; pass another prefix. On the JAXA LULC raster, built-up is class 2, so `prefix="lulc_"` writes numeric `lulc_2`.

Zones are transformed into the raster CRS first, as before. A cell counts when its center falls in the polygon. A polygon smaller than a cell counts when the cell rectangle intersects it. The handler does not touch `iface`.

```python
ZonalStatsResult = {
    "output_path": str,
    "n_zones": int, "n_with_value": int,
    "stats": [str], "fields_added": [str],
    "raster_band": int, "prefix": str,
}
```

Chains into: `qgis_render_choropleth(zones_path=output_path, value_field=...)`. A histogram column such as `lulc_2` is a `value_field` the same way `lulc_mean` is.

#### `qgis_buffer(path: str, output_path: str, distance_m: float) → BufferResult`

Write a buffer around every feature. `distance_m` is metres and must be finite and greater than 0. Points, lines and polygons are accepted. Each output feature keeps the input attributes and a polygon geometry (a multipart buffer stays one feature). The open project is unchanged. The handler does not touch `iface`.

A geographic layer is projected for the measurement and the file is written in the source CRS. The measurement CRS is the UTM zone of the layer-extent centroid after transforming that centroid to EPSG:4326, EPSG:326xx in the north and EPSG:327xx in the south. North of 84° the measurement CRS is EPSG:3995. South of −80° it is EPSG:3031. Quarter-circles use 8 segments. That segment count is not an argument.

A projected layer whose map units are metres, kilometres, centimetres, millimetres, feet, US survey feet, yards, miles or nautical miles is buffered in that CRS. `distance_m` is converted into those units first, so a foot-based CRS still means metres. `measure_crs` is the CRS the distance was applied in. `source_crs` is the layer CRS as opened. When no projected CRS can be chosen, `BufferCrsError` names the layer CRS. A layer with no features, or whose buffers are all empty, raises `BufferEmptyError`. Output is GeoPackage (`.gpkg`) or GeoJSON (`.geojson` or `.json`). Anything else raises `InvalidArgumentError` before dispatch. Full mode only. No Processing.

```python
BufferResult = {
    "output_path": str,
    "n_input": int,
    "n_output": int,
    "distance_m": float,
    "measure_crs": str,
    "source_crs": str,
}
```

Chains into: `qgis_spatial_join`, `qgis_aggregate_to_zones`, `qgis_render_choropleth`.

#### `qgis_dissolve(path: str, output_path: str, field: str | None = None) → DissolveResult`

Write one feature, or one feature per value of `field`. The geometry is the union of that group and may be multipart when the parts do not touch. `field` omitted, or blank, dissolves the layer into one feature. A value groups with Python equality of the plain field value, so `1` and `1.0` are one group and `"1"` is another. NULL is one group. Attributes on the written feature come from the first feature in the group. Empty geometries are skipped and are not a group of their own. A missing `field` raises `FieldNotFoundError`. Zero features written raises `DissolveEmptyError`. Output formats, project, `iface` and full-mode rules match `qgis_buffer`. No Processing.

```python
DissolveResult = {
    "output_path": str,
    "n_input": int,
    "n_output": int,
    "field": str | None,
}
```

Chains into: `qgis_render_choropleth`, `qgis_spatial_join`, `qgis_layer_inspect`.

#### `qgis_clip(path: str, overlay_path: str, output_path: str) → ClipResult`

Cut `path` to the study area in `overlay_path`. The overlay must be polygons. The input may be points, lines or polygons. Overlay polygons are unioned into one mask and transformed into the input CRS before the cut. Each input feature that meets the mask is written once, with its own attributes and the intersection geometry. A polygon that only shares a boundary is written as that shared edge. A feature wholly outside is dropped. A feature the mask splits stays one feature (multipart). The output CRS is the input CRS. Zero features kept raises `ClipEmptyError`. The message names both layers' CRS and geometry types. A non-polygon overlay, or an input that is not point, line or polygon, raises `InvalidArgumentError` and names both geometry types and both CRS. Output formats, project, `iface` and full-mode rules match `qgis_buffer`. No Processing.

```python
ClipResult = {
    "output_path": str,
    "n_input": int,
    "n_overlay": int,
    "n_output": int,
}
```

Chains into: `qgis_render_choropleth`, `qgis_aggregate_to_zones`, `qgis_spatial_join`.

#### `qgis_voronoi(path: str, output_path: str) → VoronoiResult`

Write Voronoi polygons for a point layer. The diagram is `QgsGeometry.voronoiDiagram()` with no extent argument, the same call `qgis_render_catchment` uses to draw the PNG. This tool writes the cells so another tool can join them. The PNG tool stays a PNG. At least 3 points with geometry are required, matching the PNG tool. Fewer than 3, or an empty diagram, raises `VoronoiError`. A layer that is not points raises `InvalidArgumentError` and names the geometry type and the CRS.

Each written cell takes the attributes of the point that falls in it. The first point wins a shared boundary. Coincident points share one cell, so `n_output` can be below `n_input`. The output CRS is the source CRS. The cells are not reprojected. Output formats, project, `iface` and full-mode rules match `qgis_buffer`. No Processing. Network isochrones are not this tool.

```python
VoronoiResult = {
    "output_path": str,
    "n_input": int,
    "n_output": int,
}
```

Chains into: `qgis_spatial_join`, `qgis_aggregate_to_zones`, `qgis_render_choropleth`. `qgis_render_catchment` still draws the PNG.

#### `qgis_make_grid(extent: list[float], output_path: str, cell_m: float, crs: str) → GridResult`

Write a fishnet of square polygons for cells that are not an existing zone layer. `extent` is `[xmin, ymin, xmax, ymax]` in `crs`. It is the box, not a layer path. `cell_m` is the cell size in metres and must be finite and greater than 0. `crs` is a projected CRS whose map units are metres (`EPSG:32654`, `EPSG:6677`). A bare integer is read as an EPSG code.

The cells are axis-aligned squares of `cell_m` in that CRS. They are aligned to multiples of `cell_m` from the CRS origin, so two calls with the same `crs` and `cell_m` share edges and `cell_id` values where the squares are the same. Every cell that intersects the extent is written. A cell that only partly overlaps the extent is still a full square, so `grid_extent` may extend past `extent` out to the next cell line. An edge that already sits on a cell line does not grow an extra cell.

`cell_id` is the text `"{col}_{row}"`. `col` and `row` are the integer indices of the cell's southwest corner divided by `cell_m`, and they may be negative (`-2_-1`). Those fields are what another tool joins on. `id_field` in the result is `cell_id`. The open project is unchanged. The handler does not touch `iface`.

A geographic CRS, or a projected CRS whose map units are not metres, raises `GridCrsError`. The message names the CRS and the map unit. A string QGIS cannot use as a CRS raises `GridCrsError` too. `xmin < xmax` and `ymin < ymax` are required, and every value must be finite. Anything else raises `InvalidArgumentError` before dispatch. More than 250,000 cells raises `GridTooManyError` before a file is written. The message includes the row count, the column count and `cell_m`. Output is GeoPackage (`.gpkg`) or GeoJSON (`.geojson` or `.json`). Full mode only. No Processing.

This is not the JIS L3 mesh. `assets/zones_mesh_l3.gpkg` stays the mesh `scripts/build_gufm_zones.py` builds. This tool does not write that file and does not take a `code`. Passing that checkout path as `output_path` raises `InvalidArgumentError` before dispatch. A `code="jis_l3"` mode can wrap that script later. It is a second product and does not belong on this call.

```python
GridResult = {
    "output_path": str,
    "n_output": int,
    "n_rows": int,
    "n_cols": int,
    "cell_m": float,
    "crs": str,
    "extent": [float, float, float, float],
    "grid_extent": [float, float, float, float],
    "id_field": str,  # "cell_id"
}
```

Chains into: `qgis_aggregate_to_zones`, `qgis_spatial_join`, `qgis_clip`, `qgis_render_choropleth`.

#### `qgis_mesh_cells(value_csv: str, output_path: str, mesh_field: str = "mesh") → MeshCellsResult`

Write one polygon per Japan Standard Mesh (JIS X 0410) code found in a CSV column (v1.27, TASK-26). It exists because mesh-cell maps were the most common gap in the 2026-10-30 recon, and the first target is PFLOW's sim-vs-GPS 500 m figure. Both PFLOW and GUFM drew cells by hand, since nothing turned a mesh-code column into polygons.

**Codes.** Levels 3 (1 km, 8 digits) and 4 (500 m, 9 digits) are supported, one level per file. The digit ranges are:
- first-order lat ≥ 30 and lon 22–53;
- second-order digits 0–7, third-order digits 0–9;
- quadrant 1–4 (1 SW, 2 SE, 3 NW, 4 NE).

Codes are text. Nothing is trimmed or repaired, so `533946113.0` and ` 533946113` are refused with up to 5 samples and a hint to write codes with `dtype=str`. Blank cells are skipped and counted (`n_blank`). Repeats are written once and counted (`n_duplicate`). A column that mixes 8- and 9-digit codes is refused with the count of each. A column with no code, or more than 250,000 cells, is refused before dispatch.

**Cells.** Each cell is the exact rectangle of its code: 1/120° lat × 1/80° lon for level 3, half of each for level 4, on JGD2011 (EPSG:6668), the datum the standard is defined on. The key field is named like `mesh_field` and holds the code text, so `qgis_compose_panels(zones_path=output_path, join_field=mesh_field)` joins the same CSV back. The second field is `level`.

**Decoder.** The pure-Python decoder `jismesh.py` is kept as twin copies in the server and the plugin, like `grid.py`. Its tests pin it to PFLOW `spatial_bin` and GUFM `mobility.vocab` on nine codes, covering all four quadrants. The plugin re-checks the codes, so a direct dispatch cannot write a wrong grid.

**Output and limits.** The output is `.gpkg` or `.geojson`, never `assets/zones_mesh_l3.gpkg`. Not in scope: counting points into cells (PFLOW counts with `spatial_bin`, and the tool never reads raw GPS), levels other than 3 and 4, and full grids over an extent. Full mode only.

```python
MeshCellsResult = {
    "output_path": str,
    "n_output": int,
    "level": int,                       # 3 or 4
    "cell_size_deg": [float, float],    # [dlon, dlat]
    "extent": [float, float, float, float],  # lon/lat of the cells written
    "crs": str,                         # "EPSG:6668"
    "id_field": str,                    # = mesh_field
    "n_blank": int,
    "n_duplicate": int,
}
```

Chains into: `qgis_compose_panels`, `qgis_render_choropleth`, `qgis_clip`, `qgis_aggregate_to_zones`.

#### `qgis_attribute_join(target_path: str, join_path: str, output_path: str, target_field: str, join_field: str, join_fields: list[str] | None = None, prefix: str = "", keep_unmatched: bool = True) → AttributeJoinResult`

Write a key join (v1.29). Upstream `add_table_join` attaches a table inside the open project and writes no file. This copies table attributes onto point, line, or polygon features and writes GeoPackage or GeoJSON. `join_path` may be a CSV or a vector layer. The handler does not touch `iface`. The open project is unchanged. Full mode only. No Processing.

Keys are text. `13101`, `13101.0`, and `"13101.0"` match, because a trailing `.0` is dropped. A leading zero is part of the key: `013101` does not match `13101`, and `011002` does not match `11002` or `11002.0`. A CSV that the OGR driver cannot open is read as delimited text with type detection off, so `013101` stays text. The path is escaped, so a `?` in the file name cannot add delimited-text options. A boolean is `true` or `false`, not `1`. Blank text and non-finite numbers do not match. The first table row for a key wins; later rows increment `n_duplicate_keys`. `join_fields` omitted copies every table field, including the key. A name already on the target gets a `_j` suffix, then `_j2`. `keep_unmatched` true (the default) writes unmatched targets with nulls in the new fields. Zero matches raises `AttributeJoinEmptyError` and names sample keys from both sides. A target that is not point, line, or polygon raises `InvalidArgumentError`. The output CRS is the target CRS, including a CRS that has no EPSG code. Output formats match `qgis_buffer`.

```python
AttributeJoinResult = {
    "output_path": str,
    "n_target": int, "n_join": int, "n_matched": int, "n_unmatched": int, "n_output": int,
    "n_duplicate_keys": int, "joined_fields": list[str],
    "target_field": str, "join_field": str,
}
```

Chains into: `qgis_render_choropleth`, `qgis_expression`, `qgis_layer_inspect`.

#### `qgis_sample_raster(points_path: str, raster_path: str, output_path: str, band: int = 1, field_name: str = "raster_value") → SampleRasterResult`

Write each point with the raster value under it (v1.29). Upstream `sample_raster_values` returns values for a layer already in the project. This writes a point file. Points are transformed into the raster CRS for the sample and written back in their own CRS. The output layer keeps the point layer's CRS, including a CRS that has no EPSG code. A multipart point uses its first vertex. Nodata and points outside the raster are null and counted in `n_nodata`. A 0 read past the raster edge is not kept. If every point is null, `SampleRasterEmptyError` names both CRS and the band. `band` starts at 1. A name collision on `field_name` becomes `field_name_2`. More than 2,000,000 points is refused. The handler does not touch `iface`. Output formats, project, and full-mode rules match `qgis_buffer`. No Processing.

```python
SampleRasterResult = {
    "output_path": str,
    "n_input": int, "n_with_value": int, "n_nodata": int,
    "field_name": str, "band": int, "points_crs": str, "raster_crs": str,
}
```

Chains into: `qgis_style_categorized`, `qgis_aggregate_to_zones`. `qgis_zonal_stats` remains the polygon summary.

#### `qgis_nearest(target_path: str, join_path: str, output_path: str, max_distance_m: float | None = None, join_fields: list[str] | None = None, prefix: str = "", keep_unmatched: bool = True, distance_field: str = "distance_m") → NearestResult`

Copy the nearest join feature onto each target and store the distance in metres (v1.29). `qgis_spatial_join` tests intersects, contains, within, touches, overlaps, crosses, and equals. It does not pick a nearest feature. Processing `native:joinbynearest` stays out. Distance is 0 when the geometries intersect. Lines and polygons use that geometry distance, not a centroid. A tie keeps the earliest join feature. `max_distance_m` omitted means no limit; `0` keeps only intersections. A geographic target is measured in a UTM zone (EPSG:3995 or EPSG:3031 near the poles), the same choice as `qgis_buffer`, and the file is written in the source CRS, including a CRS that has no EPSG code. `measure_crs` names that CRS. Join features that cannot be transformed into that CRS are not candidates. When every join geometry fails that transform, `NearestCrsError` names both CRS. More than 250,000 target×join pairs is refused before the search. Zero matches raises `NearestEmptyError`. A target CRS that cannot be measured in metres raises `NearestCrsError`. The handler does not touch `iface`. Output formats and full-mode rules match `qgis_buffer`. No Processing.

```python
NearestResult = {
    "output_path": str,
    "n_target": int, "n_join": int, "n_matched": int, "n_unmatched": int, "n_output": int,
    "distance_field": str, "measure_crs": str, "max_distance_m": float | None,
    "joined_fields": list[str],
}
```

Chains into: `qgis_render_choropleth`, `qgis_expression`.

#### `qgis_erase(path: str, overlay_path: str, output_path: str) → EraseResult`

Remove the part of each feature that falls inside a polygon mask (v1.29). `qgis_clip` keeps the inside. This keeps the outside. Upstream does this only as a Processing algorithm, which stays out. The overlay must be polygons. The input may be points, lines, or polygons. Overlay polygons are unioned and transformed into the input CRS. A feature that misses the mask is written whole, with its attributes. A feature the mask splits stays one feature. A point inside the mask is dropped. A line left over from a polygon difference is dropped, not written as a polygon. The output CRS is the input CRS. An overlay that cannot be transformed, or whose polygons cannot be unioned, raises `InvalidArgumentError` and writes nothing. An overlay with no geometry subtracts nothing. Zero features left raises `EraseEmptyError`. `n_input` and `n_overlay` are counts of the features read, including when the layer does not report a feature count. A non-polygon overlay, or an input that is not point, line, or polygon, raises `InvalidArgumentError` and names both geometry types and both CRS. The handler does not touch `iface`. Output formats and full-mode rules match `qgis_buffer`. No Processing.

```python
EraseResult = {
    "output_path": str,
    "n_input": int, "n_overlay": int, "n_output": int,
}
```

Chains into: `qgis_render_map`, `qgis_spatial_join`, `qgis_aggregate_to_zones`.

#### `qgis_trajectory_lines(input_path: str, output_path: str, lon_col: str = "lon", lat_col: str = "lat", time_col: str = "datetime", id_col: str = "trip_id", mode_col: str | None = None, sample_rate: float = 1.0, max_points: int = 2_000_000) → TrajectoryLinesResult`

Write one line per `trip_id` from a PFLOW or GUFM trajectory CSV (v1.30). Column defaults match `qgis_render_trajectory`: `lon`, `lat`, `datetime`, `trip_id`, and an optional mode column. Routed output from `qgis_route_on_network` is the same CSV shape. The PNG tool still draws and discards the lines. This writer does not change that tool's sample rate, `max_points`, heatmap, or movingpandas speed bins, and it does not split a trip when a jump is long.

Points stay in file order inside the trip. A trip with fewer than two points is counted in `n_short` and not written. A row with a blank id, or a longitude or latitude that is not a finite number, is counted in `n_skipped`. `n_points` counts valid points after the stride, including trips too short to write. `mode_col` omitted, the line has no mode field. When it is set, `mode` is that value if every kept point of the trip shares it, and null otherwise (`n_mixed_mode`). `datetime_start` and `datetime_end` are the first and last kept points in file order.

The CSV is streamed as UTF-8. A byte that is not UTF-8, including one after an ASCII header, writes nothing and names the encoding. That is not a `sample_rate` error. `sample_rate` of 1 keeps every row. Below 1, the stride is `round(1/sample_rate)`, the same stride the PNG tool uses, and `downsampled` is true. There is no downsample unless the caller sets `sample_rate` below 1. More than `max_points` kept points raises `TrajectoryLinesTooManyError` and the rest of the file is not read. The default cap is 2,000,000. A higher cap is refused. Zero lines raises `TrajectoryLinesEmptyError`. The output CRS is EPSG:4326. Output is GeoPackage or GeoJSON. A path that is not `.csv` is refused; a GPX still goes to `qgis_render_trajectory` for a PNG. The handler does not touch `iface`. The open project is unchanged. Full mode only. No Processing. Passing `assets/zones_tokyo23.gpkg` or `assets/zones_mesh_l3.gpkg` as `output_path` is refused.

```python
TrajectoryLinesResult = {
    "output_path": str,
    "n_rows": int,
    "n_points": int,
    "n_lines": int,
    "n_skipped": int,
    "n_short": int,
    "n_mixed_mode": int,
    "crs": str,             # "EPSG:4326"
    "sample_rate": float,
    "downsampled": bool,
}
```

Chains into: `qgis_clip`, `qgis_length_in_zones`, `qgis_compose_layout`. `qgis_render_trajectory` still draws the PNG.

#### `qgis_length_in_zones(zones_path: str, lines_path: str, output_path: str, field_name: str | None = None) → LengthInZonesResult`

Write the polygons with one new field: metres of line that fall inside each polygon (v1.30). `qgis_aggregate_to_zones` counts a line once in every polygon it touches and does not measure length. This is a separate tool so that count stays count. A line that crosses a boundary is split, and only the piece inside the polygon is summed. A line in two overlapping polygons is counted in both. `total_length_m` is the sum of the written field, so that overlap is in the total twice.

`zones_path` is polygons. `lines_path` is lines. A geographic line is measured in a projected CRS and the polygons are written in their own CRS, the same rule as `qgis_buffer`: the UTM zone of the line-extent centroid (EPSG:3995 or EPSG:3031 near the poles), or the line CRS itself when its map units are a known linear unit. `measure_crs` is the CRS the length was measured in. `source_crs` is the polygon CRS written, including a CRS that has no EPSG code. The polygon geometries are not reprojected.

The field is `field_name`, or `length_m` when `field_name` is omitted. A name already on the polygons (compared case-insensitively) becomes `name_2`, `name_3`, and so on. The result's `field_name` is the name written. Every polygon is written. A polygon with no line inside stores 0. `n_with_length` counts polygons whose length is greater than 0. Zero such polygons raises `LengthEmptyError`. The message names both layers' CRS and geometry types. A zones layer that is not polygon, or a lines layer that is not line, raises `InvalidArgumentError` and names both geometry types and both CRS. More than 250,000 features on either layer is refused before the file is written. A line CRS that cannot be measured in metres raises `LengthCrsError`. The handler does not touch `iface`. The open project is unchanged. Output formats and the committed zone assets match `qgis_trajectory_lines`. Full mode only. No Processing.

```python
LengthInZonesResult = {
    "output_path": str,
    "n_zones": int,
    "n_lines": int,
    "n_with_length": int,
    "total_length_m": float,
    "field_name": str,
    "measure_crs": str,
    "source_crs": str,
}
```

Chains into: `qgis_render_choropleth(zones_path=output_path, value_field=<field_name>)`, `qgis_compose_panels`.

#### `qgis_polygon_area(path: str, output_path: str, field_name: str | None = None) → PolygonAreaResult`

Write the polygons with one new field, square metres, measured in a projected CRS and stored on the source CRS (v1.30). `scripts/build_gufm_zones.py` writes `assets/zones_tokyo23.gpkg` and the mesh as EPSG:4326, and `$area` in `qgis_expression` is layer units, so square degrees. This tool writes a new file. It does not change `$area`, buffer distances, or those committed assets.

The measurement CRS is the same choice as `qgis_buffer`: a geographic layer uses the UTM zone of its extent centroid (EPSG:3995 or EPSG:3031 near the poles); a projected layer whose map units are a known linear unit is measured in that CRS, and feet become square metres. `measure_crs` names that CRS. `source_crs` is the layer CRS as opened, including a CRS that has no EPSG code. The written geometries are the source geometries.

The field is `field_name`, or `area_m2` when `field_name` is omitted. A name already on the layer becomes `name_2`, `name_3`, and so on. Every feature is written. An empty geometry stores null and is not counted in `n_with_area`. `total_area_m2` sums the measured areas. Zero polygons with an area raises `AreaEmptyError`. A layer that is not polygon raises `InvalidArgumentError` and names the geometry type and the CRS. A layer that cannot be measured in metres raises `AreaCrsError`. More than 250,000 polygons is refused before the file is written. The handler does not touch `iface`. The open project is unchanged. Output formats match `qgis_buffer`. Full mode only. No Processing.

```python
PolygonAreaResult = {
    "output_path": str,
    "n_input": int,
    "n_output": int,
    "n_with_area": int,
    "total_area_m2": float,
    "field_name": str,
    "measure_crs": str,
    "source_crs": str,
}
```

Chains into: `qgis_expression` (a rate is a count divided by this field), `qgis_render_choropleth`, `qgis_compose_panels`.

### Styling (2)

#### `qgis_style_categorized(layer_id: str, field: str, palette: str | None = None, classes: list[str] | None = None, outline_color: str | None = None, outline_width_mm: float | None = None, fill_opacity: float | None = None, colors: list[str] | None = None) → StyleResult`

Categorical symbology — one color per unique value of `field`. `palette` is a colorbrewer name; with none given the plugin picks Set2 for up to 8 categories, else Spectral (the same rule colours trajectory modes, by their sorted order). A qualitative scheme (`Set1/2/3`, `Paired`, `Dark2`, `Pastel1/2`, `Accent`) gives its first colors in order and refuses more categories than it has (Set2: 8) with a `Next:` hint to pass `classes` or a continuous palette; a continuous ramp is sampled end to end. An unknown palette name is refused in every tool, never replaced (until v1.15.0 it silently became Spectral, and QGIS's default style has no qualitative ramps, so `"Set2"` always did). `classes` optionally restricts to a subset/order: the listed values take palette colors in the given order (matched on their string form, so `"3"` matches an integer 3), and every other value plus NULL shares one grey `"all other values"` class, reported last in `classes`. The catch-all is omitted when the subset covers every feature. A listed value the layer lacks stays as a 0-feature class, so weekly batches keep one legend and one color per value; a repeated value keeps its first position. NULL cannot be listed by name — it always falls in the catch-all.

`colors` is one `#RGB` or `#RRGGBB` per `classes` entry (same length) and is refused without `classes`. Those values take the listed colours in order; the grey `"all other values"` class stays grey. `outline_color` (`#RGB` or `#RRGGBB`), `outline_width_mm` (0 to 5; `0` is QGIS's one-pixel hairline) and `fill_opacity` (0 to 1) change the stroke and the symbol opacity. On a line layer `outline_color` and `outline_width_mm` are the line. Omitted controls are not sent, and the symbol is unchanged.

```python
StyleResult = {
    "layer_id": str,
    "n_classes": int,
    "classes": [{"value": str, "color": str, "n_features": int}],
    "style_applied": dict | None,  # the controls the caller set; absent from the plugin result when none were
}
```

#### `qgis_style_graduated(layer_id: str, field: str, n_classes: int = 5, mode: str = "quantile", palette: str = "YlOrRd", diverging: bool = False, center: float = 0.0, outline_color: str | None = None, outline_width_mm: float | None = None, fill_opacity: float | None = None, breaks: list[float] | None = None) → GraduatedStyleResult`

Numeric symbology — value-based color ramp. `mode ∈ {"quantile", "equal_interval", "natural_breaks", "pretty"}`. This is the **primitive under `qgis_render_choropleth`**; expose it directly for cases where the user wants styling without immediately rendering.

`breaks`, when set, is the class edges the tool already returns (first lower bound, then each upper bound), length 2–16. The response then has `mode="explicit"` and `n_classes=len(breaks)-1`. `mode`, `n_classes` and `center` do not move those edges. `diverging=True` together with `breaks` is refused. Values outside `[breaks[0], breaks[-1]]` are not drawn; `n_outside_breaks` counts them. If every numeric value is outside, or the field has no number, the call fails and the message includes the data min and max when there are numbers. A class with zero features stays in the legend. The palette is still sampled across the classes, and a qualitative palette that is shorter than the class count is still refused. Stroke and opacity are the same optional arguments as `qgis_style_categorized`.

```python
GraduatedStyleResult = StyleResult | {
    "breaks": [float, ...], "mode": str,
    "n_outside_breaks": int | None,
}
```

### Rendering (5)

#### `qgis_render_map(layer_ids: list[str], output_png: str, width: int = 1600, height: int = 1200, dpi: int = 150, extent: list[float] | None = None, background: str = "white") → RenderResult`

Generic render. Renders the listed layers (in order, bottom→top) to a PNG. If `extent` is omitted, uses the union of layer extents with 5% padding.

```python
RenderResult = {
    "transport": "plugin" | "headless",  # which backend drew this figure
    "output_path": str,
    "width": int, "height": int, "dpi": int,
    "extent": [xmin, ymin, xmax, ymax],
    "crs": str,
    "n_layers": int,
}
```

#### `qgis_render_choropleth(zones_path: str, value_field: str, output_png: str, value_csv: str | None = None, join_field: str = "zone_id", n_classes: int = 5, mode: str = "quantile", palette: str = "YlOrRd", title: str | None = None, legend: bool = True, basemap_paths: list[str] | None = None, width: int = 1600, height: int = 1200, dpi: int = 150, outline_color: str | None = None, outline_width_mm: float | None = None, fill_opacity: float | None = None, breaks: list[float] | None = None, label_size_pt: float | None = None, label_font: str | None = None, label_color: str | None = None, label_halo_mm: float | None = None, label_halo_color: str | None = None) → ChoroplethResult`

**Workflow tool.** Renders a zone-level choropleth in one call.

Two data shapes supported:
- `value_field` is already an attribute on `zones_path` → render directly.
- `value_csv` is provided → join `value_csv[value_field]` to `zones_path` on `join_field` (left join), then render.

The CSV-join path is the PFLOW reality: `zone_trips.csv` (columns `zone_id, origin_trips, dest_trips, total_trips`) joined to a polygon layer keyed by `zone_id`. Zone IDs in PFLOW are string-typed (`MFS01`–`MFS111`, `Z01`–`Z65`, `PRF01`–`PRF47`); `join_field` is whatever the polygon layer uses.

`basemap_paths` lets the caller supply Japan basemap layers (e.g., `polbnda_jpn_new.shp`, `coastl_jpn.shp`) drawn under the choropleth. Optional, but the W17 deck uses them.

Stroke, opacity and `breaks` match `qgis_style_graduated` (v1.18). `label_size_pt` (above 0, at most 72), `label_font`, `label_color`, `label_halo_mm` (0 to 5) and `label_halo_color` extend `label_field`. Any of them without `label_field` is refused. With `label_field` and those omitted, the halo stays 9 pt, 1 mm, white, the default font and the default text colour. A missing `label_font` is listed in `fonts_missing` and the default font draws. An older plugin that accepts the new keys and does not return `style_applied` raises `PluginOutdatedError`: restart QGIS on the plugin transport, or restart the MCP server on headless.

```python
ChoroplethResult = RenderResult | {
    "field": str,
    "n_classes": int,
    "breaks": [float, ...],
    "mode": str,
    "min_value": float, "max_value": float,
    "n_features": int,
    "join": {"csv": str, "field": str, "n_matched": int, "n_unmatched": int} | None,
}
```

Chains into: `qgis_figures_to_pptx`, `qgis_batch_render`.

#### `qgis_render_trajectory(input_path: str, output_png: str, lon_col: str = "lon", lat_col: str = "lat", time_col: str = "datetime", id_col: str = "trip_id", mode_col: str | None = None, render_mode: str = "lines", sample_rate: float = 1.0, max_points: int = 500_000, basemap_paths: list[str] | None = None, extent: list[float] | None = None, width: int = 1600, height: int = 1200, dpi: int = 150, outline_color: str | None = None, outline_width_mm: float | None = None, fill_opacity: float | None = None, label_field: str | None = None, label_size_pt: float | None = None, label_font: str | None = None, label_color: str | None = None, label_halo_mm: float | None = None, label_halo_color: str | None = None) → TrajectoryResult`

**Workflow tool.** Render trajectory data from CSV (with `lon, lat, datetime, trip_id` columns by default — matches PFLOW trajectory CSV schema) or GPX. `render_mode ∈ {"lines", "points", "heatmap"}`.

Big-data discipline. PFLOW trajectory CSVs are 3M+ rows each (74 GB total). Defaults:
- `sample_rate=1.0` keeps every point. Set to `0.01` to render every 100th waypoint.
- `max_points=500_000` is a hard ceiling; exceeded → automatic downsampling with a warning in the response.
- `extent=[lon_min, lat_min, lon_max, lat_max]` (EPSG:4326) clips before rendering.

If `movingpandas` and Trajectools plugin are installed, automatically uses them for richer rendering (speed bins, stop detection); otherwise plain line/point rendering.

Stroke, opacity and labels are the choropleth controls (v1.21). Omitted, they are not sent, and the figure stays `#1f78b4` at 0.6 mm (lines) or a 1.5 mm marker with no outline (points). On a line with no `mode_col`, `outline_color` and `outline_width_mm` are the line, including a movingpandas speed ramp (the colour replaces the ramp). On a line with `mode_col` those two are refused, because they would replace the mode colours; `fill_opacity` still applies. On points the outline is the marker stroke and the fill stays the mode or default colour; a marker drawn with no outline gains a solid stroke when either outline argument is set. `render_mode="heatmap"` refuses all three symbol arguments. `label_field` labels `trip_id`, `mode` (when `mode_col` is set), `speed_kmh` (when movingpandas ran), another CSV column copied onto the layer, or a field on a GPX. Any label argument without `label_field` is refused. With `label_field` and the label arguments omitted, the halo is 9 pt, 1 mm, white. Lines are labeled along the line. `style_applied` and `PluginOutdatedError` match the choropleth.

```python
TrajectoryResult = RenderResult | {
    "n_trajectories": int,
    "n_points_total": int,
    "n_points_rendered": int,
    "downsampled": bool,
    "time_range": [iso_str, iso_str] | None,
    "modes": [str] | None,
    "used_movingpandas": bool,
}
```

The lines as a layer are `qgis_trajectory_lines`. This PNG tool is unchanged: it still loads the CSV, downsamples at `max_points`, and does not write the lines.

#### `qgis_render_od_flows(od_csv: str, zones_layer_path: str, output_png: str, origin_col: str = "origin", dest_col: str = "destination", value_col: str = "trip_count", zone_id_field: str = "zone_id", top_n: int | None = None, basemap_paths: list[str] | None = None, width: int = 1600, height: int = 1200, dpi: int = 150, outline_color: str | None = None, outline_width_mm: float | None = None, fill_opacity: float | None = None, label_size_pt: float | None = None, label_font: str | None = None, label_color: str | None = None, label_halo_mm: float | None = None, label_halo_color: str | None = None) → ODFlowResult`

**Workflow tool.** Render origin-destination arcs over a zones layer. Defaults match PFLOW's `od_flows.csv` schema (`origin, destination, trip_count, avg_distance_km`). `top_n` limits to the strongest N flows. Arc width scales with `value_col`.

Note: PFLOW uses **multiple zone-id systems in different files** (`MFS##`, `PRF##`, `Z##`). The caller must ensure `od_csv[origin_col/dest_col]` and `zones_layer[zone_id_field]` use the same system. Mismatches surface as `n_unmatched_origins` / `n_unmatched_destinations` in the response, not as a silent zero-flow render.

`outline_color` recolors the straight line or the arrow fill. `outline_width_mm`, when set, replaces the data-defined flow width with that constant (mm); omitted, the width still scales with `value_col`. `fill_opacity` is the symbol opacity. The label arguments extend the existing `label_field` (`origin`, `destination`, `trip_count`) and require it. With `label_field` and those omitted, the halo stays 8 pt, 1 mm, white. `style_applied` and `PluginOutdatedError` match the choropleth. `label_field` alone is not a new control: an older plugin already labels.

```python
ODFlowResult = RenderResult | {
    "n_flows": int,
    "n_flows_rendered": int,
    "n_zones": int,
    "max_flow": float,
    "min_flow_rendered": float,
    "n_unmatched_origins": int,
    "n_unmatched_destinations": int,
}
```

#### `qgis_export_atlas(qgz_path: str, layout_name: str, output_dir: str, format: str = "png", dpi: int = 300) → AtlasExportResult`

**Workflow tool.** Export every page of a print-layout atlas. PNG/JPG: one image per coverage feature. PDF: one multi-page `atlas.pdf`. Raises `AtlasDisabledError` when the layout has no coverage layer — then use `qgis_export_layout` or `qgis_batch_render`.

#### `qgis_assign_section_load(od_csv: str, network_path: str, output_csv: str, zones_path: str | None = None, origin_col: str = "origin", dest_col: str = "destination", value_col: str = "trip_count", zone_id_field: str = "zone_id", link_id_field: str = "link_id") → SectionLoadResult`

**Workflow tool.** All-or-nothing assignment of OD volumes onto a directed line network. Requires the `[network]` extra (`networkx`). Zone centroids snap to the nearest graph node; unroutable pairs increment `n_unassigned`. Writes `link_id,volume` for `qgis_render_link_density(load_csv=...)`.

#### `qgis_route_on_network(input_csv: str, network_path: str, output_csv: str, rail_network_path: str | None = None, ...) → RouteResult`

**Workflow tool.** Snap consecutive stops onto a line network and write a routed trajectory CSV. GUFM path: `hero_stops.csv` (or decoded ACT locations) + `10_data/network_cache/drm_inner_tokyo.tsv` (road) and optional `rail_inner_tokyo.tsv` (RAIL/TRAIN legs). Same algorithm as `gufm/scripts/figures/routing.py` (shortest path, 3 km snap, straight-line fallback), as an MCP tool. GeoJSON/GPKG networks work too. Needs `[network]` extra. Does **not** copy the 57 MB TSV into this repo.

```python
RouteResult = {
    "output_csv": str,
    "n_trips": int, "n_legs": int,
    "n_routed": int, "n_straight": int, "n_points": int,
    "network_path": str,
}
```

Chains into: `qgis_render_trajectory(input_path=output_csv, mode_col="mode")`.

#### `qgis_render_link_density(drm_network_path: str, output_png: str, trajectory_csvs: list[str] | None = None, load_csv: str | None = None, ...) → LinkDensityResult`

**Workflow tool.** Render DRM-link traffic density from PFLOW trajectories. Aggregates one or more trajectory CSVs by `link_id`, joins to a pre-built DRM line layer, applies graduated symbology, renders.

Prerequisite: `assets/drm_network.gpkg` built once via `scripts/build_drm_network.py` (see §10 DRM road network). The tool raises `DRMNetworkNotFoundError` with the exact build command if missing.

Big-data discipline. PFLOW trajectory CSVs are 3M+ rows; aggregation streams row-by-row MCP-side, sending only the per-link totals (typically <100k entries) to the plugin. `min_density` denoises rare-traffic links; `top_n` clips to the N densest links.

`aggregation ∈ {"count", "sum"}`. `count` totals trajectory points per link (default). `sum` totals a numeric column (set `value_col`).

`outline_color`, `outline_width_mm` and `fill_opacity` are the choropleth controls on the graduated lines (v1.21). Omitted, the lines stay the palette at 0.6 mm. `outline_color`, when set, replaces the ramp. The label arguments extend `label_field` and require it. With `label_field` and those omitted, the halo stays 7 pt, 1 mm, white. `style_applied` and `PluginOutdatedError` match the choropleth.

```python
LinkDensityResult = RenderResult | {
    "n_trajectory_rows_total": int,
    "n_points_total": int,
    "n_links_with_traffic": int,
    "n_links_rendered": int,
    "n_unmatched_link_ids": int,
    "density_field": str,        # "n_points" or "sum_<value_col>"
    "breaks": [float, ...],
    "mode": str,
    "min_density": float, "max_density": float,
    "aggregation": str,
}
```

Chains into: `qgis_figures_to_pptx`.

### Export & Batch & Delivery (3)

#### `qgis_export_layout(qgz_path: str, layout_name: str, output_path: str, format: str = "png", dpi: int = 300) → ExportResult`

Wraps upstream's print-composer layout export. `format ∈ {"png", "pdf", "svg"}`. Use this when the user has a designed `.qgz` with a print layout and just wants to export it.

```python
ExportResult = {
    "output_path": str,
    "format": str,
    "n_pages": int,
    "layout_name": str,
}
```

#### `qgis_batch_render(template_qgz: str, attribute: str, values: list[str], output_dir: str, layout_name: str | None = None, filename_template: str = "{value}.png", layer: str | None = None) → BatchRenderResult`

**Workflow tool.** Fan-out: open the template project, iterate `values`, filter one layer by `attribute = value`, render to `output_dir`. Used for "render the OD map for each scenario" or "render the choropleth for each timestep."

- **Filtered layer:** `layer` (name or id) if given, else the top-most visible vector layer in the layer tree; the response names it in `target_layer`. (QGIS does not save the active layer in a project, so there is no "active layer" convention.)
- **Without a layout**, the render draws the template's visible layers in layer-tree order (custom layer order if set), plus the filtered layer — never hidden layers.
- If the top-most visible vector layer is unavailable (missing data source) and `layer` is not given, the call fails with `LAYER_UNAVAILABLE` rather than filtering the next layer down.
- The filter quotes the field with `QgsExpression.quotedColumnRef` and the value as an SQL literal. A filter the provider refuses is reported in `errors` for that value; nothing is written for it. The template's own filter on that layer is replaced while rendering and restored afterwards.
- `filename_template` receives the value with path separators and Windows-reserved characters replaced by `_`, so every file stays inside `output_dir`.

```python
BatchRenderResult = {
    "output_dir": str,
    "n_rendered": int,
    "manifest": [{"value": str, "output_path": str, "extent": [...]}],
    "errors": [{"value": str, "error": str}],
    "target_layer": str,
    "unavailable_layers": [str],   # layers whose data source is missing
}
```

#### `qgis_figures_to_pptx(figure_paths: list[str], pptx_path: str, layout: str = "title_and_image", captions: list[str] | None = None, template_pptx: str | None = None) → PptxResult`

**Delivery tool.** Drop the listed PNGs into a `.pptx`, one per slide. Uses `python-pptx`. `layout ∈ {"title_and_image", "image_only", "two_column", "title_image_caption"}`. If `template_pptx` is given, slides are added to that deck rather than a new one.

```python
PptxResult = {
    "pptx_path": str,
    "n_slides_added": int,
    "n_slides_total": int,
    "slide_titles": [str | None],
}
```

Closes the W17 loop in one call.

#### `qgis_export_session(output_py: str, figures: list[str] | None = None, folder: str | None = None, include_evals: bool = True, trust_foreign: bool = False, overwrite: bool = False) → SessionExportResult`

**Delivery tool.** Writes a standalone replay script from provenance sidecars (spec `docs/superpowers/specs/2026-10-08-figure-provenance-design.md` §7): follows `made_by` chains to source data, one step per recorded call (producers first), source inputs checked before anything runs (exit 2 unless `--force`; an SQLite input whose bytes changed only in its header, as when QGIS switches a GeoPackage to WAL, passes with a note, unless a `-wal` or `-journal` beside it holds unrecorded writes), outputs under `replay_<date>/` beside the script unless `--in-place --yes`. Built as an AST; tool and argument names must be real, and only tools that record sidecars are replayable as a figure's own call (`qgis_eval` appears only inside `depends_on`). A call's path arguments must match the sidecar's recorded inputs and outputs, so the input check and `--in-place` guards see every file a step touches. An input is read from a replayed step only when its hash matches that step's recorded file; otherwise it is a checked source input. Skipped figures carry fixed reasons: `no sidecar`, `unknown schema`, `malformed sidecar`, `unknown tool`, `network path`, `invalid depends_on`, `needs session state`, `runs a recorded query` (DuckDB), `arguments disagree with sidecar`, `unsafe file name`, `stale sidecar: figure changed`, `conflicted copy`. State-reading figures (`qgis_render_map`, exports of the loaded project) carry `depends_on` and replay as a block: a fresh QGIS, the recorded loads/styles/evals (loaded layer ids rebound to `layer_N`), then the figure; a figure whose `depends_on` does not cover its layers or project is skipped (`needs session state`). Evals run only with `--allow-eval`: without it the script prints each eval's sha256, size and first lines and exits 3, and `--show-evals` prints the full numbered code; a replayed eval that fails stops the run (exit 1). `trust_foreign=True` keeps evals from sidecars found outside `DROPBOX_ROOT` or not where they claim to be; a sidecar in a shared folder inside `DROPBOX_ROOT` counts as local, so read the code before passing `--allow-eval`. Full mode only.

```python
SessionExportResult = {"output_path": str, "n_figures": int, "n_calls": int, "n_evals": int,
                       "skipped": [{"figure": str, "reason": str}], "warnings": [str]}
```

### Expressions (1)

#### `qgis_expression(layer_path: str, output_path: str, expression: str | None = None, field_name: str | None = None, filter: str | None = None) → ExpressionResult`

Write a new file from a QGIS expression. `expression` adds `field_name` on a copy of the layer (a difference `sim - obs`, a share `"trips" / sum("trips")`). `filter` is its own expression and keeps the features for which it is true. At least one of `expression` or `filter` is required; a blank string counts as omitted. `expression` requires `field_name`. When both are set, the filter runs first and the column is computed on the kept features, so an aggregate sees that filtered set. The open project is unchanged (the layer is never added to it). The handler does not touch `iface`, so plugin and headless both run it. Output is GeoPackage (`.gpkg`) or GeoJSON (`.geojson` or `.json`). Anything else raises `InvalidArgumentError` before dispatch. Full mode only. Compound mode does not grow a kind for it; `qgis_export` stays as it is.

Before any feature is written, the plugin builds each expression on a context that does not load the profile's Python expression functions (`python/expressions`). `referencedFunctions()` must be a subset of `QgsExpression.builtinFunctions()`, and `env` is refused by name even though it is built in (`ExpressionUnsafeError`). The hint says the expression may use fields, geometry, and built-in functions, and that Python stays on `qgis_eval`. A parse error, an unknown field, or an evaluation error (`ExpressionError`) names the QGIS message and the field names on the layer. A filter that keeps nothing raises `ExpressionEmptyError`; the hint says to check the expression with `qgis_layer_inspect`. A `field_name` that is already on the layer is refused.

The new field is numeric when every value is a number or null, boolean when every value is boolean, and text otherwise. `$area` stays the layer's units, including square degrees on EPSG:4326. Square metres on the source CRS is `qgis_polygon_area`.

```python
ExpressionResult = {
    "output_path": str,
    "n_input": int,
    "n_output": int,
    "field_added": str | None,  # the new column, or null when only a filter was set
}
```

Chains into: `qgis_render_choropleth`, `qgis_style_graduated`, `qgis_layer_inspect`.

### Recipes (1)

#### `qgis_recipe(name: str, layer_path: str, output_path: str, crs: str | None = None, lon_field: str | None = None, lat_field: str | None = None) → RecipeResult`

Run one named recipe and write a new file. These are the PyQGIS operations `qgis_expression` does not cover and the geometry writers, the fishnet, aggregation, and zonal stats do not cover. `qgis_expression` adds a column or filters features. It does not change the layer CRS, replace the geometry, or write one feature per part. The caller passes `name`, not Python. This is not a sandbox. `qgis_eval` stays available while `allow_python_eval` is true (see §2). Full mode only. Compound mode does not grow a kind for it. No Processing. The open project is unchanged. The handler does not touch `iface`, so plugin and headless both run it.

Output is GeoPackage (`.gpkg`) or GeoJSON (`.geojson` or `.json`). Anything else raises `InvalidArgumentError` before dispatch.

Built-in names are always available. They do not read `recipe_dir`.

| `name` | Writes | Arguments |
|---|---|---|
| `reproject` | Every feature, transformed into `crs`. The output CRS is `crs`. | `crs` required |
| `centroids` | One point per feature. Attributes are kept. The CRS stays the source CRS. An empty geometry is skipped. | none |
| `explode` | One feature per part. A single-part feature stays one feature. Attributes are copied onto each part. The CRS stays the source CRS. | none |
| `points_from_xy` | A point at (`lon_field`, `lat_field`) for each feature whose values are finite numbers. Other attributes are kept. | `lon_field` and `lat_field` required. `crs` defaults to `EPSG:4326` |
| `extent` | One polygon of the layer extent. `extent` in the result is `[xmin, ymin, xmax, ymax]` in the layer CRS, which is the box `qgis_make_grid` takes. | none |

An argument a recipe does not take is refused before dispatch. The message names the recipe and the argument. A missing required argument is refused the same way. A name that is not a built-in, and is not a user recipe, is refused. The message lists the built-in names.

A user recipe is `{recipe_dir}/{name}.json`. The directory stays off unless `recipe_dir` is set (§2). The file is JSON, not Python. A `code` key is refused; Python stays on `qgis_eval`. The file must contain `recipe`, and that value must be a built-in name. It may pin `crs`, `lon_field`, and `lat_field` for that recipe. It may not set `layer_path`, `output_path`, or any other key. A call argument overrides the file. A file whose stem is a built-in name is never read, so a user file cannot replace `reproject`. The name must be a single path segment (`letters`, digits, `_`); a slash or `..` is refused before the directory is opened. `source` is `builtin` or `user`. `recipe` is the built-in that ran. `name` is the name the caller passed.

A CRS QGIS cannot use raises `RecipeCrsError` and names the CRS. A recipe that writes nothing raises `RecipeEmptyError`. The message includes `n_input` and the layer CRS. A `points_from_xy` field that is not on the layer raises `InvalidArgumentError` and names the field and the fields that are. A layer that is not points, lines, or polygons raises `InvalidArgumentError` for `reproject`, `centroids`, `explode`, and `extent`, and names the geometry type and the CRS. `points_from_xy` accepts a table with no geometry.

`qgis_export_session` replays a built-in `qgis_recipe` with the other file-writing tools. A call whose `name` is not a built-in is a user recipe. It is left out unless `trust_foreign=True`, and the warning tells the caller to pass that flag. That is the same gate foreign `qgis_eval` calls use. The user recipe is not recorded as a `qgis_eval` and does not change `allow_python_eval`.

```python
RecipeResult = {
    "output_path": str,
    "name": str,
    "recipe": str,          # the built-in that ran
    "source": str,          # "builtin" or "user"
    "n_input": int,
    "n_output": int,
    "crs": str | None,      # CRS of the written file
    "source_crs": str | None,
    "extent": [float, float, float, float] | None,  # set by the extent recipe
}
```

Chains into: `qgis_make_grid` (pass `extent`), `qgis_spatial_join`, `qgis_aggregate_to_zones`, `qgis_render_choropleth`, `qgis_expression`.

### Escape hatch (1)

#### `qgis_eval(code: str, return_vars: list[str] | None = None) → EvalResult`

Execute arbitrary PyQGIS. Try `qgis_expression` first for a calculated column or a filter, and `qgis_recipe` for a reproject, centroids, exploding parts, points from longitude and latitude, or an extent polygon. Available in plugin transport (executes in QGIS); in headless transport, runs in the standalone PyQGIS subprocess. `return_vars` lists local variables to capture and return JSON-serialized. Stays available while `allow_python_eval` is true (the default; see §2). When that flag is false, is not a TOML boolean, or `config.toml` cannot be read or parsed, the call raises `PythonEvalDisabledError` and does not run the code. Turning the flag off does not disable `qgis_recipe`.

Crash traps, in the description (TASK-32), each reproduced on QGIS 3.34 in a throwaway subprocess:
- Keep the object that owns a returned part in a variable. `layer.renderer().ranges()[0].symbol().clone()` segfaulted 3 runs of 3, because the range is freed before `clone()`; `ranges = layer.renderer().ranges()` then `ranges[0].symbol().clone()` survived 3 of 3. `QgsPalLayerSettings().format().buffer()` used after the line crashed, raised, or corrupted the heap.
- After `setRenderer`, the old renderer and its symbols are freed: using one read freed memory without an error once and raised `RuntimeError` twice. A layer removed from the project raises `RuntimeError` cleanly, so it is not listed.
- Plugin transport runs eval on QGIS Desktop's GUI thread (the plugin's 25 ms `QTimer`), so a dialog, an event loop or a long loop freezes Desktop. In headless, `QEventLoop().exec_()` ran until the call's deadline stopped the runner (TASK-33). A widget alone did not crash the offscreen runner, so that is not listed.

Mapsuke's other notes (a `qgis._3d` import before 3D APIs, labels on very large polygons hanging a layout export, a pandas datetime case) were not reproduced here and are left out.

```python
EvalResult = {
    "stdout": str,
    "stderr": str,
    "return_values": dict[str, Any],   # only populated if return_vars given
    "exception": str | None,
}
```

Use for the long tail that `qgis_expression`, `qgis_recipe`, and the workflow tools do not cover. This is an escape hatch, not a first choice. There is no Python sandbox around it.

---

### v1.4 additions (cartography) — 2026-06-23

Shipped on `feat/choropleth-diverging-colormaps`, grounded in the `N:\TransInfor`
transit-figure pipeline. Each a separate commit, unit-tested + live-verified.

**New tools (3):**
- `qgis_compose_layout(layer_paths, output_path, title=None, extent=None, page="a4_landscape", legend=True, scale_bar=True, north_arrow=True, dpi=300, width_mm=None, height_mm=None, font_family=None, title_size_pt=None, legend_size_pt=None, legend_corner=None) → ComposeLayoutResult` — programmatic `QgsPrintLayout`: a titled map panel with linked legend, scale bar and north arrow, exported PNG/PDF/SVG. Complements `qgis_export_layout` (which only exports pre-authored `.qgz`). Single panel; multi-panel/inset is future. v1.24 adds optional page millimetres, a font, title and legend sizes, and a legend corner (below). Omitted, the page preset and the 18 pt title stay.
- `qgis_render_diagram_map(layer_path, value_fields, output_png, diagram_type="pie", size=10.0, palette="Set2", extent=None, basemap="none", basemap_opacity=1.0, width=1600, height=1200, dpi=150, outline_color=None, outline_width_mm=None, fill_opacity=None, label_field=None, label_size_pt=None, label_font=None, label_color=None, label_halo_mm=None, label_halo_color=None) → DiagramMapResult` — chart-in-map: a pie/bar `QgsDiagramRenderer` glyph per feature, one slice/bar per `value_field`. v1.21: stroke and opacity on the base symbol, and the same stroke on the diagram pen (omitted pen stays white, 0.2). `size` is unchanged. `label_field` is a field on the layer; omitted label type is 9 pt, 1 mm, white.
- `qgis_render_catchment(points_path, output_png, method="voronoi", extent=None, basemap="none", basemap_opacity=1.0, width=1600, height=1200, dpi=150, outline_color=None, outline_width_mm=None, fill_opacity=None, label_field=None, label_size_pt=None, label_font=None, label_color=None, label_halo_mm=None, label_halo_color=None) → CatchmentResult` — Voronoi (Thiessen) service-area catchments around points via `QgsGeometry.voronoiDiagram` (no Processing dependency). The cells are a PNG. `qgis_voronoi` writes the same diagram as a polygon file. v1.21: stroke and opacity on the cells. Omitted cells stay `200,220,240` at alpha 90 with outline `70,90,120` at 0.3 mm; `fill_opacity` replaces that alpha. Point markers take the same stroke and opacity; omitted markers stay `#b2182b` with no outline. `label_field` is a field on the point layer (9 pt when the label type is omitted).

**New parameters on existing tools:**
- `qgis_render_choropleth` / `qgis_style_graduated`: `diverging: bool = False` + `center: float = 0.0` — diverging colormap with symmetric class breaks pinned at `center`, for signed / net-flux data. `palette` now also resolves scientific colormaps (viridis, cividis, magma, batlow, vik, roma, balance, RdBu, BrBG) vendored in `qgis_mcp_workflows_plugin/colormaps.py` via the shared `_resolve_color_ramp` / `_build_graduated_renderer` helpers. Response echoes `diverging`, `center`, `diverging_one_sided`.
- `qgis_render_choropleth`: `label_field: str | None = None` — labels each polygon with a white halo.
- `qgis_render_od_flows`: `arc_style ∈ {"line", "arrow", "curved"}` — directional `QgsArrowSymbolLayer` arrows, optionally curved; width/head scale with flow.
- `qgis_render_od_flows` / `qgis_render_link_density`: tile `basemap=` + `basemap_opacity` (same live-XYZ presets as choropleth); link-density color routes through the scientific-colormap helper.

**v1.9 leftovers closed:** `qgis_assign_section_load` (all-or-nothing assignment, `[network]` extra) and haloed `label_field` on OD arcs / link-density lines. Trajectory tile `basemap=` shipped in v1.8.

### Basemaps — presets and QuickMapServices (v1.5)

`basemap=` on the render tools accepts three forms:

| Form | Resolved | Example |
|---|---|---|
| `"none"` | nothing drawn; plain background (unchanged legacy behaviour) | `"none"` |
| a preset | MCP-side, from `_BASEMAP_PRESETS` | `"light"` |
| `"qms:<id>"` | **plugin-side**, from the QuickMapServices catalog | `"qms:opentopomap"` |

**Presets are named for role, not vendor** — `light`, `dark`, `streets`, `imagery`. The
CARTO-era names (`positron`, `dark_matter`, `voyager`, `osm`) remain accepted as aliases.
This is a scar: those presets pointed at `basemaps.cartocdn.com`, CARTO put it behind an
API key, and the names went on describing a product they no longer served. A role name
survives a provider swap; a product name becomes a lie. Attribution strings are copied
verbatim from each provider's own metadata — never composed by hand.

**Why QMS resolution happens plugin-side.** The catalog lives in the QGIS *user profile*
(`<profile>/python/plugins/quick_map_services/…`, plus user-added entries under
`<profile>/QuickMapServices/User`). That directory is guaranteed present wherever QGIS is
running and **not** guaranteed on the machine running the MCP server — with
`--transport=plugin` pointed at another host, MCP-side resolution would read the wrong
profile or none at all. So the server passes `{"kind": "qms", "id": …}` through untouched
and `_load_basemap_layer` resolves it. `qgis_mcp_workflows_plugin/quickmapservices.py` is
the single implementation; nothing else parses QMS INIs.

**Not every catalog entry is usable.** `_load_basemap_layer` builds a bare `type=xyz`
provider URI, which — unlike QMS's own loader — performs no CRS assignment. Entries are
filtered, and `qgis_list_basemaps` reports each rejection with its reason:

| Rejection | Why |
|---|---|
| declares an `epsg_crs_id` other than 3857 | our URI assumes 3857; the tiles would draw misregistered — plausible-looking and geographically wrong |
| provider terms restrict tile access to their own apps (Google, Bing, Yandex, HERE, 2GIS, AutoNavi, Waze, Mapbox) | QMS shipping a definition is not permission to use it |
| not a `TMS` entry | WMS/WFS/GDAL sources need a different provider URI |

Resolution mirrors QMS's own loader: zoom defaults of 0/18, the `{y}` → `{-y}` rewrite for
bottom-origin schemes, and the `=`/`&` percent-escaping QMS applies before embedding a URL
in a provider URI. Skipping that last step corrupts any URL carrying a query string.

**A dead basemap is not detectable at runtime.** A key-walled tile server answers HTTP 200
with a well-formed PNG; CARTO's simply reads "API KEY REQUIRED" in every tile.
`QgsRasterLayer.isValid()` reports that the *provider* was constructed, not that a tile
arrived, and no status code or QGIS call separates the two. Only the pixels do. Preset
liveness is therefore a test concern, not a runtime one: `tests/test_basemap_liveness.py`
(`pytest -m network`) fetches a real tile per preset and asserts colour complexity —
measured at 21-24 distinct colours for the watermarked CARTO tile against 179-724 for
working services. Sample dense urban tiles only; a uniform tile reads as "broken" on every
provider, working or not.

---

### Geometry out, and data in from elsewhere (v1.6)

Two items the v0.3 roadmap flagged and v1.x never shipped. Both are now closed;
the roadmap doc itself carries nothing else that isn't already in this file
(§6 out-of-scope, §10 test data), so it is superseded.

**Real WKT from `get_layer_features`.** Points always returned WKT; polygons and
lines returned only `wkt_summary` — a type name and a point count. That asymmetry
is defensible (one prefecture boundary is megabytes of WKT over a length-prefixed
socket) but left no way to get the geometry at all, which the roadmap named as
the blocker for DRM link-density work. `geometry_format="wkt"` is the opt-in,
with `geometry_precision` and `simplify_tolerance` as the size controls; the
default is unchanged.

**`qgis_render_from_duckdb`.** Runs a query against a DuckDB file and renders the
result directly, for PFLOW's DuckDB stores (see §10 — `kichijoji.duckdb` is
1.1 GB with ~10M waypoints) where exporting a CSV first costs both time and an
intermediate file. Four safety properties are
load-bearing, not incidental:

| Guard | Why |
|---|---|
| connection opened `read_only=True` | the target may be irreplaceable simulation output; a query must not be able to `DROP` or `DELETE` it |
| query wrapped in `LIMIT max_features + 1` | a mistaken `SELECT *` against a multi-GB table must not pull it into memory; the extra row is how `row_limit_hit` is reported honestly rather than silently truncating |
| exactly one `SELECT` (`duckdb.extract_statements`) | closing the wrapper's parenthesis and appending statements (`COPY ... TO`, `INSTALL`) is refused before anything runs (TASK-17) |
| `enable_external_access = false`, then `lock_configuration = true`; extension autoinstall/autoload off | `read_only` protects only the database file: without this, SQL could read any file (`read_text`, `read_csv`, `ST_Read`), write files (`COPY ... TO`) or download extensions with the user's rights. The query comes from an LLM or a shared provenance sidecar, so DuckDB's file system, `ATTACH`, extension downloads and the network are off, and it cannot turn the setting back on (TASK-17). Known gap: PROJ behind `ST_Transform` opens files itself, so a `+init=<file>:<key>` CRS can still test whether a local file exists |

Geometry must be named explicitly — `geometry_column` (WKT text) or the
`lon_column`/`lat_column` pair — because a DuckDB table has no convention for
where geometry lives. For a spatial `GEOMETRY` column, wrap it: `SELECT
ST_AsText(geom) AS geom` (built into DuckDB 1.5). Other spatial functions
(`ST_Centroid`, `ST_Transform`, ...) need the spatial extension, which is loaded
from the local install before the lockdown and never downloaded. A view over an
external file (`read_parquet(...)`) cannot be queried: the tool reads only tables
stored in the database.

Rendering is a separate plugin primitive, `render_wkt_features`, which takes
`[{"wkt": ..., **attrs}]` and builds a memory layer. It is transport-agnostic on
purpose: any future caller holding geometry from somewhere other than a file — a
database cursor, an API — renders through the same path.

`outline_color`, `outline_width_mm`, `fill_opacity` and the label arguments (v1.21) are the choropleth controls. On a graduated `value_field` they paint that renderer. On the unstyled path, a line stays `#1f78b4` at 0.6 mm and a point stays `#1f78b4` at 2.5 mm with no outline until a control is set; the point outline is the marker stroke and the fill stays. `label_field` must be a column in the query result. Omitted label type is 9 pt, 1 mm, white. `style_applied` and `PluginOutdatedError` match the choropleth. Compound `qgis_render` forwards these controls for `trajectory`, `od_flows`, `link_density`, `diagram_map`, `catchment` and `duckdb`. `breaks` stays choropleth-only. `mode="map"` refuses them.

---

### Print-layout fonts and millimetres (v1.24)

`qgis_compose_layout` keeps the page presets (`a4_landscape` 297×210, `a4_portrait` 210×297, `a3_landscape` 420×297, `square` 250×250). `width_mm` and `height_mm` are optional and are set together. Both omitted: the preset is the page, and the command body is the v1.23 body. Both set: they are the page (greater than 20 mm, at most 1000) and `page` does not change the size. One without the other is refused.

`font_family` is the title, the legend, and the scale bar. A missing family is listed in `fonts_missing` and QGIS's default font draws. Headless QGIS registers the OS fonts first, the same way panels do. `title_size_pt` (just above 0, at most 72) needs `title`; omitted, the title stays 18 pt bold in a 12 mm band. `legend_size_pt` is the legend text and needs `legend=True`; omitted, the legend font stays QGIS's default. `legend_corner` is `top_left`, `top_right`, `bottom_left` or `bottom_right`, and needs `legend=True`. Omitted, the legend stays inset from the top-right of the map, where v1.23 put it. The scale bar and the north arrow do not move.

Omitted arguments are not dispatched. When any of these is set, the plugin returns `layout_applied` (the keys it applied) and `fonts_missing`. If `layout_applied` is absent, the server raises `PluginOutdatedError`: the running plugin accepted the keys and drew the old page. On plugin transport the hint is to restart QGIS. On headless the hint is to restart the MCP server. Compound `qgis_export(kind="compose_layout")` forwards the same arguments. `ComposeLayoutResult` gains `fonts_missing` and `layout_applied`.

---

### Panel grids with linked scales (v1.16)

`qgis_compose_panels(zones_path, value_csv, value_fields, rows, cols, output_path,
join_field="zone_id", column_titles=None, row_labels=None, share_scale="row",
palettes=None, vmin=None, cap_percentile=100.0, colorbar=True, colorbar_labels=None,
tick_format=".3g", n_ticks=5, unmatched="hide", extent=None, panel_extents=None,
difference_columns=None, width_mm=160.0, height_mm=140.0, font_family=None,
title_size_pt=9.0, label_size_pt=9.0, tick_size_pt=7.0, outline_width_mm=0.05,
outline_color="#cccccc", dpi=300) → PanelsResult`
draws a rows × cols grid of one polygon layer: one panel per CSV column, row by
row. Every panel frames the same extent unless `panel_extents` is set.
That shared extent defaults to the zones drawn in any panel plus 2%: with
`unmatched="hide"`, a 23-ward CSV over a larger szone layer frames the wards,
as the matplotlib figure does.
It exists for camera-ready comparison figures (PFLOW's `fig_spatial`: simulated
vs observed trip shares, origins and destinations) that `qgis_compose_layout`'s
single panel and classed legend cannot make.

**The server decides every number; the plugin only draws.** `panels.py` (pure,
stdlib) groups panels by `share_scale` (`row`, `column` or `all`) and gives each
group one scale. The scale runs from `vmin` (default `min(0, data min)`) to the
`cap_percentile` percentile of the group's values, with numpy's linear
interpolation. Each zone is coloured continuously at `(v - vmin) / (vmax - vmin)`,
clipped to [0, 1], like matplotlib's `Normalize`, through the shared
`_resolve_color_ramp`. Values above a capped top take the top colour, and that
tick reads `≥ x`. Tick labels are `format(value, tick_format)`, a format *spec*,
never a template. The result reports each group's vmin, vmax, data max and
`capped`, so the figure cannot silently differ from the numbers.

**Only drawn zones set a scale (v1.16.2, TASK-24).** Before scaling, the server
asks the plugin for the zones layer's join keys (`get_field_values(path, field)`),
read through the same `_join_keys` helper `compose_panels` joins on, with a NULL
key as `""` on QGIS 3 and 4 alike. CSV keys that no zone carries (a total row,
another zone system) are dropped from every panel, so they move no vmin, vmax,
percentile or data max. The result counts them (`n_csv_keys_unmatched`, with up
to five in `csv_keys_unmatched_sample`), beside `n_matched` / `n_unmatched`,
which count zones with and without values. A CSV with no key on the layer is
refused (`JOIN_NO_MATCH`) before anything renders, and so is one whose keys on
the layer carry no number in any panel column. When only some scale groups are
left without a value (a row whose only numbers sat on a total row), the figure
renders and the result flags each such group `empty: true`. Its panels draw no
values, its colour bar is flat at `vmin`, and its vmin, vmax and data max are
placeholders (North, 2026-11-10: render and flag, not refuse). A plugin older than 1.16.2
answers "Unknown command type", which the tool turns into a restart-QGIS hint.

**Layout.** One colour bar per group, a `QgsGradientFillSymbolLayer` on a layout
shape drawn from the same ramp: right of each row (`row`, `all`) or under each
column (`column`). Bars are inset by half a tick label at each end so stacked
bars' labels never collide. Column titles sit above; row labels are rotated
labels on the left and may hold line breaks (`Origins\nR² = 0.79`). Fonts, sizes
(pt), the zone outline (width in mm, colour) and the page (mm) are arguments.
PDF and SVG stay vector.

**Fonts headless.** Qt's offscreen platform sees only its bundled font (Open
Sans on Windows, with no Japanese glyphs), so `font_family="Arial"` could never
resolve headless, and `港区` in the default font drew as empty boxes. Under the
offscreen platform, `compat.register_system_fonts()` registers the OS font
folders once per process before any label (724 files, 0.13 s on Windows); QGIS
Desktop already has them and is left alone. A family still missing is listed in
`fonts_missing`, and QGIS's default font draws instead.

**Difference columns (v1.24).** `difference_columns` is a list of
`name = left - right` (double quotes optional around each name). That is the
subtraction `qgis_expression` writes as `sim - obs`, computed on the CSV and
joined in as a column `value_fields` can name. Both operands are CSV columns.
A blank, non-numeric or non-finite operand leaves that zone out of the
difference and out of its scale. The result lists the names in
`difference_columns`. Any other expression stays on `qgis_expression`; the
number is written into the CSV before this call. The server still decides the
scale. The plugin receives finished `{key: value}` panels, so an older plugin
draws a difference map without a new command.

**Per-panel extents (v1.24).** `panel_extents` is one `[xmin, ymin, xmax, ymax]`
per panel, row by row, in the zones' CRS. Omitted, every panel keeps the shared
`extent` (or the drawn-zones default), and `extents` is not sent. Set, it
replaces that shared frame: `extent` and `panel_extents` together are refused.
Each box is four finite numbers with `xmin < xmax` and `ymin < ymax`. The
plugin returns `extents_applied`. If that key is absent, `PluginOutdatedError`,
because an older plugin would draw every panel in one frame.

**Refused before QGIS runs:** a `value_fields` length other than rows × cols;
`row_labels`, `column_titles` or `extent` of the wrong length; `palettes` or
`colorbar_labels` with neither 1 nor one entry per group; `n_ticks < 2`; a
`tick_format` that `format()` rejects; `cap_percentile` outside (0, 100]; an
output that is not .png, .pdf or .svg; a `vmin` above a group's top, which
would run its colours backwards; a CSV that is not UTF-8 (CP932 is common for
Japanese data); and a CSV that repeats a key, since keeping either row would
draw a map the CSV does not say. Blank, non-numeric and non-finite CSV cells are
left out of the panel and its scale. Also refused: a `difference_columns` entry
that is not `name = left - right`; a difference name that is already a CSV
column, or that `value_fields` does not name; a difference operand that is not
a CSV column; `panel_extents` of the wrong length; a box that is not four finite
numbers in order; and `panel_extents` together with `extent`. A layer with no key in any
panel fails with `JOIN_NO_MATCH` and samples of both sides' keys. A grid whose
panels would be under 10 mm after titles, labels and bars fails with
`PAGE_TOO_SMALL`. Zones without a value in a panel are hidden, or drawn light
grey (`unmatched="nodata"`). Panel layers take the zones' CRS object itself, so a
custom `.prj` with no EPSG code stays in place.

Full mode only, like `qgis_export_session`. Not in scope: values computed from
points, inset panels.

**v1.27 additions (TASK-26).** These were added for PFLOW's BigData 2026
sim-vs-GPS 500 m figure. The cells come from `qgis_mesh_cells`.

- **`scale="log"`** colours on a log10 scale shared like the linear one.
  - Values of 0 or below, or not finite, count as no value: grey under
    `nodata`, hidden under `hide`. `log_dropped` counts them per panel; blank
    cells are not counted.
  - `vmin` defaults to the group's smallest positive value, and an explicit
    `vmin` must be above 0. The cap percentile is taken on the positive values.
  - The server sends log10 values and bounds, so the plugin's linear colour
    mapping draws the log scale unchanged. `PanelGroup` keeps real units and
    reports `scale`.
  - Ticks fall on powers of ten inside the scale, or are log-spaced when fewer
    than two decades fit. A capped bar ends on `≥ x` and drops a decade tick
    above 0.92 of the bar.
  - Refused: log with `difference_columns`, a non-positive `vmin`, and a group
    whose values were all 0 or below. A group with no values at all still
    renders and is flagged `empty`.
- **`boundary_paths`** (with `boundary_width_mm` = 0.25 and `boundary_color` =
  `#333333`) draws line or polygon files as outline-only layers above every
  panel, for example the 23 wards.
  - They never change the frame. At most 8 files.
  - A missing file is refused before drawing, an unreadable layer raises
    `LayerNotFoundError`, and a point layer raises `InvalidArgumentError`.
  - Provenance records each file (`INPUT_LIST_ARGS`).
- **`map_crs`** draws every panel in a chosen CRS. At Tokyo, degrees draw
  everything about 23% too wide (1/cos 35.7°). Under `EPSG:6677` (JGD2011 /
  Japan Plane Rectangular IX), a 500 m cell keeps its ground shape: 1.22:1
  instead of 1.5:1.
  - `extent` and `panel_extents` stay in the zones' CRS and are transformed as
    boxes. The default frame is transformed, then padded 2% in the map CRS.
  - Only `EPSG:n` or `ESRI:n` (or a bare EPSG number) is accepted, on both the
    server and the plugin. A PROJ string, WKT or path could make PROJ read a
    grid file or fetch a URL. Unset, panels draw in the zones' CRS as before.
- **Borderless cells:** `outline_color="transparent"` gives each cell a
  stroke of at least 0.1 mm in its own colour. Unstroked neighbours left white
  antialiasing seams on projected 500 m cells (worst channel error 71 of 255 at
  300 dpi); with the stroke the worst error was 3. The stroke grows the drawn
  area's outer edge by 0.05 mm.
- **Old plugins:** the plugin echoes `n_boundaries` and `map_crs`, so an older
  plugin that would swallow them raises `PluginOutdatedError`, as
  `panel_extents` already did.

---

## 5. Cross-cutting

**Errors.** Every tool raises a typed exception class that maps to an MCP error response with a `next_action` hint. Examples:

- `LayerNotFoundError(path)` → suggest `qgis_layer_inspect(path)` or check path
- `FieldNotFoundError(field, available_fields)` → list available fields in the message
- `CrsMismatchError(layer_crs, project_crs)` → suggest passing `crs=...`
- `HeadlessUnavailableError` → suggest installing PyQGIS or switching transport
- `RenderTimeoutError(command, detail)` → QGIS cancelled a map render at the call's deadline and kept its project; suggest drawing less
- `HeadlessTimeoutError(command, seconds)` → the headless runner was stopped at the call's deadline and its loaded project is gone; suggest drawing less, reloading the project, or raising `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT`

The mcp-builder skill emphasizes "actionable error messages." Every error message ends with one suggested next tool call.

Every typed error derives from `QgisMcpWorkflowsError`, which subclasses the SDK's `ToolError`. mcp >= 2.1 replaces the message of any other exception with "Error executing tool <name>", so a plain `ValueError` or `RuntimeError` raised from a tool loses its hint there. Argument checks raise `InvalidArgumentError` (also a `ValueError`) instead.

**Project reads.** They never block on QGIS Desktop's modal "Handle Unavailable Layers" dialog: it is dismissed as it opens (keeping the layers as unavailable), and `qgis_project_load`, `qgis_export_layout`, `qgis_export_atlas` and `qgis_batch_render` report those layers in `unavailable_layers`.

**Provenance.** Every file a tool writes through MCP gets `<file>.provenance.json`: the call with every argument (defaults filled in), inputs fingerprinted before the call (sha256 up to `QGIS_MCP_WORKFLOWS_PROVENANCE_HASH_MAX_MB`, default 256; size + mtime above it), the file's own sha256 (size + mtime only above the cap), `made_by` links to producer sidecars whose fingerprint matches, a result summary, and the environment. Paths under `$DROPBOX_ROOT` are stored as `${DROPBOX_ROOT}/…`; others are listed in `machine_specific`. An SQLite input (any file that starts with the SQLite magic: GeoPackage, SpatiaLite, MBTiles) also gets `sqlite_sha256`, its sha256 with the volatile header fields (bytes 18-19, 24-27, 92-99) zeroed, and a non-empty `-wal` file beside it is an implicit input `<argument>:wal`. Python callers (scripts, tests) are not recorded. `QGIS_MCP_WORKFLOWS_PROVENANCE=0` disables it. Spec: `docs/superpowers/specs/2026-10-08-figure-provenance-design.md`.

**State ledger.** `ledger.py` keeps, per server process, the loaded layers with every style call, the loaded project and successful evals (spec §6). A state-reading figure's sidecar snapshots the relevant calls into `depends_on` before the call runs; any figure made after an eval is noted in `unrecorded_state`, and so is a state-reading figure recorded over the plugin transport.

**Datasources.** `datasources.py` (spec §9) adds the files an input brings along: a `.shp`'s `.dbf .shx .prj .cpg` siblings, and the local datasources of a `.qgz`/`.qgs` input (argument `<arg>:datasource`) — `|layername=` stripped, `file:///…?…` delimited text, `dbname='…'`, `./` and `../` relative to the project. Only regular files under the project folder or `DROPBOX_ROOT` are fingerprinted, so the replay's input check also stops when a project's data changed. Databases, web services and GDAL/OGR connection strings (`PG:`, `MSSQL:` …) become `remote` entries with credential-like keys, auth headers, URL userinfo and query strings redacted (as written and after percent-decoding); links below a root are never followed; everything else (out-of-root, missing, memory layers, unparsed) is noted. The project XML comes from the single `.qgs` member, read with a 64 MB cap enforced by reading; only the fixed `<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>` QGIS writes is accepted (any other DOCTYPE or ENTITY → not read), and UNC / `file://host/` paths are never opened.

**Idempotency annotations.** All `render_*`, `export_*`, `figures_to_pptx`, and `batch_render` are non-idempotent (they write files). Annotate accordingly. `layer_inspect`, `style_*` (in headless mode, where styling is in-memory) are read-only or idempotent.

**Output discipline.** Every tool that writes a file returns the absolute path in `output_path`. A leading `~` in a tool path is expanded before that resolution (`os.path.abspath` alone leaves the tilde in place). The path is canonical. Every tool that draws a map (`qgis_render_*`, `qgis_render_from_duckdb`, `qgis_compose_layout`, `qgis_compose_panels`, `qgis_export_layout`, `qgis_export_atlas`, `qgis_batch_render`) includes `transport` (`plugin` or `headless`) so a successful figure says which backend drew it. When the written file is an existing PNG, the MCP result also includes `ImageContent` so the model can see the figure in the same turn. A PNG up to 1.5 MB is attached as it is. A larger one (a 300 dpi figure often is) gets a scaled copy instead (TASK-31): at most 1568 px on the long edge with its aspect ratio kept, PNG if that fits under 1.5 MB, otherwise JPEG on white, made smaller again until it fits. A text block after the image says the preview is scaled and from what pixel size. The scaling uses Pillow, which the `pptx` extra brings and the server does not require. When Pillow is missing, or the file cannot be scaled, no image is attached and a text block says why. The file on disk is never changed. Missing and non-PNG outputs stay path-only, with no note. Tools do not return a parallel `render_map_base64` payload.

**Logging.** Server logs to `~/.local/share/qgis-mcp-workflows/logs/server-{date}.log`. Plugin logs go to QGIS Message Log under tab `qgis-mcp-workflows`.

---

## 6. Out of scope for v1

- Editing features (add/delete/modify). Upstream covers this.
- Running processing algorithms (`qgis_run_processing`). Upstream covers this.
- Layer tree groups, plugin management, system tools (`transform_coordinates`, etc.). Use upstream or `qgis_eval`.
- Real-time canvas mirroring. Render to PNG only.
- 3D view. Not on the roadmap.
- Map server / WMS / WFS. Not on the roadmap.

If a v1 user needs any of these, the answer is: install upstream alongside, or write the call inside `qgis_eval`. A calculated column or a feature filter is `qgis_expression`, not `qgis_eval`. A reproject, centroids, exploding parts, points from longitude and latitude, or an extent polygon is `qgis_recipe`, not `qgis_eval`. A buffer, dissolve, study-area clip, erase, or Voronoi polygon file is `qgis_buffer`, `qgis_dissolve`, `qgis_clip`, `qgis_erase`, or `qgis_voronoi`, not a Processing algorithm. A metre fishnet is `qgis_make_grid`, not Processing `native:creategrid`. A field summary of a file is `qgis_field_summary`, not `get_field_statistics` on a layer id. A key join written to a file is `qgis_attribute_join`, not a project table join. A raster value on each point is `qgis_sample_raster`. The nearest feature, with distance in metres, is `qgis_nearest`. One line per trip from a trajectory CSV is `qgis_trajectory_lines`. Metres of line inside each polygon is `qgis_length_in_zones`. Polygon area in square metres is `qgis_polygon_area`. Network isochrones stay out. A raster calculator, virtual-layer SQL, saving the project, raster hillshade, QML styles, and canvas identify stay out. JIS L3 regeneration stays `scripts/build_gufm_zones.py`. There is no Python sandbox.

---

## 7. Milestones

**v0.1 — design doc** (this file). ✅

**v0.2 — scaffolding.** Rename plugin/package to `qgis_mcp_north_plugin` / `qgis_mcp_north`, change socket port to 9877, update pyproject. Strip the 51 upstream tools from `server.py`. Stub the 13 new tool signatures with `NotImplementedError`. Get `qgis-mcp-north-server` console script running, registering 13 stubs with FastMCP.

**v0.3 — plugin transport, MVP tools.** ✅ Implemented `qgis_layer_inspect`, `qgis_load_layer`, `qgis_render_map`, `qgis_render_choropleth`, `qgis_figures_to_pptx`.

**v0.4 — headless transport.** ✅ Shipped `executors/headless.py` (long-lived PyQGIS subprocess) + `executors/headless_runner.py` (re-uses plugin `QgisMCPServer.execute_command` via a stub `iface`). `--transport={plugin,headless,auto}` CLI flag with auto-probe of port 9877. `qgis_load_layer(crs=...)` wired through plugin's `set_layer_crs` with rollback on failure. New errors: `HeadlessUnavailableError`, `CrsMismatchError`. 3 live executor tests pass against OSGeo4W LTR Python.

**v0.5 — workflow tools (partial).** ✅ Shipped 2026-05-14: `qgis_render_trajectory` (lines/points/heatmap with optional MovingPandas speed bins), `qgis_render_od_flows` (centroid arcs with data-defined stroke width), `qgis_project_load`, `qgis_export_layout` (PNG/PDF/SVG), `qgis_batch_render` (active-layer convention, manifest + per-value errors). New errors: `EmptyAfterFilterError`, `ProjectLoadError`, `LayoutNotFoundError`. 37 new unit tests (66 total). 3 stubs remain.

**v1.0 — tool surface complete + compound mode + W17 demo gate.** ✅ Shipped 2026-05-14: final 3 stubs (`qgis_style_categorized`, `qgis_style_graduated`, `qgis_eval` with `return_vars` capture). `QGIS_MCP_NORTH_TOOL_MODE=compound` toggle exposes 5 grouped tools (`qgis_inspect`, `qgis_style`, `qgis_render`, `qgis_export`, `qgis_eval`) instead of 13 standalone — for token-constrained LLMs. Benchmarks scaffolding (`tests/benchmarks/`, `pytest-benchmark` extra). End-to-end W17 deck demo: `scripts/demo_w17.py` + `tests/integration/test_w17_demo.py` exercising synthetic fixtures across fake/plugin/headless transports. Installer testing (11 tests). README rewritten (no longer describes upstream). Windows-only support claimed; Linux/macOS marked as unverified.

**v0.6 — vault ingest.** ✅ Shipped 2026-05-22 (as v1.3.0). `/kb-ingest qgis H:/Dropbox/qgis-mcp-north` seeded `raw/qgis/dev/`; `/kb-compile qgis` produced 7 concept pages under `wiki/qgis/`. Cross-link stubs added at `wiki/pflow/applications-qgis.md` and `wiki/gufm/applications-qgis.md`. `scripts/weekly_figures.py` renders the figure set into `wiki/qgis/figures/weekly/<date>/`; `/kb-report` produces summaries in `reports/qgis/`. Weekly cadence documented (Monday 09:00 via /schedule, manual fallback supported). See `docs/vault-integration.md` for the workflow.

**v1.0 — first real W17-style deck rendered end-to-end** from a single LLM prompt, using only `qgis-mcp-north` tools.

**v1.1 — rename release.** ✅ Shipped 2026-05-22. Package/plugin/console-script renamed to `qgis-mcp-workflows` (positioning over personal name). Env vars `QGIS_MCP_NORTH_*` → `QGIS_MCP_WORKFLOWS_*`. Co-existence with upstream unchanged: port 9877 stays, plugin folder is now `qgis_mcp_workflows_plugin`. No behavior changes; 99-test suite green before and after. CLAUDE.md, DESIGN.md, README, CHANGELOG updated; historical completion-report docs left untouched as point-in-time snapshots.

**v1.2 — link-density tool.** ✅ Shipped 2026-05-22. New tool `qgis_render_link_density` for DRM-link traffic density choropleths from PFLOW trajectories. Companion one-time prep script `scripts/build_drm_network.py` builds `assets/drm_network.gpkg` from 47 prefecture-sharded DRM TSVs (~14 GB → ~1-2 GB GeoPackage). New optional `[drm]` extra (pyogrio + geopandas) used only by the prep script. New error: `DRMNetworkNotFoundError` with build-script hint. Big-data discipline: streaming aggregation MCP-side, only the aggregated `{link_id → density}` dict crosses the wire. Plugin handler adapted to use existing `QgsGraduatedSymbolRenderer(field)` + `_CLASSIFICATION_METHODS` pattern (not the planned `createRenderer` static method). Resolves §8 open question #8.

**v1.4 — cartography pass.** ✅ Shipped 2026-06-23 on `feat/choropleth-diverging-colormaps`, grounded in the `N:\TransInfor` transit-figure pipeline. Seven slices, each its own commit + verified live against TransInfor data: (1) diverging color schemes + vendored scientific colormaps (`colormaps.py`, shared `_build_graduated_renderer`/`_resolve_color_ramp`); (2) tile basemaps + scientific colormaps on OD-flows & link-density; (3) directional/curved OD arcs (`arc_style`, `QgsArrowSymbolLayer`); (4) `qgis_compose_layout` (programmatic print layouts); (5) haloed `label_field` on choropleth; (6) `qgis_render_diagram_map` (chart-in-map pie/bar diagrams); (7) `qgis_render_catchment` (Voronoi service areas). Tool surface 14 → 17. Deferred to a follow-up PR: `qgis_assign_section_load` (network section-load assignment; `[network]` extra = networkx + scipy). Pre-existing ruff debt (SIM105 ×9, import-sort) left untouched.

**v1.12 — spatial analysis workflows.** ✅ Shipped 2026-09-12. GitHub analogue: nkarasiak `spatial_join` / `zonal_statistics` / `get_unique_values`, wrapped as atomic workflows (no Processing toolbox). `qgis_spatial_join` (`QgsSpatialIndex` + geometry predicates) and `qgis_zonal_stats` (`QgsZonalStatistics` from qgis.analysis, headless-safe). `qgis_layer_inspect` fills `n_unique` when `n_features ≤ 10_000`. Tool surface 22 → 24 workflow tools.

**v1.13 — GUFM leftovers.** ✅ Shipped 2026-09-12. Closed §8 items 3, 5, 6, 9, 13 against GUFM (not PFLOW MFS): Tokyo 23-ward + L3 mesh GeoPackages, Sekimoto-lab blank PPTX default, JAXA LULC raster underlays + published 15-class palette, KSJ `N03_007` as `zone_id`. Palette `gufm` from the Theory Companion. Recipes: `docs/gufm-usage.md`.

**v1.14 — GUFM DRM routing.** ✅ Shipped 2026-09-12. `qgis_route_on_network` snaps stop sequences onto GUFM `drm_inner_tokyo.tsv` / `rail_inner_tokyo.tsv` (or a line GeoJSON/GPKG) and writes a routed CSV for `qgis_render_trajectory`. MCP-side networkx; TSV stays in the GUFM tree (57 MB, not copied).

**v1.15 — figure provenance and upstream review fixes.** ✅ Shipped 2026-10-20. Every file a tool writes gets a `.provenance.json` sidecar (§5); `qgis_export_session` turns sidecars into a replay script that checks its source inputs, replays state-reading figures from the session ledger, and runs recorded `qgis_eval` code only with `--allow-eval`. Project and shapefile datasources are fingerprinted; `qgis_render_from_duckdb` reaches only tables stored in the database. Also: the upstream-review tool fixes (atlas export, `classes`, batch render, unavailable-layer dialogs), typed errors that survive mcp 2.x, and the macOS QGIS 4 headless launcher.

**v1.16 — panel grids.** ✅ Built 2026-11-10 (TASK-22). `qgis_compose_panels` composes a rows × cols grid of one polygon layer on linked colour scales with colour bars, for camera-ready comparison figures (PFLOW `fig_spatial`); scales are computed server-side in `panels.py`, fonts and line weights are arguments, and headless QGIS registers the OS fonts when a requested family is missing. Next: mesh-grid polygons.

**v1.17 — first-use transport and paths.** ✅ `auto` refuses headless while QGIS Desktop is open and Run MCP is not listening (`PluginNotStartedError`). Drawn results carry `transport`. Tool paths expand `~`. `~/.config/qgis-mcp-workflows/config.toml` is read (CLI, then env, then the file). `qgis_figures_to_pptx` raises a typed error when the `pptx` extra is missing. `install.py` syncs the pipeline extras and names the real toolbar control.

**v1.18 — polygon figure controls.** ✅ Optional `outline_color`, `outline_width_mm` and `fill_opacity` on `qgis_render_choropleth`, `qgis_style_graduated` and `qgis_style_categorized` (and the compound forwarders). Explicit `breaks` on the two graduated tools. `colors` on categorized, one hex per `classes` entry. Choropleth label size, font, colour and halo. Omitted arguments are not dispatched, so a v1.17.0 call draws the same figure.

**v1.19 — expressions, eval still on.** ✅ `qgis_expression` writes a GeoPackage or GeoJSON from a QGIS expression (calculated column, filter, or both). `allow_python_eval` in `config.toml` defaults to true; `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL` overrides it. `qgis_eval` keeps running until the flag is set false. Full mode only.

**v1.20 — aggregate points and lines onto polygons.** ✅ `qgis_aggregate_to_zones` counts, sums, or averages every point or line that intersects a polygon. `qgis_spatial_join` still copies the first match. The new field is a `value_field` for `qgis_render_choropleth`. Full mode only.

**v1.21 — line and point figure controls.** ✅ The choropleth stroke, opacity and label arguments on `qgis_render_trajectory`, `qgis_render_od_flows`, `qgis_render_link_density`, `qgis_render_diagram_map`, `qgis_render_catchment` and `qgis_render_from_duckdb`, and on compound `qgis_render` for those modes. Omitted arguments are not dispatched. A line's outline is the line; a point's outline is the marker stroke and the fill stays. OD flow width and the link-density ramp stay as they are until the caller sets the control. OD labels stay 8 pt and link-density labels stay 7 pt when the new label arguments are omitted. `breaks` stays on the choropleth.

**v1.22 — categorical zonal stats.** ✅ `qgis_zonal_stats` accepts `majority` and `histogram`. `majority` is the most frequent cell value. `histogram` writes one integer column per class id that occurs inside the zones (`lulc_2` is JAXA built-up). A class that does not occur gets no column. `mean` stays the numeric mean.

**v1.23 — geometry writers.** ✅ `qgis_buffer`, `qgis_dissolve`, `qgis_clip` and `qgis_voronoi` write a GeoPackage or GeoJSON another tool can join. Buffer distance is metres. A geographic layer is measured in a projected CRS and written back in the source CRS. Dissolve writes one feature, or one feature per field value. Clip cuts to a polygon study area. Voronoi polygons use the same `QgsGeometry.voronoiDiagram` as the catchment PNG, which stays a PNG. Full mode only. No Processing.

**v1.24 — layout type and panel frames.** ✅ `qgis_compose_layout` takes optional `width_mm` and `height_mm`, `font_family`, `title_size_pt`, `legend_size_pt` and `legend_corner`. Omitted, the page preset, the 18 pt title and the top-right legend stay. `qgis_compose_panels` takes `difference_columns` (`name = left - right`, joined into the CSV before the scale) and `panel_extents` (one box per panel). An older plugin that ignores the new keys raises `PluginOutdatedError`.

**v1.25 — fishnet polygons.** ✅ `qgis_make_grid` writes square polygons of `cell_m` metres over an extent, in a projected CRS whose map units are metres. Cells align to the CRS origin, so the same `crs` and `cell_m` share `cell_id`. The file is a GeoPackage or GeoJSON another tool can join. `assets/zones_mesh_l3.gpkg` is unchanged. JIS L3 stays `scripts/build_gufm_zones.py`. Full mode only. No Processing. Named recipes are not this release.

**v1.26 — named recipes.** ✅ `qgis_recipe` writes a file from `reproject`, `centroids`, `explode`, `points_from_xy`, or `extent`. A user recipe directory stays off unless `recipe_dir` is set. A user recipe is JSON that pins a built-in, not Python. Those calls are left out of a replay unless `trust_foreign=True`. No Python sandbox. `qgis_eval` stays available while `allow_python_eval` is true. Full mode only.

**v1.27 — JIS mesh cells and log-scale projected panels.** ✅ TASK-26.
- `qgis_mesh_cells` writes one exact JIS X 0410 cell per level-3 or level-4 code in a CSV column, on EPSG:6668, with the code text as key. Its twin decoder `jismesh.py` is pinned to PFLOW `spatial_bin` and GUFM `mobility.vocab`.
- `qgis_compose_panels` gains `scale="log"`, `boundary_paths` and `map_crs`, for PFLOW's BigData 2026 sim-vs-GPS 500 m figure.
- The real figure needs a PFLOW script that writes the share CSV; that is a separate task.

**v1.29 — file summaries, key joins, raster samples, nearest, erase.** ✅ `qgis_field_summary` reads min/max/mean or distinct values from a file. `qgis_attribute_join` writes a CSV or table onto polygons by key. `qgis_sample_raster` writes a raster band onto each point. `qgis_nearest` copies the nearest feature and the distance in metres. `qgis_erase` keeps the outside of a polygon mask. Upstream's project table join, in-project field statistics, and in-project raster sample are these workflows. Full mode only. No Processing. Omitted arguments on tools that already existed are unchanged.

**v1.30 — trajectory lines, length in zones, area in square metres.** ✅ `qgis_trajectory_lines` writes one line per trip from a trajectory CSV. Column defaults match `qgis_render_trajectory`. The PNG tool is unchanged. `qgis_length_in_zones` writes metres of line inside each polygon. A crossing line is split for the sum. `qgis_aggregate_to_zones` stays count, sum, or mean. `qgis_polygon_area` writes square metres, measured in a projected CRS and stored on the source CRS. `$area` in `qgis_expression` stays layer units. The committed zone assets are not rewritten. Full mode only. No Processing.

---

## 8. Resolved & open questions

Resolved (2026-04-30, against `H:\Dropbox\PFLOW\output (Selective Sync Conflict)\`):

1. ~~**PFLOW zone schema**~~ → Multiple coexisting zone systems: `MFS##` (mesh, ~111 zones in `zone_trips.csv`), `PRF##` (47 prefectures, used in `od_flows.csv`), `Z##` (used in trip-level `trips.csv`). All string-typed. No single "134-zone" file — caller must specify which system per render. CRS: **EPSG:4326** (lon/lat), not JGD2011.
2. ~~**PFLOW value-field conventions**~~ → `total_trips`, `origin_trips`, `dest_trips` (zone_trips.csv); `trip_count`, `avg_distance_km` (od_flows.csv). Tool defaults updated.
3. ~~**GUFM trajectory schema**~~ → Closed in v1.13. Routed CSV from `gufm/scripts/figures/dump_trajectories_for_qgis.py`: `trip_id, seq, lon, lat, mode, datetime`. Same lon/lat/datetime/trip_id defaults as PFLOW; set `mode_col="mode"`. Persona `home_zone` is JIS `N03_007` (e.g. `13101`).
4. ~~**OD CSV shape**~~ → Long format confirmed: `origin, destination, trip_count, avg_distance_km` (12,041 rows in `od_flows.csv`). Tool defaults updated.

Closed in v1.13 (GUFM, not PFLOW MFS):

5. ~~**No master MFS-zone polygon shapefile exists in PFLOW.**~~ Closed in v1.13 against GUFM, not PFLOW MFS. Canonical polygons:
    - `assets/zones_tokyo23.gpkg` — 23 wards, `zone_id` = KSJ `N03_007` (matches GUFM `home_zone`).
    - `assets/zones_mesh_l3.gpkg` — JIS L3 (1 km, ADR-15), dissolved from `Tokyo23_mesh.shp` L4 `KEY_CODE[:8]`.
    Rebuild: `uv run --no-sync --extra drm scripts/build_gufm_zones.py`. Source shapefiles stay in `~/Dropbox/gufm/10_data/urban_kg/urban_data/polygon/`. A fishnet for any other cell size is `qgis_make_grid`. It does not write this file.

6. ~~**PPTX template.**~~ Closed in v1.13. `qgis_figures_to_pptx` defaults to `assets/sekilab_blank.pptx` (Sekimoto-lab 20×11.25 in widescreen, zero content slides). The filled `21_decks/_templates/Seki_Lab_Template_latest.pptx` is 17 slides / one DEFAULT layout and must not be the default (appending would dump figures after lab content). Rebuild: `uv run --no-sync --extra pptx scripts/make_sekilab_blank.py`.

7. **DuckDB integration.** ✅ **Shipped in v1.6** as `qgis_render_from_duckdb`. Flagged here originally against a `viz/pflow.duckdb` that turned out not to exist; the real stores are inventoried in §10.

8. ~~**DRM-link aggregation (v2 candidate).**~~ → Resolved in v1.2 (2026-05-22). Shipped `qgis_render_link_density` + `scripts/build_drm_network.py` (one-time prep, builds `assets/drm_network.gpkg` from 47 prefecture-sharded DRM TSVs). MCP-side streaming aggregation (no full-load), plugin-side graduated line rendering. New `[drm]` extra (pyogrio + geopandas) for the prep script only; tool runtime adds no deps. New error: `DRMNetworkNotFoundError`. See §4 for the tool signature.

9. ~~**JAXA LULC raster as basemap.**~~ Closed in v1.13. `basemap_paths` accepts rasters; filenames matching `lulc` / `jaxa` / `2024jpn` get the 15-class palette copied from the GeoTIFF colour table (`colormaps.JAXA_LULC_CLASSES`). File still lives at `~/Dropbox/PFLOW/Pseudo-PFLOW/src/truck/2024JPN_v25.04_100m/2024JPN_v25.04_100m.tif` (not copied; 16 MB). Analysis path remains `qgis_zonal_stats`.

Resolved during v0.3 (2026-04-30):

10. ~~**`crs` override on `qgis_load_layer`**~~ → Resolved in v0.4. The MCP tool now dispatches `set_layer_crs(layer_id, crs)` after `add_vector_layer` / `add_raster_layer`. On failure, the partially-loaded layer is rolled back via `remove_layer` and the tool raises `CrsMismatchError` with a pointer to `qgis_layer_inspect`. Two unit tests cover the success and rollback paths.

11. ~~**Choropleth memory-layer architecture**~~ → Implemented as a single plugin command (`render_choropleth`) rather than 8 MCP-side dispatch round-trips. Reason: plugin's `get_layer_features(include_geometry=True)` returns geometry summaries, not full WKT (token-efficiency optimisation in upstream). Decision: keep the CSV-parse + `value_dict` build on the MCP side (matches "approach B" intent — stdlib `csv` only), but push the geometry copy + style + render into one atomic plugin command that cleans up after itself.

12. **~~`qgis_figures_to_pptx` layout fidelity~~ closed in v1.8.** `two_column` pairs consecutive figures on one slide; `title_image_caption` uses a newline in `captions[i]` as title vs body under the figure. `title_and_image` / `image_only` unchanged.

Still open after v0.3:

13. ~~**`polbnda_jpn_new.shp` prefecture-id field name.**~~ Closed in v1.13. KSJ N03 schema (same as GUFM `Tokyo23.shp`): `N03_001` prefecture, `N03_004` municipality name, **`N03_007` JIS municipality code** (5-digit, e.g. `13101`). `polbnda_jpn_new.shp` has 1905 municipality polygons, not 47 prefectures — dissolve on `N03_001` for a prefecture choropleth. GUFM 23-ward layer is the Tokyo subset; `assets/zones_tokyo23.gpkg` exposes `N03_007` as `zone_id`.

Resolved during v0.4 (2026-05-01):

14. ~~**Headless executor architecture**~~ → Decided to re-use the plugin's `QgisMCPServer.execute_command` from inside a long-lived QGIS Python subprocess, rather than ship a parallel command-handler implementation. The runner instantiates `QgisMCPServer(host="", port=0, iface=_StubIface())` where `_StubIface` no-ops the rare canvas/layer-tree calls and raises loudly when a Desktop-only operation is reached. Trade-off: plugin and headless share one codebase (good — every v0.5 handler will work in both transports for free), at the cost of any handler that *truly* needs `iface` failing only at runtime. Acceptable: those handlers (e.g., `get_canvas_extent`) shouldn't be reachable from v0.3+v0.5 workflow tools anyway.

15. ~~**Headless launcher discovery**~~ → On Windows, auto-detect `python-qgis-ltr.bat` / `python-qgis.bat` from `M:\QGIS LTR\bin\`, common OSGeo4W roots, and `C:\Program Files\QGIS *\bin\`. Override via `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER`. On Linux/macOS we currently fall back to `sys.executable` and assume PyQGIS is on the active Python's path — needs revisiting if a Linux user reports it.

16. ~~**Subprocess lifecycle**~~ → Lazy-spawn on first dispatch, hold open across the MCP server's lifetime, drain via a `{"type": "shutdown"}` message in `__del__`. `initQgis` costs ~1-2s per spawn, so keeping the process alive is essential. A single `threading.Lock` serializes dispatches — fine for MCP's per-tool-call model. A call past its deadline stops the runner and the next call spawns a new one (TASK-33, §2 Headless deadline).

Still open after v0.4:

17. **`qgis_eval` headless behaviour.** v0.4 plumbs `set_layer_crs` through both transports but `qgis_eval` is still stubbed. v0.5 ships it; the headless implementation will run user code in the runner subprocess where it has full PyQGIS access — but no `iface`. Document this constraint in the tool docstring before shipping.

18. **First headless render benchmark.** v0.4 verified `add_vector_layer` end-to-end through the subprocess (4.84s for cold-start ping + GeoJSON load). `qgis_render_choropleth` against a real shapefile + 47-row CSV has not yet been timed in headless mode — likely fast enough but should be confirmed before claiming v0.4 is production-grade for cron use.

---

## 9. References

- Upstream: `nkarasiak/qgis-mcp` v0.2.1
- mcp-builder skill: `~/skills/mcp-builder/SKILL.md`
- MCP best practices: <https://modelcontextprotocol.io/specification/draft.md>
- Vault context: `H:\Dropbox\obsidian-vault\CLAUDE.md` (PFLOW, GUFM, Karpathy guidelines)

---

## 10. Test data inventory

### GUFM (primary as of v1.13)

Recipes: [`docs/gufm-usage.md`](gufm-usage.md). Rebuild committed assets with
`scripts/build_gufm_zones.py` and `scripts/make_sekilab_blank.py`.

| File | What |
|---|---|
| `assets/zones_tokyo23.gpkg` | 23 wards; `zone_id` = `N03_007` (JIS, e.g. `13101`) |
| `assets/zones_mesh_l3.gpkg` | JIS L3 1 km mesh (ADR-15); `zone_id` = 8-digit code |
| `assets/tokyo23_home_counts.csv` | Demo join CSV: `zone_id,n_persons` from GUFM personas sample |
| `assets/sekilab_blank.pptx` | Default `template_pptx` (lab widescreen, 0 slides) |
| `~/Dropbox/gufm/10_data/urban_kg/urban_data/polygon/Tokyo23.shp` | Source wards (no `.prj`; treat as EPSG:4326) |
| `~/Dropbox/gufm/10_data/urban_kg/urban_data/polygon/Tokyo23_mesh.shp` | Source L4 mesh (`KEY_CODE` 9-digit) |
| `~/Dropbox/gufm/10_data/urban_kg/urban_data/road/Tokyo_railway.shp` | Rail underlay |
| `~/Dropbox/gufm/10_data/urban_kg/urban_data/road/DRM_Tokyo.shp` | Tokyo DRM shapefile (large; do not copy) |
| `~/Dropbox/gufm/10_data/network_cache/drm_inner_tokyo.tsv` | GUFM inner-Tokyo DRM cache (57 MB, 289k links) — `qgis_route_on_network` |
| `~/Dropbox/gufm/10_data/network_cache/rail_inner_tokyo.tsv` | GUFM inner-Tokyo rail cache (649 links) |
| `~/Dropbox/gufm/21_decks/2026-06-12_lab_meeting/_mapdata/hero_stops.csv` | Unrouted ACT stops (seq, lon, lat, clock, act) |
| `~/Dropbox/gufm/10_data/ksj/extracted/N02-22_RailroadSection.geojson` | KSJ rail sections |
| `~/Dropbox/gufm/21_decks/2026-06-12_lab_meeting/_mapdata/gt_routed.csv` | Routed GT trajectories (`mode` column) |
| `~/Dropbox/gufm/10_data/pflow_personas_sample.csv` | `home_zone` matches `N03_007` |

GUFM trajectory columns: `trip_id, seq, lon, lat, mode, datetime`.

### PFLOW (historical W17)

**DuckDB (for `qgis_render_from_duckdb`).** The roadmap named `viz/pflow.duckdb`;

**DuckDB (for `qgis_render_from_duckdb`).** The roadmap named `viz/pflow.duckdb`;
no file by that name exists. The real equivalents, and where they are on macOS:

| File | Size | Useful tables |
|---|---|---|
| `~/Dropbox/PFLOW/output/viz/kichijoji.duckdb` | 1.1 GB | `waypoints` (9.98M rows: `lon`, `lat`, `link_id`, `transport_mode`), `density_hourly` (111k: `grid_lon`, `grid_lat`, `weight`, `hour`), `trips` (75k: `start_lon`/`start_lat`, `end_lon`/`end_lat`) |
| `~/Dropbox/PFLOW/trajectory-viz/demo/demo.duckdb` | 5.8 MB | same schema, demo-sized — the right one for a fast check |
| `~/Dropbox/PFLOW/trajectory-viz/data/gufm/gufm.duckdb` | 19 MB | GUFM; often **locked** by another process, which surfaces as an IO Error even for a read-only connection |

Every one of these stores geometry as **lon/lat DOUBLE columns**, never WKT. So
`lon_column`/`lat_column` is the path PFLOW actually uses, and `geometry_column`
is exercised only by synthetic fixtures until a table with WKT exists.


Concrete files used for design and v0.3 integration tests. All under
`H:\Dropbox\PFLOW\output (Selective Sync Conflict)\` unless noted.

**Trajectory test file** (CSV, EPSG:4326, ~3M rows, ~1 GB)
`trajectory/taxi/osaka/trajectory_0000.csv`
Schema: `taxi_id, trip_id, unix_time_ms, datetime, lon, lat, transport_mode, purpose, passenger_in, fare_yen, is_night_trip, link_id, is_fallback`

**Trip-level CSV** (long-format, ~517k rows)
`trips/taxi/osaka/run_20260422_215846/trips.csv`
Schema: `trip_id, taxi_id, taxi_type, pickup_lon, pickup_lat, dropoff_lon, dropoff_lat, origin_zone, ..., destination_zone, ..., distance_km, fare_yen, ...`
Zone IDs: `Z##` strings.

**Zone-level aggregate** (110 rows, choropleth source)
`trips/truck/run_20260422_215727/zone_trips.csv`
Schema: `zone_id, origin_trips, dest_trips, total_trips`
Zone IDs: `MFS##` strings.

**OD flow matrix** (12,041 rows, long format)
`trips/truck/run_20260422_215727/od_flows.csv`
Schema: `origin, destination, trip_count, avg_distance_km`
Zone IDs: mix of `PRF##` (prefecture) and `MFS##` (mesh).

**Pre-rendered point GPKGs** (50,000-feature samples)
`H:\Dropbox\PFLOW\20_taxi\docs\maps\taxi_{city}_{type}_{pickups,dropoffs}.gpkg`
`H:\Dropbox\PFLOW\20_taxi\docs\maps\truck_{operation}_{origins,destinations}.gpkg`
(moved from `PFLOW\docs\maps\` on 2026-10-20.)
Useful as "load_layer + render_map" smoke-test fixtures.

**Japan basemap shapefiles** — Global Map Japan v2 bundle (EPSG:4326)
`H:\Dropbox\PFLOW\Pseudo-PFLOW\src\shared\gm-jp\`
Contents: `polbnda_jpn_new.shp` (admin boundaries — primary `zones_path` for v0.3 prefecture-level choropleth), plus `coastl_jpn.shp`, `mainland_jpn.shp`, `roadl_jpn.shp`, `raill_jpn.shp`, `riverl_jpn.shp`, `inwatera_jpn.shp`, `builtupa_jpn.shp`, `airp_jpn.shp`, `portp_jpn.shp`, `rstatp_jpn.shp` (basemap layers — drop into `basemap_paths` lists).

**JAXA Land-Use / Land-Cover raster** (100m, 15 classes, EPSG:4326, 16 MB)
`H:\Dropbox\PFLOW\Pseudo-PFLOW\src\truck\2024JPN_v25.04_100m\2024JPN_v25.04_100m.tif`
Categories: water bodies, built-up, paddy, cropland, grassland, DBF, DNF, EBF, ENF, bare, bamboo, solar panel, wetland, greenhouse, rock-reef-tidal-flat. Optional basemap underlay; loads through `qgis_load_layer` → `qgis_render_map` directly, no special tool.

**DRM road network** (TSV, prefecture-sharded, ~14 GB total, EPSG:4326)
`H:\Dropbox\PFLOW\data\network\drm_NN.tsv` (NN = 01..47 by prefecture)
Schema (tab-separated, no header): `link_id, from_node, to_node, road_class_code, c5, c6, c7, c8, from_lon, from_lat, to_lon, to_lat, wkt_linestring`. The `link_id` joins to `trajectory_*.csv[link_id]` — this is the v2 link-density aggregation source. Not in v1.

**Spatial database** — see the DuckDB table at the top of this section. The
`viz/pflow.duckdb` named here originally does not exist; `kichijoji.duckdb`
(1.1 GB) is the real store, and `qgis_render_from_duckdb` shipped in v1.6.

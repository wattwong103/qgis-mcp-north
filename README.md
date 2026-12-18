# qgis-mcp-workflows

A focused fork of [`nkarasiak/qgis-mcp`](https://github.com/nkarasiak/qgis-mcp) for
**transportation-research figure pipelines** — GUFM first, PFLOW still supported,
weekly decks. Workflow tools (collapsible to 5 in compound mode), two transports,
CI-friendly.

> Renamed from `qgis-mcp-north` in v1.1.0. The fork's positioning (workflow tools, not 51 PyQGIS primitives) is now in the name. Existing users: see the [migration note](#v110-rename-migration) below.

![W17 demo screenshot](assets/screenshots/w17_demo.png)

## What this is (and isn't)

**This fork ships workflow tools, not PyQGIS API mirrors.** Each tool encapsulates
an end-to-end action: render a choropleth, drop figures into a deck, batch a
parameter sweep. The fork was cut from upstream's 51-tool surface specifically to
make end-to-end figure pipelines a single LLM prompt.

If you need feature editing, processing algorithms, layer-tree management, or
plugin tooling — install [upstream `nkarasiak/qgis-mcp`](https://github.com/nkarasiak/qgis-mcp)
**side by side**. The two run together: different plugin folders, different ports
(9877 vs 9876), different package names. Claude Desktop sees both MCP servers and
the LLM picks per request.

## Architecture

```
                   ┌───────────────────────────────────────┐
                   │          MCP Server (FastMCP)         │
                   │   src/qgis_mcp_workflows/server.py        │
                   └───────────────┬───────────────────────┘
                                   │
                      ┌────────────┴────────────┐
                  transport=plugin        transport=headless
                      │                         │
       TCP socket → port 9877    subprocess → PyQGIS Python
       → QGIS Desktop plugin     (no QGIS Desktop needed)
                      │                         │
                      └──────────┬──────────────┘
                                 ▼
                             PyQGIS API
```

Both transports execute the **same** plugin handler code (`QgisMCPServer.execute_command`).
The headless runner injects a stub `iface` that no-ops UI calls. Every command
handler that doesn't touch the canvas / layer-tree-view works in both transports
for free — a v0.4 architectural promise that v0.5+ tools inherit.

## Tools (46 standalone — 45 workflow + `qgis_eval`; 5 grouped in compound mode)

| Tool | Purpose |
|---|---|
| `qgis_spatial_join` | Join attributes by location; writes GeoPackage / GeoJSON |
| `qgis_aggregate_to_zones` | Count, sum, or mean points or lines onto polygons; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_buffer` | Buffer points, lines, or polygons by a distance in metres; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_dissolve` | One feature, or one feature per field value; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_clip` | Cut a layer to a polygon study area; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_voronoi` | Voronoi polygons from the same diagram as the catchment PNG; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_field_summary` | Min, max, mean, or distinct values of one field on a file. Full mode only |
| `qgis_attribute_join` | Join a CSV or table onto a layer by key; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_sample_raster` | Raster value at each point; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_nearest` | Nearest feature and its distance in metres; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_erase` | Remove the part of each feature inside a polygon mask; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_trajectory_lines` | One line per trip from a trajectory CSV; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_length_in_zones` | Metres of line inside each polygon; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_polygon_area` | Polygon area in square metres; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_make_grid` | Metre fishnet of square polygons over an extent; writes GeoPackage / GeoJSON. Does not replace the JIS L3 mesh. Full mode only |
| `qgis_mesh_cells` | One polygon per JIS mesh code (1 km / 500 m) in a CSV column; writes GeoPackage / GeoJSON on JGD2011. Full mode only |
| `qgis_expression` | Calculated column and/or filter from a QGIS expression; writes GeoPackage / GeoJSON. Full mode only |
| `qgis_recipe` | Named recipes: reproject, centroids, explode, points from lon/lat, extent polygon. User recipes stay off unless `recipe_dir` is set. Full mode only |
| `qgis_zonal_stats` | Raster statistics per polygon (JAXA LULC, DEM), plus majority and a class histogram → GeoPackage or CSV |
| `qgis_export_atlas` | Export every atlas page from a print layout (PNG per feature or one PDF) |
| `qgis_assign_section_load` | All-or-nothing OD → link volumes (`[network]` extra); feed `load_csv` to link-density |
| `qgis_route_on_network` | Snap stop sequences onto DRM/rail (GUFM Tokyo TSV); writes routed CSV |
| `qgis_ping` | Liveness check against the plugin socket or headless subprocess |
| `qgis_diagnose` | Stack health + plugin vs server version match |
| `qgis_render_from_duckdb` | Render a DuckDB query result directly, with optional stroke, opacity and labels
| `qgis_list_basemaps` | List every basemap `basemap=` accepts here: presets + QuickMapServices catalog |
| `qgis_layer_inspect` | Metadata-only inspect (no project mutation) |
| `qgis_load_layer` | Register layer + return layer_id; optional CRS override |
| `qgis_project_load` | Load `.qgz`/`.qgs` → layers + layouts |
| `qgis_style_categorized` | Categorical (one color per value) symbology |
| `qgis_style_graduated` | Graduated (value-binned) — quantile/equal/jenks/pretty |
| `qgis_render_map` | Generic multi-layer render to PNG |
| `qgis_render_choropleth` | Zone polygon + value CSV → choropleth, one call |
| `qgis_render_trajectory` | Lines/points/heatmap from CSV/GPX. Stride sampling; optional stroke, opacity and labels |
| `qgis_render_od_flows` | Origin-destination arcs over a zones layer. Width scales with flow unless a stroke width is set |
| `qgis_export_layout` | Print-composer → PNG/PDF/SVG |
| `qgis_compose_layout` | Print layout from layers: title, legend, scale bar, north arrow. Optional page millimetres, font, title and legend size, legend corner |
| `qgis_compose_panels` | Grid of map panels on linked colour scales (linear or log), with difference columns, per-panel extents, boundary outlines and a map CRS → PDF/SVG/PNG |
| `qgis_batch_render` | Fan-out per attribute value; manifest + per-value errors |
| `qgis_figures_to_pptx` | Assemble PNGs into a PowerPoint deck (defaults to Sekimoto-lab blank) |
| `qgis_export_session` | Write a replay script that re-makes figures from their `.provenance.json` sidecars |
| `qgis_eval` | Arbitrary PyQGIS escape hatch with `return_vars` capture |

Full input/output schemas, response shapes, and error taxonomy: [`docs/DESIGN.md`](docs/DESIGN.md).

### Compound mode

Set `QGIS_MCP_WORKFLOWS_TOOL_MODE=compound` to collapse the surface to 5 grouped tools
for token-constrained LLMs (Haiku, small open-weights). Same plumbing, smaller
schema:

- `qgis_inspect(kind, path, register?)` → replaces `layer_inspect` / `load_layer` / `project_load`
- `qgis_style(type, ...)` → replaces both styling tools
- `qgis_render(mode, ...)` → replaces the 4 render tools
- `qgis_export(kind, ...)` → replaces layout/batch/pptx
- `qgis_eval` → unchanged

## Quickstart

### 1. Prerequisites

- **QGIS** 3.28 or newer ([download](https://qgis.org/download/)). On Windows, the
  OSGeo4W LTR installer is recommended; on macOS, the QGIS-LTR `.app` from qgis.org.
- **Python** 3.12+
- **uv** package manager — [install uv](https://docs.astral.sh/uv/getting-started/installation/)

### 2. Clone + install

```bash
git clone https://github.com/wattwong103/qgis-mcp-workflows.git
cd qgis-mcp-workflows
python install.py
```

The installer:
- Symlinks `qgis_mcp_workflows_plugin/` into your active QGIS profile.
- Sets up the Python venv (`uv sync` with the `pptx`, `network`, `duckdb`, `drm`, and `trajectory` extras). Do not reuse a Dropbox-synced `.venv` from another machine — recreate it.
- Optionally configures MCP clients (Claude Desktop, Claude Code, Codex, Grok, Cursor, VS Code, Windsurf, Zed).

Non-interactive:

```bash
python install.py --non-interactive --clients claude-desktop,claude-code,codex,grok
```

Remote mode (no clone needed; uses `uvx` from GitHub):

```bash
python install.py --remote --clients claude-desktop
```

### 3. Enable the plugin in QGIS

1. Restart QGIS.
2. Plugins menu → Manage and Install Plugins → enable "QGIS MCP Workflows".
3. Click **Run MCP** on the toolbar (Plugins menu → **QGIS MCP**). It listens on `localhost:9877`. The icon turns green while the socket is up.
4. Optional: open that button's menu and tick **Auto-start on startup**. It is off until you tick it, so a QGIS restart otherwise needs the click again.

### 4. Use it

From any MCP client, after `qgis_diagnose` (it reports whether the server and the plugin are the same version):

```
> Render a choropleth of assets/tokyo23_home_counts.csv joined to
  assets/zones_tokyo23.gpkg on zone_id, field n_persons, palette gufm.
  Save to /tmp/gufm_wards.png.
```

That pair is in the repo: `zone_id` on the wards is the JIS code (`13101` for Chiyoda), and the CSV uses the same codes. A `~/...` path is expanded. Do not join PFLOW `zone_trips.csv` (`MFS##`) to `polbnda_jpn_new.shp` (KSJ `N03_007`) on `zone_id` — that join is empty.

GUFM recipes: [`docs/gufm-usage.md`](docs/gufm-usage.md). PFLOW (historical): [`docs/pflow-usage.md`](docs/pflow-usage.md).

## Configuration

| Variable | Default | Description |
|---|---|---|
| `QGIS_MCP_WORKFLOWS_TRANSPORT` | `auto` | `plugin` / `headless` / `auto`. `auto` uses the plugin when Run MCP is listening. If QGIS Desktop is open and that button was not clicked, tools error instead of drawing an empty headless project. Headless is used only when Desktop is not running. |
| `QGIS_MCP_WORKFLOWS_TOOL_MODE` | `full` | `full` (standalone tools) / `compound` (5 grouped tools) |
| `QGIS_MCP_WORKFLOWS_HOST` | `localhost` | Plugin socket host |
| `QGIS_MCP_WORKFLOWS_PORT` | `9877` | Plugin socket port (upstream uses 9876) |
| `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER` | (auto-detected) | Headless: Windows `python-qgis(-ltr).bat`, or macOS `<QGIS.app>/Contents/MacOS/bin/python3` (QGIS 3) / `<QGIS.app>/Contents/MacOS/python` (QGIS 4) |
| `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT` | (per tool) | Headless: at least this many seconds per call; `0` or `off` for no deadline |
| `QGIS_MCP_WORKFLOWS_LOG_FILE` | `~/.local/share/qgis-mcp-workflows/server.log` | Rotating log (5MB × 3); empty disables |
| `QGIS_MCP_WORKFLOWS_LOG_LEVEL` | `INFO` | File log level (console always WARNING+) |

CLI flag `--transport=plugin|headless|auto` overrides the env var, which overrides `~/.config/qgis-mcp-workflows/config.toml` (`transport = "plugin"` or `"headless"`, optional `host` and `port`). The server logs the choice before the first tool call.

`config.toml` is TOML: write a Windows path in single quotes (`recipe_dir = 'C:\Users\me\recipes'`) or with forward slashes. In double quotes the backslashes are escapes and the file does not parse. A file that does not parse refuses `qgis_eval` (it may have held `allow_python_eval = false`) until it is fixed or `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1` is set; `qgis_diagnose` shows the error and its line.

## Headless mode (cron / unattended renders)

Windows:

```powershell
$env:QGIS_MCP_WORKFLOWS_TRANSPORT='headless'
$env:QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER='M:\QGIS LTR\bin\python-qgis-ltr.bat'
uv run --no-sync qgis-mcp-workflows-server
```

macOS — the launcher is auto-detected from `/Applications` and `~/Applications`
(`QGIS-LTR.app`, then `QGIS.app`, then any `QGIS*.app`; the higher version
wins across both folders), so no path
is needed:

```bash
QGIS_MCP_WORKFLOWS_TRANSPORT=headless uv run --no-sync qgis-mcp-workflows-server
```

`HeadlessExecutor` lazy-spawns a PyQGIS subprocess on first dispatch and keeps it
open for the MCP session lifetime. `initQgis` costs ~1-2s per cold start; never
restart per call.

A headless call that outlives its tool's timeout (30 s to 300 s, the same as the
plugin socket's) stops the subprocess, and the error says the loaded project is
gone; the next call starts a fresh one. Set `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT`
to give every call at least that many seconds, or `0` to wait for ever.

With no plugin listening and no headless launcher found, `--transport=auto` (the
default) still starts: tools return a "No QGIS backend" error until QGIS is
reachable, instead of the MCP connection closing at startup. If QGIS Desktop
itself is running and Run MCP was not clicked, the error says so and headless
is not used.

## Platform support

- **Windows** — supported since v1.0. Tested with OSGeo4W LTR.
- **macOS** — supported since v1.4.1. Headless transport verified end-to-end
  against QGIS-LTR 3.40.5 on Apple Silicon (choropleth render, correct graduated
  ramp, `EPSG:4326`/`EPSG:6677` resolving). Plugin transport uses the same profile
  paths `install.py` already handled. The headless launcher is auto-detected from
  `/Applications` and `~/Applications` (`QGIS-LTR.app`, then `QGIS.app`, then any
  `QGIS*.app`, highest version across both folders), and the
  subprocess inherits `PROJ_LIB`, `GDAL_DATA` and `QGIS_PREFIX_PATH` derived from
  that bundle. Homebrew's `python3` is deliberately *not* used — it has no PyQGIS.
  QGIS 4 bundles (e.g. `QGIS-final-4_2_2.app`) are found too, via their
  `Contents/MacOS/python` wrapper; headless verified against QGIS 4.2.2 (Qt 6.11).
- **Linux** — should work via PyQGIS-on-PATH (apt/conda installs put it on
  `sys.executable`); set `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER` if not. Unverified.

### macOS notes

Two things bite anyone running PyQGIS outside the `.app` bundle, and both are
handled automatically — they matter only if you set the env vars yourself:

- **`PROJ_LIB` / `GDAL_DATA`.** Without them PROJ can't open `proj.db` and *every*
  CRS comes back invalid — `QgsCoordinateReferenceSystem("EPSG:4326").isValid()`
  is `False`. Renders then reproject wrong instead of failing loudly.
- **The user profile.** QGIS derives it from Qt's organization/application name.
  Unset, it resolves to `~/Library/Application Support/profiles/default` rather
  than `.../QGIS/QGIS3/profiles/default`, `QgsStyle.defaultStyle()` loads zero
  color ramps, and every graduated render silently collapses to one flat colour
  for all classes.

QGIS-LTR bundles **Python 3.9**, so everything under `qgis_mcp_workflows_plugin/`
(which runs in QGIS's interpreter, not the server's 3.12) must stay 3.9-compatible.

**QGIS 4 plugin.** QGIS 4 Desktop reads its own profile (`.../QGIS/QGIS4/profiles/default`).
`python install.py` links the plugin into the QGIS3 profile and, once QGIS 4 has been
started at least once (so `.../QGIS/QGIS4` exists), into the QGIS4 profile too. Then
enable it in *Plugins → Manage and Install Plugins* (restart QGIS if it is not listed).

## Development

```bash
# Unit tests (no QGIS needed — mocked executor)
uv run --no-sync pytest tests/

# Lint
uv tool run ruff check src/ tests/ scripts/

# Benchmarks (opt-in)
uv sync --extra bench --extra trajectory
uv run --no-sync --extra bench pytest tests/benchmarks/ -m bench

# End-to-end W17 demo (synthetic fixtures only — runnable in CI)
uv run --no-sync scripts/demo_w17.py
```

## Coexistence with upstream

Both `qgis-mcp-workflows` (this fork) and `nkarasiak/qgis-mcp` can run side-by-side:

| | This fork | Upstream |
|---|---|---|
| Plugin folder | `qgis_mcp_workflows_plugin/` | `qgis_mcp_plugin/` |
| Default port | 9877 | 9876 |
| Package name | `qgis_mcp_workflows` | `qgis_mcp` |
| Tool count | 13 (or 5 compound) | 51 |
| Headless | yes | no |

Claude Desktop sees both servers; the LLM picks per request. Use **upstream** when
you need the long tail of PyQGIS primitives (feature editing, processing
algorithms, layer-tree groups). Use **this fork** for the figure-rendering
workflows above.

## Project status

- **v1.0.0** (2026-05-14): Tool surface complete. 99 unit tests pass.
- See [`CHANGELOG.md`](CHANGELOG.md) for the full history.

## v1.1.0 rename migration

If you previously installed `qgis-mcp-north`:

1. Re-run the installer: `python install.py` — it will install the new plugin folder (`qgis_mcp_workflows_plugin/`) and add a new MCP client config key (`qgis-workflows`).
2. Remove the old plugin folder: `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/qgis_mcp_north_plugin` (Windows: `%APPDATA%\QGIS\QGIS3\…`).
3. Remove the old MCP client entry: `python install.py --uninstall --clients claude-desktop` against the `v1.0.0` version of this repo, or hand-edit `claude_desktop_config.json` to remove the `"qgis-north"` key.
4. Restart QGIS, enable the "QGIS MCP Workflows" plugin in the Plugins dialog, click Run MCP on the toolbar (Plugins menu: QGIS MCP). Tick Auto-start on startup in that button's menu if you do not want to click it after every restart.
5. Env vars: rename any `QGIS_MCP_NORTH_*` in your shell profile / launch scripts → `QGIS_MCP_WORKFLOWS_*`. Port `9877` is unchanged.

## License

GPL-3.0 — inherited from upstream `nkarasiak/qgis-mcp`. See [`LICENSE`](LICENSE).

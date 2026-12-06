# JIS mesh cells and log-scale projected panels: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the tooling for PFLOW's BigData 2026 figure: simulated vs GPS on 500 m JIS mesh cells, side by side, on one log colour bar, with 23-ward outlines, true to shape. The parts are:
- a new tool `qgis_mesh_cells`, which writes JIS mesh cells from a mesh-code column;
- three new options on `qgis_compose_panels`: `scale="log"`, `boundary_paths` and `map_crs`.

**Architecture:**
- **Decoder.** A pure-Python JIS X 0410 decoder (`jismesh.py`), kept as byte-identical twin copies in `src/qgis_mcp_workflows/` and `qgis_mcp_workflows_plugin/`, like `grid.py`.
- **`qgis_mesh_cells`.** The server validates the codes and dispatches `mesh_cells`. The plugin builds EPSG:6668 polygons and writes them with `_write_features`.
- **Log scale.** It lives in `panels.py` and the server: the plugin receives log10 values and keeps its linear colour mapping.
- **`boundary_paths` and `map_crs`.** They change the plugin's map items. The plugin echoes both back, so an old plugin raises `PluginOutdatedError` instead of drawing the wrong map.

**Tech Stack:** Python 3.12 server (FastMCP, pydantic), PyQGIS plugin (Python 3.9 / PyQt5+PyQt6), pytest with `FakeExecutor` and headless QGIS live tests.

**Spec:** `docs/superpowers/specs/2026-12-06-jis-mesh-cells-design.md` (approved by North 2026-12-06). Task: `backlog/tasks/task-26 - JIS-mesh-cells-and-log-scale-projected-panels.md`.

**Workspace:**
- Worktree `C:/Users/north/work/worktrees/qgis-mcp-north-task-26`, branch `task/task-26-jis-mesh-cells`, with its own `.venv`. Never touch the shared Dropbox `.venv`, and never run plain `uv sync`.
- If the venv is missing, rebuild it with `uv sync --frozen --offline --all-extras`.
- Every command below runs from the worktree root.

## Global Constraints

- **Levels:** 3 (1 km, 8 digits) and 4 (500 m, 9 digits) only.
- **Cell size:** level 3 is 1/120° lat × 1/80° lon; level 4 is half of each.
- **Quadrant digit:** 1 SW, 2 SE, 3 NW, 4 NE.
- **Digit ranges:** first-order lat (digits 1–2) ≥ 30; first-order lon (digits 3–4) from 22 to 53; second-order digits (5, 6) 0–7; third-order digits (7, 8) 0–9; quadrant (9) 1–4.
- **Cells CRS:** `EPSG:6668` (JGD2011 geographic). The key field is named like `mesh_field` (default `mesh`) and holds the code text; a second field is `level`.
- **Codes are text:** no trimming and no float repair. `533946113.0` and ` 533946113` are refused, with up to 5 samples. Blank or whitespace-only cells are skipped and counted. Duplicates collapse to one cell and are counted.
- **One level per file:** a mixed column is refused, with the count of each level.
- **Limits:** `MAX_CELLS = 250_000`. `output_path` must end in `.gpkg` or `.geojson` and must not be `assets/zones_mesh_l3.gpkg`.
- **New `qgis_compose_panels` defaults:**
  - `scale="linear"`;
  - `boundary_paths=None`, `boundary_width_mm=0.25`, `boundary_color="#333333"`;
  - `map_crs=None`, which means the zones' CRS, today's behaviour.
- **Log scale:**
  - values ≤ 0 or non-finite are "no value" and counted per panel; blank cells are not counted;
  - `vmin` defaults to the group's smallest positive value, and an explicit `vmin` must be greater than 0;
  - the cap percentile is taken on the positive values;
  - result numbers are in real units;
  - log together with `difference_columns` is refused, and so is a group whose values are all ≤ 0.
- **`extent` and `panel_extents`** stay in the zones' CRS. Under `map_crs` they are transformed as bounding boxes. The default frame (zones drawn) is transformed and then padded 2% in `map_crs`.
- **Errors:** every error message ends with `Next:`. Paths go through `user_abs`.
- **Compatibility:** the plugin stays Python 3.9- and PyQt6-safe. `jismesh.py` has no PyQGIS, no `match`, and no runtime `X | Y`.
- **Mode:** full mode only (no compound kind).
- **Release:** version 1.27.0 in `pyproject.toml`, `qgis_mcp_workflows_plugin/metadata.txt` and `uv.lock`. Tool count 37 total (36 workflow + `qgis_eval`).
- **Checklist:**
  - `uv run --no-sync pytest tests/ -q`
  - `uv tool run ruff@0.16.5 check src/ tests/`
  - `uv run --no-sync python -c "import ast,pathlib;[ast.parse(p.read_text(encoding='utf-8'),feature_version=(3,9)) for p in pathlib.Path('qgis_mcp_workflows_plugin').glob('*.py')]"`
- **Known suite failures on main** (2026-12-06): `test_headless_executor.py::test_add_vector_layer_returns_layer_id` (WinError 32), plus 5 Windows-only failures in `test_expression.py` and `test_recipes.py`, which have their own task. No other failure is acceptable.

## Review Focus

1. A mesh column with a BOM header (`\ufeffmesh`) or codes padded with spaces: the BOM is read away (`utf-8-sig`), while a padded code is refused with its `repr` shown, never silently trimmed. Tested in Task 2 by `test_bom_header_reads_and_padded_codes_are_refused`.
2. Under log, one panel whose values are all ≤ 0, in a group whose other panel has positive values: the figure renders, that panel draws grey or hidden, and `log_dropped` counts it. Tested in Task 3 by `test_a_panel_without_positive_values_renders_in_a_mixed_log_group`.
3. A log group with a single positive value: a flat scale with one tick and no division by zero. Tested in Task 3 by `test_log_ticks_flat_group_has_one_tick`.
4. `map_crs` together with `panel_extents`: each per-panel box, given in the zones' CRS, frames its own zone after the transform. Tested in Task 5 by `test_panel_extents_are_transformed_under_map_crs`.
5. A boundary file that is a point layer: refused with a `Next:` hint, not drawn as dots. Tested in Task 4 by `test_a_point_boundary_file_is_refused`.

---

### Task 1: JIS mesh decoder (twin module)

**Files:**
- Create: `src/qgis_mcp_workflows/jismesh.py` and `qgis_mcp_workflows_plugin/jismesh.py` (byte-identical)
- Test: `tests/test_jismesh.py`

**Interfaces:**
- Produces (both copies):
  - `MESH_CRS = "EPSG:6668"`, `MAX_CELLS = 250_000`;
  - `CELL_DEG = {3: (1/80, 1/120), 4: (1/160, 1/240)}`, giving `(dlon, dlat)`;
  - `code_level(code) -> int | None`: 3 or 4 for a valid code text, else `None`;
  - `cell_bounds(code) -> tuple[float, float, float, float]`: `(lon_min, lat_min, lon_max, lat_max)`; raises `ValueError` for an invalid code;
  - `check_codes(raw) -> dict`, with keys `codes` (valid unique codes in first-seen order), `level` (3, 4 or `None`), `levels` (`{3: n3, 4: n4}` over valid codes), `n_blank`, `n_duplicate`, `n_bad` and `bad` (up to 5 `repr()` strings of invalid entries, in first-seen order).

- [ ] **Step 1: Write the failing tests** in `tests/test_jismesh.py`.

  The pinned vectors were computed 2026-12-06 by running PFLOW `10_people/analysis/gps_val/spatial_bin.py` (`to_mesh_code`, `mesh_centroid`) and GUFM `gen-ufm/src/mobility/vocab.py` (`mesh_code`, `mesh_code_l4`) read-only. Both agree on every code below, and each centre encodes back to its own code.

```python
# code -> cell centre (lon, lat) from PFLOW spatial_bin.mesh_centroid
PINNED = {
    "53394611": (139.76875, 35.67916666666667),    # L3, Tokyo Station
    "533946111": (139.765625, 35.677083333333336),  # SW
    "533946112": (139.771875, 35.677083333333336),  # SE
    "533946113": (139.765625, 35.68125),            # NW (Tokyo Station)
    "533946114": (139.771875, 35.68125),            # NE
    "533945263": (139.703125, 35.68958333333333),   # Shinjuku
    "533944353": (139.565625, 35.697916666666664),  # Mitaka
    "533926523": (139.778125, 35.547916666666666),  # Haneda
    "533955372": (139.721875, 35.77708333333333),   # Akabane
}
```

  - `test_server_and_plugin_share_one_decoder`: the two files' bytes are equal.
  - `test_pinned_codes_decode_to_their_pflow_and_gufm_cells`: for each code, the `cell_bounds` centre equals `PINNED[code]` within `1e-9`, and the width and height equal `CELL_DEG[code_level(code)]` within `1e-12`.
  - `test_quadrants_tile_their_level3_cell`: the union of the bounds of `533946111`–`533946114` equals `cell_bounds("53394611")`; quadrant 1 shares the SW corner and quadrant 4 shares the NE corner.
  - `test_invalid_codes_have_no_level`: `code_level` is `None` for each of `"5339461"`, `"5339461130"`, `"533946110"`, `"533946115"`, `"53394811"` (second-order digit 8), `"29394611"`, `"53214611"`, `"53544611"`, `"533946113.0"`, `" 533946113"`, `""` and `533946113` (an int, not text). `cell_bounds("533946115")` raises `ValueError`.
  - `test_check_codes_counts_blanks_duplicates_and_bad`:

    ```python
    check_codes(["533946113", "", "  ", "533946113", "533946114", "x", "533946113.0"])
    == {"codes": ["533946113", "533946114"], "level": 4, "levels": {3: 0, 4: 2},
        "n_blank": 2, "n_duplicate": 1, "n_bad": 2, "bad": ["'x'", "'533946113.0'"]}
    ```

  - `test_check_codes_reports_mixed_levels`: `check_codes(["53394611", "533946113"])` gives `level is None` and `levels == {3: 1, 4: 1}`.

- [ ] **Step 2: Run** `uv run --no-sync pytest tests/test_jismesh.py -q`. Expected: FAIL (`ModuleNotFoundError: qgis_mcp_workflows.jismesh`).
- [ ] **Step 3: Implement** `jismesh.py` per Interfaces, then copy it byte-for-byte to the plugin.

  SW corner:
  - `lat = (p*40 + q*5 + r*0.5 [+ 0.25 if quadrant in (3, 4)]) / 60`;
  - `lon = 100 + u + (v*7.5 + w*0.75 [+ 0.375 if quadrant in (2, 4)]) / 60`;
  - where `p, u, q, v, r, w` are the digit pairs and singles of `spatial_bin.mesh_centroid`.

  The module docstring states that it is a twin like `grid.py`.
- [ ] **Step 4: Run** the same command. Expected: all pass.
- [ ] **Step 5: Commit**: `git add src/qgis_mcp_workflows/jismesh.py qgis_mcp_workflows_plugin/jismesh.py tests/test_jismesh.py`, then `git commit -m "feat: JIS X 0410 mesh decoder, server and plugin twins (TASK-26)"`.

### Task 2: `qgis_mesh_cells` tool

**Files:**
- Modify: `src/qgis_mcp_workflows/server.py`: add `MeshCellsResult` next to `GridResult` (about line 1492) and the tool after `qgis_make_grid`.
- Modify: `src/qgis_mcp_workflows/provenance.py`: add `"MeshCellsResult": lambda r: [r.output_path]` to `WRITTEN_BY_MODEL`.
- Modify: `qgis_mcp_workflows_plugin/plugin.py`: add `"mesh_cells": self.mesh_cells` to the command table next to `make_grid`, and the handler after `make_grid` (about line 5856).
- Modify: `CLAUDE.md` (counts become "36 workflow tools + 1 escape hatch" and "## MCP Tools (37 total as of v1.27"; add a tool row after `qgis_make_grid`), `README.md` (count "37 standalone — 36 workflow"; add a row), `docs/DESIGN.md` (§4 heading "36 workflow + 1 escape hatch", the line 15 count, and a "### JIS mesh cells (v1.27)" entry summarising the spec's `qgis_mesh_cells` section).
- Test: `tests/test_mesh_cells.py` (FakeExecutor) and `tests/test_mesh_cells_live.py` (headless; `headless` fixture and `_run` as in `tests/test_panels_live.py`).

**Interfaces:**
- Consumes: Task 1 `check_codes`, `cell_bounds`, `CELL_DEG`, `MESH_CRS`, `MAX_CELLS`.
- Produces:
  - `qgis_mesh_cells(value_csv: str, output_path: str, mesh_field: str = "mesh") -> MeshCellsResult`;
  - `MeshCellsResult(BaseModel)`, with fields `output_path: str`, `n_output: int`, `level: int`, `cell_size_deg: list[float]` (`[dlon, dlat]`), `extent: list[float]` (lon/lat of the union), `crs: str`, `id_field: str`, `n_blank: int`, `n_duplicate: int`;
  - the dispatch `"mesh_cells"`, with params `{"codes": list[str], "output_path": abs_out, "id_field": mesh_field}`;
  - the plugin reply `{"output_path", "n_output", "level", "extent", "crs"}`.

- [ ] **Step 1: Write the failing FakeExecutor tests**, using a CSV helper that writes a `mesh` column as text:
  - `test_dispatches_valid_unique_codes_and_reports_counts`: the codes are `533946113`, a blank, `533946113` again and `533946114`. The dispatch carries `codes == ["533946113", "533946114"]` and `id_field == "mesh"`. The result has `n_blank == 1`, `n_duplicate == 1`, `level == 4`, `cell_size_deg == [1/160, 1/240]`, `crs == "EPSG:6668"`, and `id_field == "mesh"`.
  - `test_bad_codes_are_refused_with_samples`: `533946113.0` gives `InvalidArgumentError` matching `"533946113.0".*text.*Next:`, and there is no dispatch.
  - `test_mixed_levels_are_refused_with_counts`: one 8-digit and two 9-digit codes give `InvalidArgumentError` matching `level 3: 1.*level 4: 2.*Next:`. The message is `value_csv mixes mesh levels (level 3: 1, level 4: 2); one file holds one level.`, and the hint is to split the CSV by code length.
  - `test_no_valid_code_and_missing_column_are_refused`: an all-blank column gives `InvalidArgumentError`, and `mesh_field="code"` gives `FieldNotFoundError`.
  - `test_output_must_be_gpkg_or_geojson_and_not_the_l3_asset`: `.shp` is refused, and so is `bundled_asset("assets", "zones_mesh_l3.gpkg")`.
  - `test_too_many_cells_are_refused`: monkeypatch `qgis_mcp_workflows.jismesh.MAX_CELLS` to 1, then two codes give `InvalidArgumentError` matching `MAX_CELLS|cells`.
  - `test_bom_header_reads_and_padded_codes_are_refused` (Review Focus 1): a header `\ufeffmesh` dispatches. A code `" 533946113"` is refused with `"' 533946113'"` in the message.
  - `test_mesh_cells_result_is_a_recorded_file`: `provenance.written_files(result) == [provenance.normalise(output_path)]` once the file exists.
- [ ] **Step 2: Write the failing live tests** (`pytestmark = requires_headless`):
  - `test_cells_are_written_as_exact_rectangles[.gpkg/.geojson]`: dispatch `mesh_cells` with `["533946113", "533946114"]`, then load the file with `_run`. Check that `featureCount == 2`, `crs().authid() == "EPSG:6668"`, the key values are the strings `{"533946113", "533946114"}`, `level == 4`, and that each feature's bounding box equals `cell_bounds(code)` within `1e-9`.
  - `test_cells_tool_end_to_end_through_mcp`: `server_on.mcp.call_tool("qgis_mesh_cells", {...})` writes a `.gpkg`. Its `.provenance.json` lists the input argument `value_csv`.
- [ ] **Step 3: Run** `uv run --no-sync pytest tests/test_mesh_cells.py tests/test_mesh_cells_live.py -q`. Expected: FAIL (import error, no tool).
- [ ] **Step 4: Implement:**
  - **Server:** read the CSV with `utf-8-sig`, like `_read_panel_columns`; a `UnicodeDecodeError` becomes an `InvalidArgumentError` with the re-save hint. Use `_geometry_output("qgis_mesh_cells", output_path)` and the same L3-asset refusal as `qgis_make_grid`. Read `jismesh.MAX_CELLS` at call time.
  - **Plugin:** a memory layer `Polygon?crs=EPSG:6668`, then `setCrs` to the same; fields `id_field` (`QVariant.String`) and `level` (`QVariant.Int`); one rectangle per code from `cell_bounds`; write with `self._write_features(mem, features, output_path)`. Return the extent of the written cells.
  - **Docs:** add the doc rows and counts listed under Files.
- [ ] **Step 5: Run** the Step 3 command plus `uv run --no-sync pytest tests/test_docs_consistency.py tests/test_provenance.py -q`. Expected: all pass.
- [ ] **Step 6: Commit**: `feat: qgis_mesh_cells writes JIS mesh cells from a code column (TASK-26)`.

### Task 3: Log colour scale in `qgis_compose_panels`

**Files:**
- Modify: `src/qgis_mcp_workflows/panels.py`
- Modify: `src/qgis_mcp_workflows/server.py`: `PanelGroup`, `PanelsResult` and `qgis_compose_panels` (about lines 680–700 and 4018–4151)
- Test: `tests/test_panels.py`, `tests/test_compose_panels.py`, `tests/test_panels_live.py`

**Interfaces:**
- Produces:
  - `group_scales(columns, rows, cols, share, vmin, cap_percentile, scale: str = "linear") -> list[GroupScale]`. Under `"log"`, the columns hold only positive values (the caller filters them), and `vmin` defaults to the group's smallest value instead of `min(0, …)`.
  - `split_positive(column: dict[str, float]) -> tuple[dict[str, float], int]`: the positive finite values, and how many were dropped.
  - `log_ticks(scale: GroupScale, n: int, spec: str) -> list[tuple[float, str]]`: positions 0..1 in log space and labels from real values.
  - `PanelGroup.scale: str = "linear"`.
  - `PanelsResult.log_dropped: list[int] = []`: values ≤ 0 or non-finite dropped per panel, row-major; empty under linear.
  - New tool argument `scale: Literal["linear", "log"] = "linear"`.
- `log_ticks` algorithm, decided here:
  - Let `lo, hi = log10(vmin), log10(vmax)`. A flat scale gives `[(0.0, format(vmin, spec))]`.
  - The decades are `d in range(ceil(lo), floor(hi)+1)`, at position `(d-lo)/(hi-lo)` with label `format(10**d, spec)`.
  - With fewer than 2 decades, use `n` log-spaced ticks instead: position `k/(n-1)`, value `10**(lo + k/(n-1)*(hi-lo))`.
  - When capped, drop any tick at a position above `0.92`, then append `(1.0, "≥ " + format(vmax, spec))`.

- [ ] **Step 1: Write the failing unit tests** in `tests/test_panels.py`:
  - `test_log_ticks_fall_on_decades`: `GroupScale(vmin=0.001, vmax=1.0, data_max=1.0, capped=False, panels=(0,))` with `n=5` and `".2g"` gives labels `["0.001", "0.01", "0.1", "1"]` at positions `[0, 1/3, 2/3, 1]` (within `1e-12`).
  - `test_log_ticks_fall_back_to_log_spacing_inside_one_decade`: vmin 2, vmax 8, `n=3` gives labels `["2", "4", "8"]`.
  - `test_log_ticks_mark_a_capped_top`: vmin 0.01, vmax 0.9, capped, `".2g"` gives `[(0.0, "0.01"), (≈0.5117, "0.1"), (1.0, "≥ 0.9")]`.
  - `test_log_ticks_flat_group_has_one_tick` (Review Focus 3): vmin = vmax = 0.5 gives `[(0.0, "0.5")]`.
  - `test_group_scales_log_starts_at_the_smallest_value`: columns `[[0.01, 0.1], [1.0]]`, 1 × 2, share `"row"`, `vmin=None`, cap 100, log gives vmin 0.01 and vmax 1.0. The same call under linear gives vmin 0.0.
  - `test_split_positive_drops_zero_negative_and_nonfinite`: `{"a": 0.0, "b": -1.0, "c": 2.0, "d": float("inf")}` gives `({"c": 2.0}, 3)`.
- [ ] **Step 2: Write the failing server tests** in `tests/test_compose_panels.py`. Reuse `_call` and `_plugin_result`, with a CSV whose columns hold positive values plus one `0`.
  - `test_log_scale_dispatches_log10_values_and_reports_real_units`:
    - the dispatched panel values equal `math.log10` of the CSV values (the `0` is absent);
    - group `vmin`/`vmax` are log10 values, and its ticks come from `log_ticks`;
    - in the result, `groups[0].scale == "log"`, `groups[0].vmin` is in real units, and `log_dropped` is `[1, 0, ...]` per panel.
  - `test_log_refuses_difference_columns_and_nonpositive_vmin`: `difference_columns=["d = a - b"]` with `scale="log"` gives `InvalidArgumentError` (`Next:`); `vmin=0` with log gives `InvalidArgumentError`. Neither dispatches `compose_panels`.
  - `test_log_refuses_a_group_with_no_positive_value`: a 2 × 1 grid with share `"row"` whose row 1 holds only zeros gives `InvalidArgumentError` matching `row 1.*no positive.*Next:`.
  - `test_a_panel_without_positive_values_renders_in_a_mixed_log_group` (Review Focus 2): a 1 × 2 grid, share `"row"`, panel 1 all zeros and panel 0 positive. It dispatches, with `log_dropped == [0, 2]`.
- [ ] **Step 3: Write the failing live test** in `tests/test_panels_live.py`:
  - `test_log_scale_puts_a_decade_midpoint_at_the_middle_colour`: `server_on.qgis_compose_panels` on the `zones` fixture with:
    - a CSV `zone_id,p0,p1` with rows `A,10,1` and `B,,100`;
    - a 1 × 2 grid, `share_scale="row"` (one group from 1 to 100), `scale="log"`;
    - `palettes=["Reds"]`, `extent=A_BBOX`, `dpi=72`.

    Panel 0's centre pixel (A = 10) must equal `_expected(headless, "Reds", 0.5)`.
- [ ] **Step 4: Run** `uv run --no-sync pytest tests/test_panels.py tests/test_compose_panels.py tests/test_panels_live.py -q`. Expected: the new tests FAIL.
- [ ] **Step 5: Implement.**
  - In `qgis_compose_panels`, after `_drop_keys_off_the_layer` and under log:
    1. apply `split_positive` per column, giving `log_dropped`;
    2. refuse a group with no positive value (`where` wording as in the existing `vmin` check);
    3. build scales in real units, then send `log10` values and bounds to the plugin.
  - Refuse log with `difference_columns`, and `vmin <= 0`, right after argument parsing.
- [ ] **Step 6: Run** the Step 4 command. Expected: all pass, and existing panel tests are unchanged.
- [ ] **Step 7: Commit**: `feat: log colour scale for qgis_compose_panels (TASK-26)`.

### Task 4: Boundary outlines (and borderless cells)

**Files:**
- Modify: `src/qgis_mcp_workflows/server.py`: `qgis_compose_panels` arguments and dispatch.
- Modify: `src/qgis_mcp_workflows/provenance.py`: add `"boundary_paths"` to `INPUT_LIST_ARGS`.
- Modify: `qgis_mcp_workflows_plugin/plugin.py`: the `compose_panels` signature (line 4515) gains `boundary_paths=None, boundary_width_mm=0.25, boundary_color="#333333"`, and the map item layers change at about line 4644.
- Test: `tests/test_compose_panels.py`, `tests/test_panels_live.py`, `tests/test_provenance.py`

**Interfaces:**
- Produces:
  - tool arguments `boundary_paths: list[str] | None = None`, `boundary_width_mm: float = 0.25` (ge 0, le 5) and `boundary_color: str = "#333333"`;
  - the dispatch includes those three keys only when `boundary_paths` is given;
  - the plugin reply gains `"n_boundaries": int` when boundaries were requested;
  - the server raises `PluginOutdatedError(_executor_transport_name())` when it asked for boundaries and the reply has no `n_boundaries`, as `extents_applied` is handled;
  - two plugin error prefixes:
    - `BOUNDARY_UNREADABLE: <path>` (the layer is not valid) maps to `LayerNotFoundError(<path>)`, as the spec says;
    - `BOUNDARY_LAYER:` (a point layer) maps to `InvalidArgumentError`, keeping the plugin's message.
- Drawing:
  - polygon layers use `QgsFillSymbol.createSimple({"style": "no", "outline_color": c, "outline_width": str(w), "outline_width_unit": "MM"})`;
  - line layers use `QgsLineSymbol.createSimple({"line_color": c, "line_width": str(w), "line_width_unit": "MM"})`;
  - an invalid layer raises `BOUNDARY_UNREADABLE: <path>`;
  - point layers raise `BOUNDARY_LAYER: <path> is a point layer; boundaries are lines or polygons. Next: pass a line or polygon file`;
  - map items get `setLayers([*boundary_layers, panel_layer])` (top first);
  - boundary layers are transient and removed in the existing `finally`;
  - the frame ignores them.

- [ ] **Step 1: Write the failing tests.**
  - FakeExecutor tests:
    - `test_boundaries_are_dispatched_and_echoed`: the dispatch carries the absolute `boundary_paths`, width and colour, and the result is accepted when the reply has `n_boundaries=1`.
    - `test_a_missing_boundary_file_is_refused_before_drawing`: `InputFileNotFoundError` naming `boundary_paths`, with no `compose_panels` call.
    - `test_an_old_plugin_that_ignores_boundaries_is_reported`: a reply without `n_boundaries` raises `PluginOutdatedError`.
  - `tests/test_provenance.py`: `"boundary_paths" in provenance.INPUT_LIST_ARGS`, and the existing drift guard passes with the new arguments.
  - Live tests, at `dpi=150`:
    - `test_boundary_outline_is_drawn_over_the_panel_without_moving_the_frame`: a boundary polygon file whose left edge runs along `x=139.05` (A's centre line) and which extends far beyond A, e.g. 139.05–141 × 34–36. Use `boundary_width_mm=1.0` and `extent=None`. The panel centre pixel must equal `#333333`. A pixel 25% in from the panel's left edge must equal A's fill, showing that the frame is still the zones drawn and not the large boundary.
    - `test_a_point_boundary_file_is_refused` (Review Focus 5): an `ExecutorError` matching `BOUNDARY_LAYER.*point.*Next:`.
    - `test_transparent_outline_leaves_cells_borderless`: frame `[138.95, 34.95, 139.15, 35.15]` with `outline_width_mm=1.0`. Sample the pixel 0.3 mm inside A's left edge. It must equal A's fill with `outline_color="transparent"`, and must not equal it with `outline_color="#000000"`. If the transparent case fails, map `"transparent"`/`"none"` to `"outline_style": "no"` in `_panel_layer` and keep the test.
- [ ] **Step 2: Run** `uv run --no-sync pytest tests/test_compose_panels.py tests/test_panels_live.py tests/test_provenance.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** per Interfaces. The server checks each boundary path with `_require_file("boundary_paths", p)` after `user_abs`.
- [ ] **Step 4: Run** the Step 2 command. Expected: all pass.
- [ ] **Step 5: Commit**: `feat: boundary outlines over every panel (TASK-26)`.

### Task 5: `map_crs` for `qgis_compose_panels`

**Files:**
- Modify: `src/qgis_mcp_workflows/server.py`: the argument, its normalisation, the echo check, and `PanelsResult.map_crs`.
- Modify: `qgis_mcp_workflows_plugin/plugin.py`: `compose_panels` gains `map_crs=None`; the frame code (about lines 4580–4607) and `m.setCrs` (line 4646) change.
- Test: `tests/test_compose_panels.py`, `tests/test_panels_live.py`

**Interfaces:**
- Produces:
  - the tool argument `map_crs: str | int | None = None`; the server normalises an int to `f"EPSG:{n}"`, strips text, and refuses an empty string;
  - the dispatch includes `"map_crs"` only when it is set;
  - the plugin builds `QgsCoordinateReferenceSystem(text)` with the `fromUserInput` fallback (as in `make_grid`); an invalid CRS raises `MAP_CRS: <text> is not a valid CRS. Next: pass an EPSG code such as EPSG:6677`, which the server maps to `InvalidArgumentError`;
  - the plugin reply gains `"map_crs": crs.authid() or crs.toWkt()`, and a missing echo after a request raises `PluginOutdatedError`;
  - `PanelsResult.map_crs: str | None = None`.
- Frame:
  - default: the union of drawn zones in the zones' CRS, transformed with `QgsCoordinateTransform(zones.crs(), crs, project).transformBoundingBox`, then padded 2% in `map_crs`;
  - `extent` and each `panel_extents` box: transformed the same way, unpadded;
  - every map item gets `setCrs(crs)`.

- [ ] **Step 1: Write the failing tests.**
  - FakeExecutor:
    - `test_map_crs_is_normalised_and_echoed`: `map_crs=6677` dispatches `"EPSG:6677"`, and the result has `map_crs == "EPSG:6677"` when the reply echoes it.
    - `test_an_old_plugin_that_ignores_map_crs_is_reported`: a reply without `map_crs` raises `PluginOutdatedError`.
    - `test_an_invalid_map_crs_keeps_its_hint`: a plugin `ExecutorError` containing `MAP_CRS:` raises `InvalidArgumentError` matching `EPSG:6677.*Next:`.
  - Live, with a GeoJSON zone that is exactly cell `533946113` (bounds from `jismesh.cell_bounds`), value 1, palette `Reds`, `outline_color="transparent"`, 1 × 1, `dpi=300`. Measure the width and height of the bounding box of non-white pixels inside the panel box with `_run`:
    - `test_map_crs_keeps_a_500m_cell_true_to_shape`: with `map_crs="EPSG:6677"` the ratio is `1.2235 ± 2%`, and without it `1.5 ± 2%`. Ground truth 2026-12-06: 565.78 m × 462.30 m, ratio 1.2238, by `pyproj.Geod(ellps="GRS80")`.
    - `test_extent_in_the_zones_crs_still_frames_the_zone_under_map_crs`: the `zones` fixture with `extent=A_BBOX` (degrees) and `map_crs="EPSG:6677"`. The centre pixel equals A's fill.
    - `test_panel_extents_are_transformed_under_map_crs` (Review Focus 4): 1 × 2 grid with `panel_extents=[A_BBOX, B_BBOX]` and `map_crs="EPSG:6677"`. Each panel's centre pixel equals its zone's fill. B_BBOX is `[139.5, 35.0, 139.6, 35.1]`.
- [ ] **Step 2: Run** `uv run --no-sync pytest tests/test_compose_panels.py tests/test_panels_live.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** per Interfaces. With `map_crs` unset, the frame code path is unchanged (the existing live tests prove it).
- [ ] **Step 4: Run** the Step 2 command. Expected: all pass.
- [ ] **Step 5: Commit**: `feat: map_crs draws panels in a chosen projection (TASK-26)`.

### Task 6: The figure end to end, docs and release

**Files:**
- Test: `tests/test_mesh_cells_live.py` (one more test)
- Modify:
  - `docs/DESIGN.md`: §4 panel section gains log, boundaries and `map_crs`; §7 gains a v1.27 milestone;
  - `CLAUDE.md`: the `qgis_compose_panels` row gains "v1.27: `scale="log"`, `boundary_paths`, `map_crs`"; version line `v1.27.0`;
  - `CHANGELOG.md`: v1.27.0;
  - `pyproject.toml`, `qgis_mcp_workflows_plugin/metadata.txt` (version and changelog line) and `uv.lock` (`1.27.0`);
  - `backlog/tasks/task-26 …` (ACs ticked, notes);
  - new `backlog/docs/doc-8 - handoff-2026-12-06-claude.md`.

**Interfaces:**
- Consumes: everything above.

- [ ] **Step 1: Write the end-to-end test** `test_sim_vs_gps_mesh_figure_through_mcp`:
  - **Input CSV.** About 20 level-4 codes around `53394611` with columns `mesh,sim_share_pct,gps_share_pct`. Some `gps_share_pct` cells are blank (masked) and one is `0`. Shares range from about 0.01 to 3.
  - **Mesh cells.** `server_on.mcp.call_tool("qgis_mesh_cells", ...)` writes `cells.gpkg`.
  - **Panels.** `qgis_compose_panels` with:
    - `zones_path=cells.gpkg`, `join_field="mesh"`, `value_fields=["sim_share_pct", "gps_share_pct"]`;
    - 1 × 2, `share_scale="row"`, `scale="log"`, `palettes=["viridis"]`, `tick_format=".2g"`, `colorbar_labels=["share (%)"]`;
    - `unmatched="nodata"`, `boundary_paths=[<repo>/assets/zones_tokyo23.gpkg]`, `outline_color="transparent"`;
    - `map_crs="EPSG:6677"`, `column_titles=["Simulated", "GPS"]`, `width_mm=88.9`, `height_mm=50`, output `.pdf`.
  - **Assertions:**
    - the PDF starts with `%PDF`;
    - the figure's sidecar lists the inputs `zones_path`, `value_csv` and `boundary_paths`;
    - the `zones_path` entry has a non-null `made_by`, which is the cells file's sidecar;
    - `qgis_export_session(output_py=…, figures=[pdf])` writes a script, which runs with `subprocess.run([sys.executable, script, "--out-dir", out], stdin=subprocess.DEVNULL)`, exits 0 and writes the replayed PDF. Compare existence and `%PDF`, not size: PDFs carry timestamps.
- [ ] **Step 2: Run** `uv run --no-sync pytest tests/test_mesh_cells_live.py -q -k sim_vs_gps`. Expected: PASS once Tasks 1–5 are in.
- [ ] **Step 3: Docs and release** as listed under Files. `tests/test_docs_consistency.py` must pass at 37 tools.
- [ ] **Step 4: Full checklist** (Global Constraints). Expected: only the known failures listed there. Render the figure once to PNG, look at it, and note the result in the handoff.
- [ ] **Step 5: Commit**: `docs: qgis_mesh_cells and panel log/boundaries/map_crs, release 1.27.0 (TASK-26)`.
- [ ] **Step 6: PR**:
  - Run the `verification-loop` skill.
  - Run fresh-context reviews: `code-reviewer`, `python-reviewer`, and `security-reviewer` (it reads user files and writes outputs).
  - Fix CRITICAL, HIGH and MEDIUM findings.
  - Run the cross-harness review with Codex: the diff is piped on stdin, per the memory note on cross-harness review on win.
  - Push with `git -C <worktree> push -u origin task/task-26-jis-mesh-cells`.
  - Open the PR with `gh pr create --repo wattwong103/qgis-mcp-north`, ending with the status line.

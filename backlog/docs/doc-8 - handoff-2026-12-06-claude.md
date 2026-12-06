---
id: doc-8
title: handoff-2026-12-06-claude
type: other
created_date: '2026-12-06 21:00'
---


## Goal
The mesh-grid feature, North's second choice after TASK-22 (2026-10-30 recon: the most common gap in GUFM and PFLOW). First target, chosen by North on 2026-11-17 to 2026-12-06: the BigData 2026 PFLOW validation figure. It shows simulated pickups vs GPS road-vehicle origins on 500 m JIS mesh cells, side by side, as shares on one log colour bar, with 23-ward outlines, drawn true to shape.

## Done
- **Design** approved by North (approach A: a new tool writes the grid as a file; log scale; boundary outlines; `map_crs`, option b), with a builder check. A plan of six tasks, built inline (North: Native).
- **TASK-26, branch `task/task-26-jis-mesh-cells`, v1.27.0:**
  - `jismesh.py` twin decoder: levels 3 and 4, integer half-cell steps, so neighbours share exact edges. It is pinned to PFLOW `spatial_bin` and GUFM `mobility.vocab` on 9 codes covering all quadrants.
  - `qgis_mesh_cells`: exact cells on EPSG:6668, key field = the code text.
  - `qgis_compose_panels` gains:
    - `scale="log"`, with decade ticks and `log_dropped`;
    - `boundary_paths`, outline layers, at most 8;
    - `map_crs`, accepting EPSG:n or ESRI:n only;
    - `outline_color="transparent"` now draws borderless cells without seams.
  - Tool count is 37.
- **Reviews:**
  - Fresh-context code, Python and security reviewers found no CRITICAL or HIGH. One fix pass covered six findings, each with a test that failed first.
  - Codex (codex-cli 0.172.0, read-only, bundle on stdin) returned REQUEST_CHANGES with one MEDIUM: a capped flat scale lost its `≥`. It was fixed, and a confirmation pass returned APPROVE.
- **Main on this PC (aa9d7b5):** 6 failures before any change, 1 known lock plus 5 Windows-only test bugs. A separate task chip was opened: "Fix Windows config.toml parsing and POSIX-only tests". It also covers a real issue: a `config.toml` that does not parse is ignored with only a log line, which can quietly turn `qgis_eval` back on.

## Evidence
- `uv run --no-sync pytest tests/ -q`: 1031 passed, 6 failed (exactly the 6 on main), 3 skipped.
- `uv tool run ruff@0.16.5 check src/ tests/`: clean. Floating ruff 0.17.x flags only the old `ledger.py:138` SIM102.
- The plugin parses with ast `feature_version=(3, 9)`. The twin files are byte-identical.
- Live checks:
  - a 500 m cell is drawn at 1.2235:1 under EPSG:6677 (ground 1.2238) against 1.5:1 in degrees;
  - on a 1 to 100 log scale, the value 10 takes the middle colour;
  - seams on an 8 × 8 projected block: worst channel error 71 unstroked, 3 now.
- Synthetic preview (2,382 cells over the 23 wards), not in git: `C:/Users/north/work/claude/2026-12-06-jis-mesh/preview2/fig.png`.

## Files changed
- New: `src/qgis_mcp_workflows/jismesh.py`, `qgis_mcp_workflows_plugin/jismesh.py`, `tests/test_jismesh.py`, `tests/test_mesh_cells.py`, `tests/test_mesh_cells_live.py`.
- Changed: `server.py`, `panels.py`, `provenance.py`, `plugin.py`, `compat.py`.
- Tests: `test_panels.py`, `test_compose_panels.py`, `test_panels_live.py`, `test_provenance.py`.
- Docs and release: DESIGN, CLAUDE.md, README, CHANGELOG, the version files (`uv.lock` had drifted to 1.25.0), the TASK-26 file, the spec and the plan.

## Verify next
- After the PR merges:
  - pull main;
  - the shared Dropbox `.venv` on this PC is empty; rebuild it only with `uv sync --frozen --offline --all-extras`, or keep working from a worktree venv;
  - reconnect the qgis-workflows MCP server;
  - restart QGIS Desktop so the plugin loads `mesh_cells` and the new `compose_panels` keys (old plugins raise `PluginOutdatedError`).
- QGIS 4 / PyQt6 was not run. `mesh_cells` uses `QVariant.String`/`Int` like `make_grid`, so the Mac's QGIS 4 should run `tests/test_mesh_cells_live.py` and `tests/test_panels_live.py`.
- Open one PDF made with `outline_color="transparent"` in Acrobat or Chrome: the seam fix was measured on PNG renders.

## Open questions
- The PFLOW follow-up needs North's go-ahead to write in PFLOW:
  - a script writing `mesh, sim_share_pct, gps_share_pct` from the same inputs as the paper's R² = 0.43. Confirm which GPS surface that R² used: `road_surface_mesh_hour.csv` or the taxi proxy;
  - then render `fig_gps_mesh.pdf` with `qgis_mesh_cells` and `qgis_compose_panels(scale="log", boundary_paths=[assets/zones_tokyo23.gpkg], map_crs="EPSG:6677", outline_color="transparent", width_mm=88.9)`.
- Musashino and Mitaka have no outline (option c, an MLIT N03 download, would need North's OK).
- The parked minor items are listed in the PR body and the TASK-26 notes.

## Owner next
- North: review and merge the PR; decide the PFLOW follow-up.
- Claude: the PFLOW script and render once approved, or a parked item.

Status: DONE_WITH_CONCERNS. QGIS 4 / PyQt6 was not run. The PDF seam check was done on PNG only. Six suite failures pre-exist on main on Windows, and they have their own task.

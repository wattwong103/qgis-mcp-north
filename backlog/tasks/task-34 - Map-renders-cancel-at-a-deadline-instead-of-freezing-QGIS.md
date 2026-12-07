---
id: TASK-34
title: Map renders cancel at a deadline instead of freezing QGIS
status: To Do
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - proposed
  - render
dependencies: []
priority: medium
ordinal: 34000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 5). Not started. North keeps or drops it. Pairs with TASK-33.

Ten handlers start a `QgsMapRendererParallelJob` and call `waitForFinished()` with no deadline
(`qgis_mcp_workflows_plugin/plugin.py`). In Desktop a heavy render freezes QGIS until it ends. The call sites:

| Line | Handler |
|---|---|
| 1148 | `render_map_base64` |
| 1222 | `render_layers_to_path` |
| 1502 | `render_wkt_features` |
| 2501 | `render_choropleth` |
| 2685 | `render_trajectory` |
| 3109 | `render_od_flows` |
| 3321 | `render_catchment` |
| 3488 | `render_diagram_map` |
| 3692 | `render_link_density` |
| 7117 | `batch_render` |

Mapsuke starts the job, arms a single-shot timer, and calls `cancelWithoutBlocking()` when it fires (Mapsuke
`core/runtime.py:162-318`). Its code is not copied.

Proposal:
- One helper waits for the job in a local event loop with a deadline. On expiry it cancels the job and raises a typed
  error that says what to reduce (layers, labels, size or dpi).
- The nested loop lets the plugin's 25 ms socket timer fire again. `process_server` needs a guard so a second command
  cannot start mid-render.
- Six `QgsLayoutExporter` exports have no cancel: 4352, 4738, 4858, 4952, 4978, 7099. For them, warn before export
  about the known hang (labels with horizontal placement on very large polygons). In headless, TASK-33 covers them.

Python 3.9-compatible; scoped enums through `compat.py`.

Files: `qgis_mcp_workflows_plugin/plugin.py` (10 call sites, the helper, the `process_server` guard),
`src/qgis_mcp_workflows/errors.py`, `src/qgis_mcp_workflows/server.py` (error mapping), a live test under
`requires_headless`, `docs/DESIGN.md`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 All ten map renders go through one helper with a deadline; on expiry the job is cancelled and a typed error with a `Next:` hint is raised
- [ ] #2 No command can start inside another command's render wait (test of the `process_server` guard)
- [ ] #3 A live test shows a render past a short deadline is cancelled and QGIS still answers `ping` afterwards
- [ ] #4 Layout exports keep working, and their limit is documented in `docs/DESIGN.md`
- [ ] #5 Checked once on QGIS Desktop in plugin transport, recorded in the PR
- [ ] #6 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

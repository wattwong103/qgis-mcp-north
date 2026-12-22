---
id: TASK-34
title: Map renders cancel at a deadline instead of freezing QGIS
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - render
dependencies: []
priority: medium
ordinal: 34000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 5). Kept by North on 2026-12-07 ("we can do all tasks and fold into one PR") and implemented in PR #58 (wattwong103/qgis-mcp-north). Pairs with TASK-33.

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
- [x] #1 All ten map renders go through one helper with a deadline; on expiry the job is cancelled and a typed error with a `Next:` hint is raised
- [ ] #2 No command can start inside another command's render wait (test of the `process_server` guard)
- [x] #3 A live test shows a render past a short deadline is cancelled and QGIS still answers `ping` afterwards
- [x] #4 Layout exports keep working, and their limit is documented in `docs/DESIGN.md`
- [ ] #5 Checked once on QGIS Desktop in plugin transport, recorded in the PR
- [x] #6 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on `chore/mapsuke-evaluation`, commit "feat: TASK-34 ...".
- Both executors send `deadline_s` in the request envelope: the call's seconds less 15 %, at least 2 s and at most
  10 s (`helpers.render_deadline`). Old plugins ignore the key, and new plugins without it wait as before.
- `_wait_for_render`: a local `QEventLoop` ended by `finished` or a single-shot `QTimer`. At the deadline it calls
  `job.cancel()` and raises an error starting "Render cancelled at its deadline". The server maps that text to
  `RenderTimeoutError`. All ten `waitForFinished()` sites use it.
- `batch_render` stops and lists the values it did not draw.
- #2 not ticked: no command starts inside a render's wait, as shown live
  (`tests/test_render_deadline_live.py`: a ping sent during the wait is answered after it). But that test also passed
  with the guard removed. Qt does not deliver the socket timer's event again while `process_server` is still
  running, so this task's premise was wrong on Qt 5. The guard and `execute_command`'s Busy refusal stay as a second
  line, with no test that tells them apart.
- #3: live on QGIS 3.34. Headless: cancelled at about 6 s of an 8 s call, with the same runner and the layer kept.
  Plugin transport: the real `QgisMCPServer` socket server in a QGIS Python with an event loop, cancelled at about
  4 s of a 6 s call; QGIS then answered with the layer kept. RED: without the helper the headless watchdog fired
  instead.
- #4: no warning is given before layout exports, since the large-polygon label hang was not reproduced. DESIGN.md
  says that exports cannot be cancelled.
- #5 not done: no QGIS Desktop was reachable.
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07. Closed on 2026-12-22 at North's request ("call it done") with AC #2, #5 not run; those checks moved to TASK-36.

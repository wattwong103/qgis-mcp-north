---
id: TASK-32
title: qgis_eval description lists the known crash and hang traps
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - eval
dependencies: []
priority: medium
ordinal: 32000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 3). Kept by North on 2026-12-07 ("we can do all tasks and fold into one PR") and implemented in PR #58 (wattwong103/qgis-mcp-north).

`qgis_eval`'s description (`src/qgis_mcp_workflows/server.py:4975-5003`) does not say which PyQGIS patterns crash
or freeze QGIS. In plugin transport, a crash takes North's Desktop session with it. Mapsuke's system prompt lists such
traps (Mapsuke `core/protocol.py:96-114`).

Add a short, paraphrased list (not Mapsuke's wording). Candidates:
- Hold a returned settings object in a variable before calling methods on it.
- Clone symbols from a renderer's ranges or categories held in a variable.
- Do not touch a renderer, symbol or layer after replacing or removing it.
- Run `import qgis._3d` before 3D canvas APIs.
- No event loops, dialogs, `sys.exit` or long loops: the plugin runs eval on the GUI thread.
- Before a layout export, set labels on very large polygons to over-point placement, or the export can hang.

Each note ships only after it is checked on QGIS 4.2.2 or against QGIS documentation. Mapsuke's pandas datetime note
stays out unless it reproduces on our bundles. Keep the addition short, since the description is sent in every
session.

Files: `src/qgis_mcp_workflows/server.py` (`qgis_eval` docstring), `docs/DESIGN.md` (§4 `qgis_eval`),
`tests/test_eval.py`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `qgis_eval`'s description lists the traps that were confirmed, in our own words, in at most about 100 extra words
- [x] #2 The PR records how each note was confirmed (a live run or a QGIS documentation reference)
- [x] #3 `docs/DESIGN.md` §4 matches the description
- [x] #4 A test fails if the notes are removed
- [x] #5 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on `chore/mapsuke-evaluation`, commit "docs: TASK-32 ...". 92 words added to the description.
Checked on QGIS 3.34.4 (Linux container), each in a throwaway subprocess, not on QGIS 4.2.2: the Mac was not reachable
from the cloud session. The runs are recorded in DESIGN.md §4 and in PR #58.
- Kept, reproduced:
  - `layer.renderer().ranges()[0].symbol().clone()` segfaulted 3 of 3; the ranges held in a variable survived 3 of 3.
  - `QgsPalLayerSettings().format().buffer()` used after the line crashed once, raised once and aborted on heap
    corruption once.
  - The old renderer after `setRenderer` read freed memory once without an error and raised `RuntimeError` twice.
  - `QEventLoop().exec_()` in eval ran until the call's deadline (TASK-33). In Desktop, eval runs on the GUI thread
    through the plugin's 25 ms QTimer.
- Left out, not reproduced:
  - A removed layer: it raises `RuntimeError` cleanly.
  - A widget in the offscreen runner: no crash.
  - `qgis._3d`, labels on large polygons, pandas datetimes: not tried.
- #4: `tests/test_eval.py::test_description_lists_the_confirmed_crash_traps` checks the description and DESIGN.md.
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07.

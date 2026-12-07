---
id: TASK-32
title: qgis_eval description lists the known crash and hang traps
status: To Do
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - proposed
  - eval
dependencies: []
priority: medium
ordinal: 32000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 3). Not started. North keeps or drops it.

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
- [ ] #1 `qgis_eval`'s description lists the traps that were confirmed, in our own words, in at most about 100 extra words
- [ ] #2 The PR records how each note was confirmed (a live run or a QGIS documentation reference)
- [ ] #3 `docs/DESIGN.md` §4 matches the description
- [ ] #4 A test fails if the notes are removed
- [ ] #5 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

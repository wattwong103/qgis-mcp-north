---
id: TASK-36
title: Check 1.28.0 on QGIS Desktop and Windows
status: To Do
assignee: []
created_date: '2026-12-22 00:00'
labels:
  - verification
dependencies: []
priority: medium
ordinal: 36000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-30 to TASK-35 shipped in 1.28.0 (PR #58). They were checked live on QGIS 3.34 in a Linux container: headless,
and the real plugin socket server in a QGIS Python with an event loop. The checks below need North's machines and were
not run. North closed the tasks on 2026-12-22 ("call it done"), so the checks live here.

Setup for the Desktop checks: run `python install.py`, restart QGIS, then click Run MCP.

Background: `backlog/docs/doc-10 - handoff-2026-12-07-claude-task-29.md` ("Verify next") and the notes in each task.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Desktop, plugin transport: `qgis_eval("import sys; sys.exit(1)")` returns `executed: false` and QGIS stays open (TASK-30 #3)
- [ ] #2 Desktop: a slow render is cancelled before the socket timeout and QGIS stays responsive. An example is about 60k labelled points with "show all labels" at 2500 px (TASK-34 #5)
- [ ] #3 Desktop: `qgis_project_inspect()` returns `canvas` with the map view's extent, scale and CRS (TASK-35 #3)
- [x] #4 Windows: `uv run --no-sync pytest tests/test_headless_deadline.py` passes, which runs the `taskkill /T` path (TASK-33 #4). ws, 2026-12-29, v1.30.0: 27 passed, 0 skipped (TASK-37 PR)
- [ ] #5 North decides whether to keep `qgis_project_inspect` as its own tool (TASK-35 #1) and whether to keep the `process_server` guard, which no test tells apart on Qt 5 (TASK-34 #2)
<!-- AC:END -->

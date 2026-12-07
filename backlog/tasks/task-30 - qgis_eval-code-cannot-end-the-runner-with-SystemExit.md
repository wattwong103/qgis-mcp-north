---
id: TASK-30
title: qgis_eval code cannot end the runner with SystemExit
status: To Do
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - proposed
  - eval
dependencies: []
priority: medium
ordinal: 30000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 1). Not started. North keeps or drops it.

`execute_code` catches `Exception` only (`qgis_mcp_workflows_plugin/plugin.py:623`). So do `execute_command`
(`plugin.py:426`, `435`) and the headless loop (`src/qgis_mcp_workflows/executors/headless_runner.py:207`).

What `sys.exit()`, `raise SystemExit` or `KeyboardInterrupt` in eval code does, traced in code but not run:
- In headless, it reaches the runner's `finally: qgs.exitQgis()` and ends the process. The call fails with "runner
  closed stdout", and the next call starts a fresh runner without the loaded project.
- In plugin transport, it escapes the 25 ms timer slot. What QGIS Desktop then does is unchecked.

Mapsuke catches `BaseException` around its `exec` for this reason. Its source is not copied.

Files: `qgis_mcp_workflows_plugin/plugin.py` (`execute_code`; must stay Python 3.9-compatible), `tests/` (a check
that runs without QGIS, plus a live test under `requires_headless`).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A `qgis_eval` whose code calls `sys.exit()` or raises `SystemExit` or `KeyboardInterrupt` returns `executed: false` with the traceback, and the next call reuses the same runner and project (headless, live test)
- [ ] #2 A test that runs without QGIS fails if `execute_code` goes back to catching only `Exception`
- [ ] #3 The plugin-transport behaviour is checked once on QGIS Desktop and recorded in the PR
- [ ] #4 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

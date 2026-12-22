---
id: TASK-30
title: qgis_eval code cannot end the runner with SystemExit
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - eval
dependencies: []
priority: medium
ordinal: 30000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 1). Kept by North on 2026-12-07 ("we can do all tasks and fold into one PR") and implemented in PR #58 (wattwong103/qgis-mcp-north).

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
- [x] #1 A `qgis_eval` whose code calls `sys.exit()` or raises `SystemExit` or `KeyboardInterrupt` returns `executed: false` with the traceback, and the next call reuses the same runner and project (headless, live test)
- [x] #2 A test that runs without QGIS fails if `execute_code` goes back to catching only `Exception`
- [ ] #3 The plugin-transport behaviour is checked once on QGIS Desktop and recorded in the PR
- [x] #4 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on `chore/mapsuke-evaluation`, commit "fix: TASK-30 ...".
- `qgis_mcp_workflows_plugin/plugin.py` `execute_code` catches `BaseException`; the error text names `SystemExit` or
  `KeyboardInterrupt`.
- #1: `tests/test_headless_executor.py::test_eval_sys_exit_keeps_the_runner` (live, QGIS 3.34.4 in a Linux container):
  `sys.exit(3)` and `raise KeyboardInterrupt` return `executed: false`, and the project title set before survives on
  the same runner pid. Against the old plugin the runner closed stdout.
- #2: `tests/test_eval.py::test_execute_code_catches_base_exception` parses `plugin.py`; RED without the fix.
- #3 not done: no QGIS Desktop was reachable from the cloud session. With the fix the exception no longer reaches the
  plugin's QTimer slot, but what an uncaught `SystemExit` did there before is still unverified.
- #4: full suite and ruff clean (see PR #58).
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07. Closed on 2026-12-22 at North's request ("call it done") with AC #3 not run; those checks moved to TASK-36.

---
id: TASK-33
title: Headless calls end at their deadline
status: To Do
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - proposed
  - runtime
dependencies: []
priority: high
ordinal: 33000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 4). Not started. North keeps or drops it.

`HeadlessExecutor.dispatch` accepts `timeout` and ignores it (`src/qgis_mcp_workflows/executors/headless.py:289-300`;
the comment at `360-362` says so). It holds its lock while it waits for the runner. So a render that never ends blocks
that call and every later tool call, for good. The plugin transport already gives up on the client side
(`src/qgis_mcp_workflows/client.py:96-107`).

This is not a Mapsuke feature. It is the cheap half of TASK-34, found while checking Mapsuke's render timeout.

Proposal:
- When the deadline passes, stop the runner.
- Raise a typed error that says the loaded project is gone and gives the `Next:` step.
- Start a fresh runner on the next call.

The pipe read must work on Windows too, where `select` does not work on pipes, for example a reader thread. Check the
timeout each tool passes; `qgis_eval` passes 300 s.

Files: `src/qgis_mcp_workflows/executors/headless.py`, `src/qgis_mcp_workflows/errors.py` (new error ending in
`Next:`), `tests/test_headless_executor.py` (a fake runner that sleeps), `docs/DESIGN.md` (error model), `CLAUDE.md`
(subprocess lifecycle).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A headless call that outlives its `timeout` raises a typed error within a few seconds of the deadline, naming the command and the lost project state, with a `Next:` hint
- [ ] #2 The hung runner is stopped, no process is left behind, and the next call starts a fresh runner
- [ ] #3 Other calls are not blocked past the deadline
- [ ] #4 Tests use a fake runner, so they run without QGIS, on Linux and Windows
- [ ] #5 `docs/DESIGN.md` and `CLAUDE.md` describe the deadline
- [ ] #6 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

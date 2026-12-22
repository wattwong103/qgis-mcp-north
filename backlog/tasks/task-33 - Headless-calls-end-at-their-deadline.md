---
id: TASK-33
title: Headless calls end at their deadline
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - runtime
dependencies: []
priority: high
ordinal: 33000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 4). Kept by North on 2026-12-07 ("we can do all tasks and fold into one PR") and implemented in PR #58 (wattwong103/qgis-mcp-north).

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
- [x] #1 A headless call that outlives its `timeout` raises a typed error within a few seconds of the deadline, naming the command and the lost project state, with a `Next:` hint
- [x] #2 The hung runner is stopped, no process is left behind, and the next call starts a fresh runner
- [x] #3 Other calls are not blocked past the deadline
- [ ] #4 Tests use a fake runner, so they run without QGIS, on Linux and Windows
- [x] #5 `docs/DESIGN.md` and `CLAUDE.md` describe the deadline
- [x] #6 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on `chore/mapsuke-evaluation`, commit "fix: TASK-33 ...".
- A `threading.Timer` watchdog kills the runner's process tree at the call's timeout. On Windows that is
  `taskkill /F /T`, since the `.bat` launcher makes the Python a grandchild. Elsewhere it is `killpg`, as the runner
  now starts in its own session. The blocked pipe read then sees end of file, so there is no `select`; it works on
  Windows pipes.
- `HeadlessTimeoutError` names the command and the lost project and ends with `Next:`. The next call spawns a fresh
  runner.
- The request write is inside the deadline too. Spawning has its own deadline of 120 s for "ready".
- `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT`: at least N seconds; `0` or `off` for none; any other value is refused.
- `qgis_render_from_duckdb` passed no timeout and got 30 s; it now gets 120 s.
- #4 not ticked: the tests (`tests/test_headless_deadline.py`, a stdlib fake runner) need no QGIS and are written for
  Windows, but they ran on Linux only. The `taskkill` path has not run.
- RED check: with the group kill disabled, the grandchild case hung past 40 s. With it, the case ends in about
  2 s.
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07. Closed on 2026-12-22 at North's request ("call it done") with AC #4 not run; those checks moved to TASK-36.

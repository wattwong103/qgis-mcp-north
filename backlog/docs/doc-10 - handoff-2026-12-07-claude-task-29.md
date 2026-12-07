---
id: doc-10
title: handoff-2026-12-07-claude-task-29
type: other
created_date: '2026-12-07 06:40'
---


## Goal
North asked for a read-only review of the Mapsuke 1.6.2 QGIS plugin against this repo. The review covers:
- what each does that the other does not;
- ideas worth borrowing, ranked by value for the effort;
- the risks of installing it.

Deliverables:
- `docs/mapsuke-evaluation.md`;
- TASK-29 and this handoff;
- one proposed task per idea.

Mapsuke's code was never to be imported or run. North then chose not to install it, and asked for all six tasks to be
done in the same PR ("we can do all tasks and fold into one PR").

## Done
- **Where it ran.** A cloud session (Linux, Python 3.12). The local extracted folder, the worktree and the earlier
  draft were not reachable. The release zip came from GitHub release `v1.6.2`; its sha256 matches the brief. It was
  read with file tools only.
- **The evaluation.** Every lead was confirmed (see the note). North's decisions and the corrections that came from
  running the ideas are in its new section, "Decisions and outcome".
- **The six tasks**, implemented and released as 1.28.0:
  - TASK-30: `execute_code` catches `BaseException`, so `sys.exit()` in eval no longer ends the runner.
  - TASK-31: scaled previews above 1.5 MB, with a note. Pillow stays optional.
  - TASK-32: crash traps in `qgis_eval`'s description, each reproduced on QGIS 3.34.
  - TASK-33: a headless watchdog stops the runner's process tree at the deadline, and
    `QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT` adjusts it.
  - TASK-34: map renders cancel at a `deadline_s` sent by the server, then raise `RenderTimeoutError`; QGIS keeps
    its project.
  - TASK-35: a new tool, `qgis_project_inspect` (38 tools).
- **Live QGIS in the container.** PyQGIS 3.34.4 was installed from apt, and the live tests ran with
  `QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER` pointing at the system Python 3.12. The default `python3` (3.13) has no PyQGIS.
- **Verification:**
  - Live: `uv run --no-sync pytest tests/ -q` gave 1134 passed, 7 skipped, 19 deselected.
  - Without QGIS: 1032 passed, 109 skipped, 19 deselected.
  - `uv tool run ruff check src/ tests/` found nothing. The plugin has the same ruff findings as `main` at
    `--target-version py39`.

## Files changed
- Docs: `docs/mapsuke-evaluation.md`, `docs/DESIGN.md`, `CLAUDE.md`, `README.md`, `CHANGELOG.md`.
- Backlog: TASK-29 to TASK-35 and this doc.
- Code: `qgis_mcp_workflows_plugin/plugin.py`, `src/qgis_mcp_workflows/{errors,helpers,client,server,compound}.py`,
  and `src/qgis_mcp_workflows/executors/{headless,plugin}.py`.
- Tests: `tests/test_headless_deadline.py`, `tests/test_render_deadline_live.py` and `tests/test_project_inspect.py`
  are new; `tests/test_preview.py`, `tests/test_eval.py`, `tests/test_headless_executor.py` and
  `tests/test_tool_errors.py` changed.
- Release: `pyproject.toml`, `qgis_mcp_workflows_plugin/metadata.txt` and `uv.lock` are at 1.28.0.

## Verify next
1. QGIS Desktop in plugin transport, after `python install.py` and a QGIS restart:
   - `qgis_eval("import sys; sys.exit(1)")` returns `executed: false` and QGIS stays open (TASK-30 #3).
   - A slow render is cancelled before the socket timeout, and QGIS stays responsive (TASK-34 #5). Example: about
     60k labelled points with "show all labels" at 2500 px.
   - `qgis_project_inspect()` returns `canvas` (TASK-35 #3).
2. Windows: `uv run --no-sync pytest tests/test_headless_deadline.py` exercises the `taskkill` path (TASK-33 #4).
3. TASK-35 #1: keep the new tool, or fold it into a wider `qgis_project_load`.

## Open questions
- TASK-34's guard: Qt 5 already stops the socket timer from re-entering `process_server`, so no test tells the guard
  apart. Keep it as a second line (the current choice), or drop it?
- `backlog/docs/` has two files with id `doc-8`. Left as is. Renumber one?
- The repo's `.githooks` are not enabled in the cloud clone. The branch is not `main`, so they would have passed.
- The PR passes the 15-file guideline, at North's request.

## Who owns next
North: review and merge PR #58, and run the Desktop and Windows checks above.

Status: DONE (awaiting North's review). Live QGIS 3.34 checks passed in the container. QGIS Desktop and Windows were not
checked.

---
id: doc-9
title: handoff-2026-12-07-claude-task-28
type: other
created_date: '2026-12-07 00:40'
---


## Goal
North asked why the qgis MCP could not connect on win. Two causes, one after the other:
- Until 2026-12-06 14:07: a stale local-scope `~/.claude.json` entry (`uv run --no-sync`, empty `.venv`), removed by an earlier session.
- After that: the tracked `.mcp.json` (`uv run --isolated`, TASK-25) died inside uv. Every killed MCP session had leaked one throwaway env into `%LOCALAPPDATA%\uv\cache\builds-v0\.tmp*`, and `referencing/py.typed` in the cache reached 1024 links, the NTFS limit.

TASK-28 stops the leak.

## Done
- Diagnosis from the app's MCP log (`%LOCALAPPDATA%\claude-cli-nodejs\Cache\H--Dropbox-qgis-mcp-north\mcp-logs-qgis-workflows\*.jsonl`): uv stderr `Failed to install: referencing-0.37.0 ... more links on a file than the file system supports`. 862 `.tmp*` envs, 494 with `qgis_mcp_workflows`, the oldest 2026-06-11.
- Cleanup (North's OK; North ran it in PowerShell, about 25 min): every `builds-v0\.tmp*` older than a day was deleted. The link count fell to 473. The rest are held by something not identified (`fsutil hardlink list` returns error 50 on this drive).
- Machine step on win (North chose this from 3 options, 2026-12-06): `Set-Content -LiteralPath <repo>\.venv -Stream com.dropbox.ignored -Value 1`, read back as 1. Then `uv sync --frozen --offline --all-extras` rebuilt `.venv` locally: 72 packages, copied rather than linked, since H: and the uv cache on C: are different volumes. North confirmed the shared ignore list (`**/.venv`) is applied on win, ws and the Mac.
- Branch `task/task-28-mcp-json-machine-local-venv` (in the Dropbox checkout, 5 commits on f13a7fe):
  - test first (1ea0c58, RED);
  - drop `--isolated` from `.mcp.json` and update CLAUDE.md (66a2928, GREEN);
  - tick the criteria (1d93cdd);
  - review round (1ece228);
  - this handoff.
- Verification: full suite 1082 passed, 2 failed (both already on main: the AGENTS.md count, the WinError 32 lock); ruff has 1 finding, already on main (ledger.py:138). Live kill probe: initialize 7.9 s, 37 tools, no `.tmp*` env and no orphan after the kill.
- Review: fresh-context code-reviewer APPROVE. 3 MEDIUM doc gaps fixed (bootstrap a cold `.venv` in a terminal, `--offline` only with a warm cache, a running server locks `.venv` on Windows). 2 LOW fixed (TASK-25 marked superseded, clearer counts).
- Memory notes: `uv-isolated-hardlink-cap.md` (cause, cleanup, evidence).

## Files changed
`.mcp.json`, `tests/test_install.py`, `CLAUDE.md`, `CHANGELOG.md`, `backlog/tasks/task-28 …`, `backlog/tasks/task-25 …` (superseded note), this doc.

## Verify next
1. ws and the Mac: their `.venv` is gone after the flag. Run `uv sync --frozen --all-extras` in the repo, then open a Claude session there and run `qgis_ping`.
2. gufm: its `.mcp.json` still runs `uv run --isolated --directory ../qgis-mcp-north` and still leaks. Dropping `--isolated` there (a gufm task) makes it reuse this repo's machine-local `.venv`.
3. Now and then on win: `find "$(uv cache dir)/builds-v0" -maxdepth 1 -name '.tmp*' | wc -l` should stay near zero once gufm is fixed.

## Open questions
- What still holds the 473 links to `referencing/py.typed` on win? There is about 550 links of headroom.
- The user-scope entry (`M:\ai-mcp\…\envs\qgis`, editable install whose metadata still says 1.6.0) still exists. It is shadowed by `.mcp.json` in this folder, but it is what sessions elsewhere get. Keep or remove it? That is North's call.

## Who owns next
North: review and merge the PR, and run step 1 on ws and the Mac. The gufm change goes to a gufm session.

Status: DONE_WITH_CONCERNS (ws and the Mac not verified; gufm still leaks; the locked-`.venv` limit is documented, not fixed).

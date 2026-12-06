---
id: TASK-25
title: Project .mcp.json runs uv --isolated so it never rebuilds the synced .venv
status: In Progress
assignee: []
created_date: '2026-12-01 03:30'
labels:
  - runtime
dependencies: []
priority: medium
ordinal: 25000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found 2026-12-01 on ws (D:\Dropbox). The repo, `.venv` included, is Dropbox-synced. The tracked `.mcp.json` launched
`uv run qgis-mcp-workflows-server`. `uv run` syncs the project `.venv`, so a Claude session in this repo on one machine
rebuilds the `.venv` another machine made. The rebuilt venv then syncs back over it. On ws the synced `.venv` was made on
AnakinPC (`pyvenv.cfg` home under `C:\Users\north`, uv 0.10.6). gufm's entry for the same server already uses
`uv run --isolated --frozen --directory ../qgis-mcp-north`, and it connects on ws without touching `.venv`.

Superseded 2026-12-06 by TASK-28 for the launch command: `--isolated` leaked one env per killed session into uv's cache
until a cached file hit NTFS's hard-link limit. `.venv` is now Dropbox-ignored and `.mcp.json` runs plain `uv run --frozen`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Tracked `.mcp.json` runs `uv run --isolated --frozen` with the `install.py` pipeline extras and no machine-specific path
- [x] #2 A test fails if `.mcp.json` drops `--isolated`/`--frozen`, loses an extra, or gains an absolute path or env value
- [x] #3 The server completes the MCP handshake and lists its tools from the new command; `.venv` is not created or modified
- [x] #4 The test suite no longer changes the repo's own `.venv` or `uv.lock` (`test_unknown_client_exits` ran a real `uv sync`)
- [x] #5 Checklist: no new pytest failure and no new ruff finding (the failures and the finding already on `main` are listed in the PR)
<!-- AC:END -->

---
id: TASK-28
title: Project .mcp.json runs on the machine-local .venv, not uv --isolated
status: In Progress
assignee: []
created_date: '2026-12-06 23:56'
labels:
  - runtime
dependencies: []
priority: high
ordinal: 28000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found 2026-12-06 on win. Since TASK-25 the tracked `.mcp.json` ran `uv run --isolated --frozen`. Each
`--isolated` launch builds a throwaway environment in `%LOCALAPPDATA%\uv\cache\builds-v0\.tmpXXXX` by hard-linking
the cache's package files. uv deletes it only on a clean exit. An MCP client ends the server by killing it, so every
session leaked one environment: 862 since June (494 of them this server's, from this repo and gufm's entry).
`referencing/py.typed` in the cache reached 1024 links, the NTFS limit, and every launch then died in uv with
"Failed to install: referencing ... more links on a file than the file system supports". Claude showed only
"Connection closed". Clearing the leftovers fixed it for now, and a stdio handshake with the same command passed
(initialize 18.9 s, 37 tools; closing stdin made uv delete its env).

TASK-25 chose `--isolated` because the repo's `.venv` was Dropbox-synced, so one machine's `uv run` rebuilt the venv
another machine had made. The workspace Dropbox ignore list has had `**/.venv` since 2026-12-01 and is applied on
win, ws and the Mac (North, 2026-12-06), but it only covers new folders. This `.venv` predates it and still synced.
North chose (2026-12-06) to flag it Dropbox-ignored once, so each machine keeps its own `.venv`, and to drop
`--isolated`. Supersedes TASK-25's launch command; TASK-25's other fix (the test that ran a real `uv sync`) stays.

Known limits (from review, documented in CLAUDE.md): on Windows a running server locks its files in `.venv`, so a
session started after a version bump or `uv.lock` change can fail its sync until the other sessions close; and a cold
`.venv` build can outlast the 30 s connect window, so a new machine builds it in a terminal first. Out of scope:
gufm's `.mcp.json` still launches this server with `uv run --isolated` and still leaks into the same uv cache; that
fix belongs in the gufm repo.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Tracked `.mcp.json` runs `uv run --frozen` with the `install.py` pipeline extras, without `--isolated` or `--no-sync`, and with no machine-specific path or env value
- [x] #2 A test fails if `.mcp.json` regains `--isolated`, drops `--frozen`, loses an extra, or gains an absolute path or env value
- [x] #3 The repo's `.venv` carries the `com.dropbox.ignored` flag on win (machine step, recorded in the PR and handoff)
- [x] #4 The server completes the MCP handshake from the new command, and no `builds-v0/.tmp*` environment is left after it is killed
- [x] #5 CLAUDE.md describes the new launch and why `--isolated` was dropped
- [x] #6 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

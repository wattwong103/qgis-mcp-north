---
id: doc-11
title: handoff-2026-12-29-claude-task-37
type: other
created_date: '2026-12-29 23:59'
---


## Goal
TASK-37: make the test suite pass on a Windows host without symlink privilege (ws: no Developer Mode, not
admin), where `tests/test_install.py` gave 8 failed / 43 passed at v1.30.0.

## Done
- `tests/test_install.py`:
  - `_dir_link` sets up a link before the call: a symlink, or on Windows after WinError 1314 a real junction via
    `_winapi.CreateJunction`.
  - The QGIS4 tests keep the host's own platform layout on Windows (`_LINK_PLATFORM`, `_qgis_root`), so a refused
    symlink takes the real junction fallback instead of the POSIX branch.
  - `test_windows_symlink_denial_uses_a_junction` calls the real `_set_junction_reparse` on Windows and accepts a
    junction (`os.path.isjunction`).
  - The readlink check drops the `\\?\` prefix, and the `uv` lookup test plants `uv.exe` on Windows.
- `tests/test_macos_support.py::test_user_applications_path_with_spaces_and_unicode` sets `USERPROFILE` as well as
  `HOME` and compares normalised paths.
- TASK-36 #4 ticked: `tests/test_headless_deadline.py` 27 passed on ws.
- `install.py` and `src/` are unchanged.

## Changed files
`tests/test_install.py`, `tests/test_macos_support.py`, `backlog/tasks/task-37 …`, `backlog/tasks/task-36 …` (#4),
this doc.

## Verify next
- macOS: `uv run --no-sync pytest tests/test_install.py tests/test_macos_support.py -q` (not run; Linux was run in
  WSL with Python 3.14 and matched `main`).

## Open questions
- 3 `tests/test_user_config.py` tests still skip on Windows without symlink privilege. They test file symlinks
  (dangling, loop, link to a good file), which a junction cannot stand in for. Left as skips.

## Who owns next
North: review and merge the PR.

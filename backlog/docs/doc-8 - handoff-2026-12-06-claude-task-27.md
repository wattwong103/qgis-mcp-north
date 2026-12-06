---
id: doc-8
title: handoff-2026-12-06-claude-task-27
type: other
created_date: '2026-12-06 21:00'
---


## Goal
TASK-27. The suite on main (aa9d7b5) on win: 938 passed, 6 failed. Five were new. Three had POSIX-only path asserts and two wrote `recipe_dir = "C:\..."` into TOML. Behind the two was a security bug: `load_user_config()` dropped a config.toml that did not parse, so `allow_python_eval = false` was lost and `qgis_eval` ran again.

## Done
- Branch `task/task-27-config-parse-fail-closed`, worktree `C:/Users/north/work/worktrees/qgis-mcp-north-task-27` (venv from `uv sync --frozen --offline --all-extras`), 4 commits on aa9d7b5: fix plus docs (d641a9c), review round (46bc550), confirmation round (52edd18), handoff.
- Policy (North chose from options, 2026-12-06):
  - The eval gate fails closed. It refuses eval when config.toml exists but cannot be used.
  - It also refuses when `allow_python_eval` is not a boolean, when the key sits in a `[table]`, or when the env var holds a value other than `1`/`0`.
  - Only `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1` re-enables eval.
  - Transport, host, port and `recipe_dir` still fall back to defaults.
- Code (`server.py`):
  - `_read_user_config` → `(data, ConfigProblem | None)`. Only nothing at the path counts as "no file". Directories, dangling or looping links, unreadable files, files over 1 MiB, non-UTF-8 files, `TOMLDecodeError`, `ValueError` and `RecursionError` are all problems. A UTF-8 BOM is accepted.
  - `python_eval_refusal` → `(reason, fix)` is the one gate.
  - `recipe_directory` → `(dir, off_reason)`.
  - `_nested_key_table` searches iteratively.
  - `qgis_diagnose` gains a `config_file` check.
  - `PythonEvalDisabledError(reason, fix)`: the no-argument message is unchanged.
  - `recipes.resolve(..., directory_off_reason=)`.
- Tests:
  - OS-neutral path asserts.
  - `_write_recipe_dir` writes a TOML literal string.
  - New `tests/test_user_config.py`. Backslashes are spelled with `chr(92)`; symlink tests skip where symlinks cannot be made.
  - The env test in `test_expression.py` now pins "unknown value refuses".
- Docs: DESIGN §2 ("Writing config.toml", "Python eval", "Named recipes") and §4 (diagnose, eval); CLAUDE.md env row, diagnose row and a config.toml bullet; README; CHANGELOG `Unreleased`.
- Reviews:
  - security-reviewer (fresh context): no CRITICAL or HIGH; 2 MEDIUM, 3 LOW.
  - Codex (gpt-6.1-sol, diff on stdin): REQUEST_CHANGES with 1 HIGH (directory or dangling link read as "missing") and 1 MEDIUM (`ValueError`/`RecursionError`).
  - All fixed test-first in the review round. The two security MEDIUMs changed documented behaviour, so North chose those.
  - Codex confirmation round on the fix delta: it confirmed the round-1 fixes and found one new MEDIUM. `_short_repr` called `repr()` on a 3000-deep table and raised `RecursionError`.
  - Fixed in 52edd18: tables and arrays are named, never printed. While fixing it I found the same class at startup and fixed it too: `str()`/`int()` on the file's `transport`/`host`/`port` could crash `main()`. File values are now type-checked; env values stay strict.
  - 52edd18 has had no third Codex pass. Its 8 tests were written red first.

## Evidence
- RED first:
  - 13 new tests failed on the unchanged source, including the uncaught `UnicodeDecodeError` for UTF-16.
  - Review round: 8 failed, then 10 more for the env and nested-key cases.
  - Confirmation round: 8 failed.
- Final run, `uv run --no-sync pytest tests/ -q`: 988 passed, 3 skipped, 1 failed. The failure is the known WinError 32 lock in `test_headless_executor.py::test_add_vector_layer_returns_layer_id`, the same on main.
- `uv tool run ruff@0.16.5 check src/ tests/`: clean.
- The plugin is untouched; all 11 files parse at `feature_version=(3, 9)`.
- Review artefacts: `C:/Users/north/work/claude/2026-12-06-task-27-review/` (bundles, verdicts, PR body).

## Files changed
`src/qgis_mcp_workflows/{server,errors,recipes}.py`, `tests/{test_user_config,test_expression,test_recipes}.py`, `docs/DESIGN.md`, `CLAUDE.md`, `README.md`, `CHANGELOG.md`, `backlog/tasks/task-27 - ...md`, this doc.

## Verify next
- On the Mac: `uv run --no-sync pytest tests/test_user_config.py tests/test_recipes.py tests/test_expression.py -q`. The symlink tests run there; the assertions are OS-neutral.
- Live check: write a backslash `recipe_dir` into the real config.toml, restart the server, call `qgis_diagnose` (expect `config_file` error, `degraded`) and `qgis_eval` (expect the refusal).

## Open questions
- Version, decided (North, 2026-12-06): no bump in this PR. TASK-27 ships with TASK-26's release. Whoever cuts that release moves the CHANGELOG `Unreleased` entry under the new version heading and bumps `pyproject.toml` and `metadata.txt` together.
- doc and task numbering: if TASK-26 also writes `doc-8`, whichever PR merges second renumbers its doc.
- Out of scope, from the security review: the QGIS plugin's TCP port 9877 accepts `execute_code` from any local process, so `allow_python_eval` never guarded that route. It may deserve a line in DESIGN.md or a task. `resolve_endpoint`'s `int(port)` still raises on a non-numeric `port`.

## Who owns next
North: review and merge the PR.

**Status: DONE_WITH_CONCERNS**
- LOW: no third Codex pass on 52edd18.
- LOW: not run on macOS.
- Info: no version bump here, by decision; it ships with TASK-26's release.

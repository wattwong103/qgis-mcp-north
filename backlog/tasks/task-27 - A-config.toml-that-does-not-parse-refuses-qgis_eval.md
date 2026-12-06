---
id: TASK-27
title: A config.toml that does not parse refuses qgis_eval instead of silently re-enabling it
status: In Progress
assignee: []
created_date: '2026-12-06 10:00'
labels:
  - security
  - config
  - windows
dependencies: []
priority: high
ordinal: 27000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found 2026-12-06 running `uv run --no-sync pytest tests/ -q` on main (aa9d7b5) on win: 938 passed, 6 failed. One is the
long-known WinError 32 lock in `test_headless_executor.py::test_add_vector_layer_returns_layer_id` (left alone). The
other five:

1. `test_expression.py::test_expression_adds_a_column`, `::test_filter_only_omits_the_column` and
   `test_recipes.py::test_reproject_dispatches_only_its_arguments` assert a dispatched path `.startswith("/")`. On Windows
   `user_abs` returns `C:\...`.
2. `test_recipes.py::test_user_recipe_pins_a_builtin_and_the_call_overrides_it` and `::test_user_recipe_refuses_python_and_paths`
   write `recipe_dir = "{directory}"` with an f-string. A Windows path's backslashes are TOML basic-string escapes (`\U`
   starts a unicode escape), so the file does not parse.
3. The real issue behind (2): `server.load_user_config()` caught `TOMLDecodeError`, logged a warning and returned `{}`.
   A Windows user who writes `recipe_dir = "C:\Users\north\recipes"` had the whole file ignored, `allow_python_eval = false`
   included, so `qgis_eval` was silently re-enabled; the recipe refusal then said the directory "is off until recipe_dir
   is set" although it was set. A UTF-16 file (Notepad "Unicode") raised `UnicodeDecodeError`, which was not caught at all.
   `allow_python_eval = "false"` (a string) also left eval on.

Decision (North, 2026-12-06, from options): eval fails closed when the file exists but cannot be read or parsed, unless
`QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1` is set; transport, host and port fall back to defaults and `recipe_dir` stays off
as before. A present but non-boolean `allow_python_eval` also refuses eval.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The three path assertions are OS-neutral (absolute, expected basename, no `~`) and pass on Windows and POSIX
- [x] #2 The recipe tests write `recipe_dir` as a TOML literal string, so they pass on Windows
- [x] #3 A config.toml with a backslash path in a double-quoted string and `allow_python_eval = false` refuses `qgis_eval` (test written first, failing on main)
- [x] #4 A config.toml that cannot be decoded (UTF-16) or read refuses `qgis_eval` and does not raise from the config readers
- [x] #5 `QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1` still enables eval over a broken file; `=0` still refuses
- [x] #6 A present non-boolean `allow_python_eval` refuses `qgis_eval`, and the refusal names the value
- [x] #7 The eval refusal, the recipe refusal and `qgis_diagnose` (a `config_file` check, status degraded) name the file, the TOML error with line and column, and the single-quote / forward-slash hint
- [x] #8 A UTF-8 BOM no longer breaks the file
- [x] #9 docs/DESIGN.md and CLAUDE.md describe the quoting advice and the fail-closed rule where config.toml is described
- [x] #10 Checklist: pytest (only the known WinError 32 failure left), ruff 0.16.5 clean, plugin parses at feature_version (3, 9); security-reviewer and a Codex cross-harness review, CRITICAL/HIGH/MEDIUM fixed
- [x] #11 (review, Codex HIGH) A directory, dangling link, or link loop at the config path refuses eval; only nothing at the path is "no file". (Codex MEDIUM) `ValueError`/`RecursionError` from `tomllib` and a file over 1 MiB are config problems, not crashes
- [x] #12 (review, security MEDIUM; North chose 2026-12-06) An env value other than `1`/`0` refuses eval; `allow_python_eval` (or `recipe_dir`) inside a `[table]` refuses eval (or is named in the recipe refusal)
- [x] #13 (Codex confirmation round, MEDIUM) A deeply nested table under `allow_python_eval` or `recipe_dir` is named, not `repr`'d (no `RecursionError`); a wrong-type `transport`/`host`/`port` in the file (deep table, `port = 'abc'`, `port = true`) falls back with a warning instead of raising out of `main()`
<!-- AC:END -->

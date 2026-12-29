---
id: TASK-37
title: Make test_install.py pass on Windows without symlink privilege
status: In Progress
assignee: []
created_date: '2026-12-29 23:50'
labels:
  - tests
  - windows
dependencies: []
priority: medium
ordinal: 37000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On ws (Windows 11, no Developer Mode, not admin) `uv run --frozen pytest tests/test_install.py` gave 8 failed,
43 passed on 2026-12-29 at v1.30.0 (`839e3c5`). `install.py` itself works there: its junction fallback
(`_windows_junction`, PR #59) made, read and removed a junction on throwaway folders while a plain symlink was
refused with WinError 1314. The failures come from the tests:

- 7 tests create a real symlink, either to set up a link before the call or in the fake that stands in for
  `_set_junction_reparse`. Windows refuses that without Developer Mode or admin (WinError 1314). Three of them also
  spoof `sys.platform = "darwin"`, so the refused symlink reaches the POSIX branch, which has no junction fallback.
- `test_gui_config_does_not_pin_uv_from_the_current_directory` plants an extensionless `uv`. `shutil.which` on
  Windows only finds names with a PATHEXT extension, so the lookup returns `None`.

While these fail on Windows, a real regression in them is hidden there.

The full suite on ws had one more Windows-only failure of the same kind:
`tests/test_macos_support.py::test_user_applications_path_with_spaces_and_unicode` sets `HOME`, but
`os.path.expanduser` on Windows reads `USERPROFILE`, and `glob` there can mix `/` and `\` in a match.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 On a Windows host without Developer Mode or admin, `uv run --frozen pytest tests/test_install.py` passes
- [x] #2 On Linux the same tests still run (none skipped) and give the same results as `main`; macOS not run
- [x] #3 A link a test sets up before the call is not made with install.py's own link code
- [x] #4 `install.py` and `src/` are unchanged
- [x] #5 `test_user_applications_path_with_spaces_and_unicode` passes on Windows and Linux
<!-- AC:END -->

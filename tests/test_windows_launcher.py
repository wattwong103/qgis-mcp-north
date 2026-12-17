"""Windows headless launcher resolution.

``platform.system`` and the filesystem probes are monkeypatched, so these run
on Linux CI. Two failures this guards: lexicographic "newest" picks
``QGIS 3.40.9`` over ``QGIS 3.40.14``, and the Program Files glob is hardcoded
to ``C:`` so a Windows install on another drive is invisible.
"""

from __future__ import annotations

import os

import pytest

from qgis_mcp_workflows.errors import HeadlessUnavailableError
from qgis_mcp_workflows.executors.headless import HeadlessExecutor

LAB = r"M:\QGIS LTR\bin\python-qgis-ltr.bat"
OLDER = r"C:\Program Files\QGIS 3.40.9\bin\python-qgis-ltr.bat"
NEWER = r"C:\Program Files\QGIS 3.40.14\bin\python-qgis-ltr.bat"


@pytest.fixture
def on_windows(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.delenv(HeadlessExecutor._LAUNCHER_ENV_VAR, raising=False)
    monkeypatch.delenv("PROGRAMFILES", raising=False)
    monkeypatch.delenv("ProgramFiles", raising=False)


def test_newer_patch_beats_a_lexicographically_greater_older_patch(monkeypatch, on_windows):
    monkeypatch.setattr(os.path, "exists", lambda _path: False)

    def glob(pattern):
        if "python-qgis-ltr" in pattern:
            return [OLDER, NEWER]
        return []

    monkeypatch.setattr("glob.glob", glob)
    assert HeadlessExecutor._resolve_launcher() == NEWER


def test_program_files_follows_the_programfiles_variable(monkeypatch, on_windows):
    monkeypatch.setenv("PROGRAMFILES", r"D:\Program Files")
    found = r"D:\Program Files\QGIS 3.40.14\bin\python-qgis-ltr.bat"
    monkeypatch.setattr(os.path, "exists", lambda _path: False)

    def glob(pattern):
        return [found] if pattern.startswith(r"D:\Program Files") else []

    monkeypatch.setattr("glob.glob", glob)
    assert HeadlessExecutor._resolve_launcher() == found


def test_mapped_ltr_drive_still_wins_over_program_files(monkeypatch, on_windows):
    """The lab layout ``M:\\QGIS LTR`` stays first when that file exists."""
    monkeypatch.setattr(os.path, "exists", lambda path: path == LAB)
    monkeypatch.setattr("glob.glob", lambda _pattern: [NEWER])
    assert HeadlessExecutor._resolve_launcher() == LAB


def test_missing_windows_launcher_names_the_program_files_root(monkeypatch, on_windows):
    monkeypatch.setenv("PROGRAMFILES", r"D:\Program Files")
    monkeypatch.setattr(os.path, "exists", lambda _path: False)
    monkeypatch.setattr("glob.glob", lambda _pattern: [])
    with pytest.raises(HeadlessUnavailableError) as exc:
        HeadlessExecutor._resolve_launcher()
    assert r"D:\Program Files" in str(exc.value)


def test_unicode_program_files_still_picks_the_newer_patch(monkeypatch, on_windows):
    root = "D:\\プログラム ファイル"
    older = root + "\\QGIS 3.40.9\\bin\\python-qgis-ltr.bat"
    newer = root + "\\QGIS 3.40.14\\bin\\python-qgis-ltr.bat"
    monkeypatch.setenv("PROGRAMFILES", root)
    monkeypatch.setattr(os.path, "exists", lambda _path: False)

    def glob(pattern):
        return [older, newer] if pattern.startswith(root) else []

    monkeypatch.setattr("glob.glob", glob)
    assert HeadlessExecutor._resolve_launcher() == newer


def test_dated_nightly_folder_does_not_beat_a_real_version(monkeypatch, on_windows):
    nightly = r"C:\Program Files\QGIS nightly 20261217\bin\python-qgis.bat"
    stable = r"C:\Program Files\QGIS 3.40.14\bin\python-qgis.bat"
    monkeypatch.setattr(os.path, "exists", lambda _path: False)

    def glob(pattern):
        if pattern.endswith("python-qgis-ltr.bat"):
            return []
        return [nightly, stable]

    monkeypatch.setattr("glob.glob", glob)
    assert HeadlessExecutor._resolve_launcher() == stable


def test_versionless_folder_is_used_when_it_is_the_only_match(monkeypatch, on_windows):
    only = r"C:\Program Files\QGIS LTR\bin\python-qgis.bat"
    monkeypatch.setattr(os.path, "exists", lambda _path: False)

    def glob(pattern):
        return [only] if pattern.endswith("python-qgis.bat") else []

    monkeypatch.setattr("glob.glob", glob)
    assert HeadlessExecutor._resolve_launcher() == only


def test_relative_or_wildcard_programfiles_is_ignored(monkeypatch, on_windows):
    monkeypatch.setenv("PROGRAMFILES", r"..\Public\*")
    monkeypatch.setattr(os.path, "exists", lambda _path: False)
    seen: list[str] = []

    def glob(pattern):
        seen.append(pattern)
        return []

    monkeypatch.setattr("glob.glob", glob)
    with pytest.raises(HeadlessUnavailableError):
        HeadlessExecutor._resolve_launcher()
    assert seen
    assert all(pattern.startswith("C:\\Program Files") for pattern in seen)

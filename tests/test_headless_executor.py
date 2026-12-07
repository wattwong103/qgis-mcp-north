"""Live integration tests for HeadlessExecutor.

Skipped unless a working QGIS Python launcher is reachable. Set
``QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER=...`` to override the auto-detection (default
on Windows is ``M:\\QGIS LTR\\bin\\python-qgis-ltr.bat``).

These tests spawn a real PyQGIS subprocess each, so they're slow (~5-10s of
``initQgis`` per test instance). Use ``-k headless`` to run only this file
during quick iteration.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from qgis_mcp_workflows.executors.headless import HeadlessExecutor
from tests.conftest import requires_headless

# Use the shared probe rather than a local "did a path resolve" check. The old
# one asked whether _resolve_launcher() returned without raising, which on Linux
# and macOS is always true — it falls back to sys.executable. These tests then
# ran on machines with no QGIS and failed instead of skipping.
requires_qgis_python = requires_headless


@pytest.fixture
def headless_executor():
    """A live HeadlessExecutor; tears down the subprocess on teardown."""
    ex = HeadlessExecutor()
    try:
        yield ex
    finally:
        ex.shutdown()


@requires_qgis_python
def test_ping_round_trips(headless_executor):
    """Smoke test: subprocess starts, dispatches ping, returns the right shape."""
    result = headless_executor.dispatch("ping")
    assert result == {"pong": True}


@requires_qgis_python
def test_subprocess_stays_alive_across_dispatches(headless_executor):
    """``initQgis`` is expensive; we hold the subprocess open. Verify two pings hit one process."""
    headless_executor.dispatch("ping")
    pid_before = headless_executor._proc.pid
    headless_executor.dispatch("ping")
    pid_after = headless_executor._proc.pid
    assert pid_before == pid_after, "subprocess respawned mid-session — the long-lived contract is broken"


@requires_qgis_python
def test_add_vector_layer_returns_layer_id(headless_executor):
    """End-to-end: write a GeoJSON, load it, get its layer_id, remove it."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "tiny.geojson")
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                '{"type":"FeatureCollection","crs":{"type":"name",'
                '"properties":{"name":"urn:ogc:def:crs:EPSG::4326"}},'
                '"features":[{"type":"Feature","properties":{"name":"a"},'
                '"geometry":{"type":"Point","coordinates":[139.0,35.0]}}]}'
            )
        result = headless_executor.dispatch("add_vector_layer", {"path": path})
        layer_id = result["id"]
        assert layer_id  # non-empty
        info = headless_executor.dispatch("get_layer_info", {"layer_id": layer_id})
        assert info["crs"] == "EPSG:4326"
        # cleanup so a subsequent test doesn't see this layer
        headless_executor.dispatch("remove_layer", {"layer_id": layer_id})


@requires_qgis_python
@pytest.mark.parametrize("statement", ["import sys; sys.exit(3)", "raise KeyboardInterrupt"])
def test_eval_sys_exit_keeps_the_runner(headless_executor, statement):
    """TASK-30: eval code that exits returns executed=False; the runner and its state survive."""
    headless_executor.dispatch("execute_code", {"code": "QgsProject.instance().setTitle('kept')"})
    pid_before = headless_executor._proc.pid

    result = headless_executor.dispatch("execute_code", {"code": statement})

    assert result["executed"] is False
    assert result["error"].split(":")[0] in ("SystemExit", "KeyboardInterrupt")
    after = headless_executor.dispatch(
        "execute_code", {"code": "title = QgsProject.instance().title()", "return_vars": ["title"]}
    )
    assert after["return_values"] == {"title": "kept"}
    assert headless_executor._proc.pid == pid_before

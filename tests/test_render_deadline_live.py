"""TASK-34 live: a map render past its deadline is cancelled and QGIS keeps going.

Runs against real PyQGIS, so it is skipped unless a QGIS Python launcher works
(``requires_headless``). Two transports:

- headless: ``HeadlessExecutor`` sends ``deadline_s``; the runner cancels the
  render, answers with the marker text, and keeps its project.
- plugin: the real ``QgisMCPServer`` socket server runs in a QGIS Python
  subprocess with an event loop, as in QGIS Desktop. A second command sent
  while a render waits must not start inside that wait, and is answered after
  it. Checked 2026-12-07 on Qt 5: this holds even without the
  ``process_server`` guard, because Qt does not deliver a timer's event again
  while that timer's slot is still running. The guard (and execute_command's
  Busy refusal) stay as a second line for any other path into the loop.

The slow render is a memory layer of labelled points with every label shown:
the labelling engine takes minutes on it, far past the deadlines used here.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from qgis_mcp_workflows.errors import RenderTimeoutError
from qgis_mcp_workflows.executors.headless import HeadlessExecutor
from qgis_mcp_workflows.executors.plugin import PluginExecutor
from tests.conftest import requires_headless

REPO = Path(__file__).resolve().parents[1]

SLOW_LAYER = r'''
import random
from qgis.core import (QgsFeature, QgsGeometry, QgsPalLayerSettings, QgsPointXY,
                       QgsProject, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
random.seed(7)
lyr = QgsVectorLayer("Point?crs=EPSG:3857&field=n:integer", "slow", "memory")
feats = []
for i in range(60000):
    f = QgsFeature(lyr.fields())
    f.setAttributes([i])
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(random.uniform(0, 1e6), random.uniform(0, 1e6))))
    feats.append(f)
lyr.dataProvider().addFeatures(feats)
s = QgsPalLayerSettings()
s.fieldName = "n"
s.enabled = True
s.displayAll = True
lyr.setLabeling(QgsVectorLayerSimpleLabeling(s))
lyr.setLabelsEnabled(True)
QgsProject.instance().addMapLayer(lyr)
lid = lyr.id()
'''

PLUGIN_SERVER = r'''
import importlib.util, os, sys
repo, port = sys.argv[1], int(sys.argv[2])
sys.path.insert(0, repo)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
spec = importlib.util.spec_from_file_location(
    "runner", os.path.join(repo, "src", "qgis_mcp_workflows", "executors", "headless_runner.py"))
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
from qgis.core import Qgis, QgsApplication
from qgis.PyQt.QtCore import QCoreApplication
QCoreApplication.setOrganizationName("QGIS")
QCoreApplication.setApplicationName(runner._application_name(Qgis.versionInt()))
app = QgsApplication([], False)
app.initQgis()
from qgis_mcp_workflows_plugin.plugin import QgisMCPServer
server = QgisMCPServer(host="127.0.0.1", port=port, iface=runner._StubIface())
assert server.start()
print("listening", flush=True)
(getattr(app, "exec", None) or app.exec_)()
'''


def _slow_layer(executor) -> str:
    out = executor.dispatch("execute_code", {"code": SLOW_LAYER, "return_vars": ["lid"]}, timeout=120)
    assert out.get("executed", True), out
    values = out.get("return_values") or out.get("captured") or {}
    return values["lid"]


def _render_params(layer_id: str, tmp_path: Path) -> dict:
    return {
        "layer_ids": [layer_id],
        "output_png": str(tmp_path / "slow.png"),
        "width": 2500,
        "height": 2500,
    }


@requires_headless
def test_headless_render_past_its_deadline_is_cancelled_and_the_runner_kept(tmp_path):
    ex = HeadlessExecutor()
    try:
        layer_id = _slow_layer(ex)
        pid = ex._proc.pid
        started = time.monotonic()
        with pytest.raises(RenderTimeoutError) as info:
            # deadline_s = render_deadline(8) = 6 s; the watchdog would stop the
            # runner at 8 s, so a RenderTimeoutError means QGIS cancelled first.
            ex.dispatch("render_layers_to_path", _render_params(layer_id, tmp_path), timeout=8)
        elapsed = time.monotonic() - started
        assert 5 < elapsed < 8, elapsed
        assert "Render cancelled at its deadline" in str(info.value)
        assert str(info.value).count("Next:") == 1
        assert not (tmp_path / "slow.png").exists()
        # Same runner, same project: the layer is still loaded.
        assert ex.dispatch("ping", {}, timeout=10)["pong"] is True
        assert ex._proc.pid == pid
        check = ex.dispatch(
            "execute_code",
            {"code": f"kept = QgsProject.instance().mapLayer({layer_id!r}) is not None",
             "return_vars": ["kept"]},
            timeout=30,
        )
        assert (check.get("return_values") or check.get("captured"))["kept"] is True
    finally:
        ex.shutdown()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def plugin_server(tmp_path):
    """The real plugin socket server in a QGIS Python with a running event loop."""
    launcher = HeadlessExecutor._resolve_launcher()
    script = tmp_path / "plugin_server.py"
    script.write_text(PLUGIN_SERVER, encoding="utf-8")
    port = _free_port()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.Popen(
        [launcher, str(script), str(REPO), str(port)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
    )
    try:
        line = proc.stdout.readline().decode(errors="replace")
        deadline = time.monotonic() + 60
        while "listening" not in line and time.monotonic() < deadline and proc.poll() is None:
            line = proc.stdout.readline().decode(errors="replace")
        assert "listening" in line, f"plugin server did not start: {line!r}"
        yield PluginExecutor(host="127.0.0.1", port=port)
    finally:
        proc.kill()
        proc.wait(timeout=10)
        proc.stdout.close()


@requires_headless
def test_plugin_render_is_cancelled_and_a_queued_command_waits_for_it(plugin_server, tmp_path):
    layer_id = _slow_layer(plugin_server)
    done: dict = {}

    def render():
        try:
            # deadline_s = render_deadline(6) = 4 s, before the 6 s socket timeout.
            plugin_server.dispatch("render_layers_to_path", _render_params(layer_id, tmp_path), timeout=6)
        except Exception as exc:  # the assertion below names it
            done["render_error"] = exc
        done["render_at"] = time.monotonic()

    def ping():
        time.sleep(1.0)  # the render is waiting in its local event loop by now
        done["ping"] = plugin_server.dispatch("ping", {}, timeout=30)
        done["ping_at"] = time.monotonic()

    started = time.monotonic()
    threads = [threading.Thread(target=render), threading.Thread(target=ping)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=90)

    assert isinstance(done.get("render_error"), RenderTimeoutError), done.get("render_error")
    assert 3 < done["render_at"] - started < 6
    # The ping did not run inside the render's wait (it would have been
    # answered first, or refused as Busy); it was answered after it.
    assert done["ping"]["pong"] is True
    assert done["ping_at"] >= done["render_at"] - 0.05
    assert not (tmp_path / "slow.png").exists()
    # QGIS still answers, with the layer loaded.
    check = plugin_server.dispatch(
        "execute_code",
        {"code": f"kept = QgsProject.instance().mapLayer({layer_id!r}) is not None",
         "return_vars": ["kept"]},
        timeout=30,
    )
    assert (check.get("return_values") or check.get("captured"))["kept"] is True


@requires_headless
def test_without_a_deadline_a_render_still_completes(tmp_path):
    """Old servers send no deadline_s: the plugin waits as before."""
    ex = HeadlessExecutor()
    try:
        code = (
            "from qgis.core import QgsVectorLayer, QgsProject\n"
            "lyr = QgsVectorLayer('Point?crs=EPSG:4326', 'tiny', 'memory')\n"
            "QgsProject.instance().addMapLayer(lyr)\n"
            "lid = lyr.id()\n"
        )
        out = ex.dispatch("execute_code", {"code": code, "return_vars": ["lid"]}, timeout=60)
        lid = (out.get("return_values") or out.get("captured"))["lid"]
        request = {
            "type": "render_layers_to_path",
            "params": {"layer_ids": [lid], "output_png": str(tmp_path / "tiny.png"), "width": 200, "height": 200},
        }
        response, expired = ex._read_within(ex._ensure_proc(), 60, request)
        assert not expired and response["status"] == "success", response
        assert (tmp_path / "tiny.png").exists()
    finally:
        ex.shutdown()


def test_plugin_marker_matches_the_server_marker():
    """The plugin cannot import the server package; the two texts must agree."""
    from qgis_mcp_workflows.errors import RENDER_DEADLINE_MARKER

    plugin_src = (REPO / "qgis_mcp_workflows_plugin" / "plugin.py").read_text(encoding="utf-8")
    assert f'RENDER_DEADLINE_MARKER = "{RENDER_DEADLINE_MARKER}"' in plugin_src
    assert sys.version_info >= (3, 9)

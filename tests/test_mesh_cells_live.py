"""Live tests: qgis_mesh_cells writes exact JIS mesh cells (TASK-26).

Each written cell's bounding box must equal the decoder's rectangle, so the
grid QGIS draws is the grid PFLOW's and GUFM's counts used.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from qgis_mcp_workflows import executors
from qgis_mcp_workflows.executors.headless import HeadlessExecutor
from qgis_mcp_workflows.jismesh import cell_bounds
from tests.conftest import requires_headless
from tests.test_plugin_live_fixes import _run

pytestmark = requires_headless

CODES = ["533946113", "533946114"]

READ = r'''
from qgis.core import QgsVectorLayer
lyr = QgsVectorLayer(PATH, "cells", "ogr")
feats = []
for f in lyr.getFeatures():
    bb = f.geometry().boundingBox()
    feats.append([f["mesh"], f["level"], bb.xMinimum(), bb.yMinimum(), bb.xMaximum(), bb.yMaximum()])
result = {"n": lyr.featureCount(), "crs": lyr.crs().authid(), "feats": feats}
'''


@pytest.fixture(scope="module")
def headless():
    ex = HeadlessExecutor()
    try:
        yield ex
    finally:
        ex.shutdown()


@pytest.fixture
def server_on(headless, tmp_path, monkeypatch):
    """The MCP server module, dispatching to the module's one headless QGIS."""
    monkeypatch.setenv("DROPBOX_ROOT", str(tmp_path))
    executors.set_executor(headless)
    try:
        yield importlib.import_module("qgis_mcp_workflows.server")
    finally:
        executors.set_executor(None)


@pytest.mark.parametrize("suffix", [".gpkg", ".geojson"])
def test_cells_are_written_as_exact_rectangles(headless, tmp_path, suffix):
    out = str(tmp_path / f"cells{suffix}")
    reply = headless.dispatch("mesh_cells", {"codes": CODES, "output_path": out, "id_field": "mesh"})
    assert reply["n_output"] == 2 and reply["level"] == 4 and reply["crs"] == "EPSG:6668"
    got = _run(headless, READ, PATH=reply["output_path"])
    assert got["n"] == 2 and got["crs"] == "EPSG:6668"
    assert {f[0] for f in got["feats"]} == set(CODES)
    for code, level, *box in got["feats"]:
        assert isinstance(code, str) and level == 4
        assert box == pytest.approx(list(cell_bounds(code)), abs=1e-9)


async def test_cells_tool_end_to_end_through_mcp(server_on, tmp_path):
    codes = tmp_path / "codes.csv"
    codes.write_text("mesh,v\n533946113,1\n533946114,2\n", encoding="utf-8")
    out = tmp_path / "cells.gpkg"
    await server_on.mcp.call_tool("qgis_mesh_cells", {"value_csv": str(codes), "output_path": str(out)})
    assert out.exists()
    sidecar = json.loads(Path(str(out) + ".provenance.json").read_text(encoding="utf-8"))
    assert {e["argument"] for e in sidecar["inputs"]} == {"value_csv"}

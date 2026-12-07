"""qgis_project_inspect (TASK-35): the open project in one read-only call.

The FakeExecutor tests need no QGIS; every dispatch is also checked against
plugin.py's handler signature (``plugin_contract``). The live test runs the
real ``project_snapshot`` handler in a headless runner.
"""

from __future__ import annotations

import importlib

import pytest

from qgis_mcp_workflows import executors
from qgis_mcp_workflows.errors import ExecutorError, InvalidArgumentError
from qgis_mcp_workflows.executors.headless import HeadlessExecutor
from qgis_mcp_workflows.server import ProjectSnapshot, qgis_project_inspect
from tests.conftest import requires_headless


def _vector(i: int, n_fields: int = 2, **over) -> dict:
    entry = {
        "layer_id": f"L{i}",
        "name": f"layer {i}",
        "type": "vector",
        "provider": "ogr",
        "source": f"/data/l{i}.gpkg|layername=l{i}",
        "crs": "EPSG:6677",
        "valid": True,
        "visible": True,
        "geometry_type": "polygon",
        "n_features": 23,
        "n_selected": 0,
        "n_fields": n_fields,
        "fields": [{"name": f"f{k}", "type": "Integer"} for k in range(n_fields)],
    }
    entry.update(over)
    return entry


def _snapshot(**over) -> dict:
    base = {
        "project_path": "/work/figs.qgz",
        "title": "figs",
        "crs": "EPSG:6677",
        "n_layers": 2,
        "layers": [
            _vector(1),
            {
                "layer_id": "R1", "name": "lulc", "type": "raster", "provider": "gdal",
                "source": "/data/lulc.tif", "crs": "EPSG:4326", "valid": True, "visible": False,
            },
        ],
        "layouts": [{"name": "A4", "n_pages": 2, "atlas_enabled": True}],
        "map_themes": ["base", "print"],
        "canvas": None,
    }
    base.update(over)
    return base


def test_shape_and_defaults(fake_executor):
    fake_executor.responses["project_snapshot"] = _snapshot()
    out = qgis_project_inspect()
    assert isinstance(out, ProjectSnapshot)
    assert fake_executor.calls == [("project_snapshot", {"max_layers": 50, "max_fields": 30})]
    assert out.project_path == "/work/figs.qgz" and out.crs == "EPSG:6677"
    assert [la.layer_id for la in out.layers] == ["L1", "R1"]
    vec, ras = out.layers
    assert vec.geometry_type == "polygon" and vec.n_features == 23 and vec.n_selected == 0
    assert [f.name for f in vec.fields] == ["f0", "f1"]
    assert ras.fields is None and ras.n_features is None and ras.visible is False
    assert out.layouts[0].n_pages == 2 and out.layouts[0].atlas_enabled is True
    assert out.map_themes == ["base", "print"]
    assert out.canvas is None
    assert out.layers_truncated is False
    assert out.transport


def test_caps_are_reported(fake_executor):
    fake_executor.responses["project_snapshot"] = _snapshot(
        n_layers=7, layers=[_vector(1, n_fields=5), _vector(2, n_fields=5)]
    )
    out = qgis_project_inspect(max_layers=2, max_fields=1)
    assert fake_executor.calls[-1][1] == {"max_layers": 2, "max_fields": 1}
    assert out.n_layers == 7 and out.layers_truncated is True and len(out.layers) == 2
    # A plugin that sent more than asked is cut to the caps too.
    assert all(len(la.fields) == 1 and la.n_fields == 5 for la in out.layers)


def test_sources_are_redacted(fake_executor):
    fake_executor.responses["project_snapshot"] = _snapshot(
        n_layers=2,
        layers=[
            _vector(1, source="dbname='gis' host=db user='north' password='hunter2' table=\"zones\""),
            _vector(2, source="type=xyz&url=https://tiles.example/{z}/{x}/{y}.png?apikey=SECRET123"),
        ],
    )
    out = qgis_project_inspect()
    joined = " ".join(la.source for la in out.layers)
    for secret in ("hunter2", "north", "SECRET123"):
        assert secret not in joined
    assert "dbname='gis'" in out.layers[0].source


def test_canvas_is_passed_through_in_plugin_transport(fake_executor):
    fake_executor.responses["project_snapshot"] = _snapshot(
        canvas={"extent": [139.5, 35.5, 140.0, 35.9], "scale": 25000.0, "crs": "EPSG:4326"}
    )
    out = qgis_project_inspect()
    assert out.canvas.scale == 25000.0 and out.canvas.extent == [139.5, 35.5, 140.0, 35.9]


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [({"max_layers": 0}, "max_layers"), ({"max_layers": 501}, "max_layers"),
     ({"max_layers": True}, "max_layers"), ({"max_fields": -1}, "max_fields"),
     ({"max_fields": 501}, "max_fields"), ({"max_fields": 2.5}, "max_fields")],
)
def test_bad_caps_are_refused_before_any_call(fake_executor, kwargs, name):
    with pytest.raises(InvalidArgumentError, match=name):
        qgis_project_inspect(**kwargs)
    assert fake_executor.calls == []


def test_an_older_plugin_names_the_restart(fake_executor):
    def unknown(_params):
        raise ExecutorError("project_snapshot", "Unknown command type: project_snapshot")

    fake_executor.responses["project_snapshot"] = unknown
    with pytest.raises(ExecutorError, match=r"older than this server.*restart"):
        qgis_project_inspect()


def test_other_errors_pass_through(fake_executor):
    def broken(_params):
        raise ExecutorError("project_snapshot", "something else")

    fake_executor.responses["project_snapshot"] = broken
    with pytest.raises(ExecutorError, match="something else"):
        qgis_project_inspect()


def test_compound_open_project_calls_the_same_snapshot(fake_executor):
    from qgis_mcp_workflows.compound import qgis_inspect

    fake_executor.responses["project_snapshot"] = _snapshot()
    out = qgis_inspect(kind="open_project")
    assert isinstance(out, ProjectSnapshot)
    assert fake_executor.calls[-1][0] == "project_snapshot"


SETUP = r'''
from qgis.core import (QgsFeature, QgsGeometry, QgsLayerTreeGroup, QgsPrintLayout, QgsProject,
                       QgsRasterLayer, QgsVectorLayer)
p = QgsProject.instance()
p.clear()
a = QgsVectorLayer("Polygon?crs=EPSG:6677&field=zone:string&field=pop:integer&field=area:double", "zones", "memory")
f = QgsFeature(a.fields()); f.setAttributes(["z1", 10, 1.5])
f.setGeometry(QgsGeometry.fromWkt("POLYGON((0 0,1 0,1 1,0 1,0 0))"))
a.dataProvider().addFeatures([f])
b = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer", "stops", "memory")
p.addMapLayer(a, False)
p.addMapLayer(b, False)
root = p.layerTreeRoot()
group = root.addGroup("inputs")
group.addLayer(b)            # panel order: inputs/stops, then zones
root.addLayer(a)
group.setItemVisibilityChecked(False)
lay = QgsPrintLayout(p); lay.initializeDefaults(); lay.setName("A4")
p.layoutManager().addLayout(lay)
before = (len(p.mapLayers()), p.isDirty())
'''


@requires_headless
def test_live_snapshot_reads_the_open_project_and_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("DROPBOX_ROOT", str(tmp_path))
    ex = HeadlessExecutor()
    executors.set_executor(ex)
    try:
        setup = ex.dispatch("execute_code", {"code": SETUP, "return_vars": ["before"]}, timeout=60)
        assert setup.get("executed", True), setup
        server = importlib.import_module("qgis_mcp_workflows.server")
        out = server.qgis_project_inspect(max_fields=2)

        assert out.transport == "headless"
        assert out.n_layers == 2 and not out.layers_truncated
        stops, zones = out.layers  # Layers-panel order
        assert (stops.name, zones.name) == ("stops", "zones")
        assert stops.visible is False  # its group is unchecked
        assert zones.visible is True and zones.valid is True
        assert zones.geometry_type == "polygon" and zones.n_features == 1 and zones.n_selected == 0
        assert zones.n_fields == 3 and [f.name for f in zones.fields] == ["zone", "pop"]
        assert zones.crs == "EPSG:6677" and zones.provider == "memory"
        assert stops.geometry_type == "point" and stops.n_features == 0
        assert [lo.name for lo in out.layouts] == ["A4"] and out.layouts[0].n_pages == 1
        assert out.layouts[0].atlas_enabled is False
        assert out.canvas is None  # headless has no canvas

        after = ex.dispatch(
            "execute_code",
            {"code": "from qgis.core import QgsProject\np = QgsProject.instance()\n"
                     "after = (len(p.mapLayers()), p.isDirty())",
             "return_vars": ["after"]},
            timeout=30,
        )
        assert after["return_values"]["after"] == setup["return_values"]["before"]
    finally:
        executors.set_executor(None)
        ex.shutdown()

"""v1.29 workflows: field summary, attribute join, raster sample, nearest, erase.

FakeExecutor only. Omitted arguments on tools that already existed are not
part of this file. A call that omits an optional argument does not send it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from qgis_mcp_workflows.errors import (
    AttributeJoinEmptyError,
    EraseEmptyError,
    ExecutorError,
    FieldNotFoundError,
    InvalidArgumentError,
    LayerNotFoundError,
    NearestCrsError,
    NearestEmptyError,
    SampleRasterEmptyError,
)
from qgis_mcp_workflows.server import (
    qgis_attribute_join,
    qgis_erase,
    qgis_field_summary,
    qgis_nearest,
    qgis_sample_raster,
)


def _fail(command, message):
    def fail(_params):
        raise ExecutorError(command, message)

    return fail


def test_field_summary_dispatches_the_file_and_field(fake_executor):
    fake_executor.responses["field_summary"] = {
        "field": "trips",
        "kind": "numeric",
        "geometry_type": "polygon",
        "crs": "EPSG:4326",
        "n_features": 4,
        "n_null": 1,
        "count": 3,
        "minimum": 1,
        "maximum": 9,
        "sum": 12,
        "mean": 4,
        "stdev": 3,
    }
    result = qgis_field_summary(path="wards.gpkg", field=" trips ")
    command, params = fake_executor.calls[-1]
    assert command == "field_summary"
    assert params == {"path": os.path.abspath("wards.gpkg"), "field": "trips"}
    assert result.kind == "numeric"
    assert result.mean == 4
    assert result.distinct_values is None
    assert os.path.isabs(result.path)


def test_field_summary_refuses_a_blank_field(fake_executor):
    with pytest.raises(InvalidArgumentError, match="field"):
        qgis_field_summary(path="wards.gpkg", field="  ")
    assert fake_executor.calls == []


def test_field_summary_maps_plugin_errors(fake_executor):
    fake_executor.responses["field_summary"] = _fail(
        "field_summary", "FIELD_NOT_FOUND: trips. Available: ['zone_id', 'name']"
    )
    with pytest.raises(FieldNotFoundError, match="zone_id") as caught:
        qgis_field_summary(path="/tmp/wards.gpkg", field="trips")
    assert "name" in str(caught.value)
    assert "trips" in str(caught.value)
    fake_executor.responses["field_summary"] = _fail(
        "field_summary", "Unknown command type: field_summary"
    )
    with pytest.raises(ExecutorError, match="arrived in"):
        qgis_field_summary(path="/tmp/wards.gpkg", field="trips")


def test_attribute_join_omits_join_fields_until_the_caller_sets_them(fake_executor, tmp_path):
    out = tmp_path / "joined.gpkg"
    fake_executor.responses["attribute_join"] = {
        "output_path": str(out),
        "n_target": 23,
        "n_join": 23,
        "n_matched": 23,
        "n_unmatched": 0,
        "n_output": 23,
        "n_duplicate_keys": 0,
        "joined_fields": ["n_persons"],
        "target_field": "zone_id",
        "join_field": "zone_id",
    }
    result = qgis_attribute_join(
        target_path="/tmp/wards.gpkg",
        join_path="/tmp/counts.csv",
        output_path=str(out),
        target_field="zone_id",
        join_field="zone_id",
    )
    _command, params = fake_executor.calls[-1]
    assert "join_fields" not in params
    assert params["keep_unmatched"] is True
    assert params["prefix"] == ""
    assert result.n_matched == 23
    assert os.path.isabs(result.output_path)

    qgis_attribute_join(
        target_path="/tmp/wards.gpkg",
        join_path="/tmp/counts.csv",
        output_path=str(out),
        target_field="zone_id",
        join_field="code",
        join_fields=["n"],
        keep_unmatched=False,
    )
    assert fake_executor.calls[-1][1]["join_fields"] == ["n"]
    assert fake_executor.calls[-1][1]["keep_unmatched"] is False


def test_attribute_join_empty_and_bad_output(fake_executor, tmp_path):
    fake_executor.responses["attribute_join"] = _fail(
        "attribute_join",
        "ATTR_JOIN_EMPTY: 0 of 2 target features matched 1 table rows on zone_id = code. "
        "Sample target keys: ['13101']. Sample table keys: ['13102'].",
    )
    with pytest.raises(AttributeJoinEmptyError, match="13101"):
        qgis_attribute_join(
            target_path="/tmp/wards.gpkg",
            join_path="/tmp/counts.csv",
            output_path=str(tmp_path / "out.gpkg"),
            target_field="zone_id",
            join_field="code",
        )
    with pytest.raises(InvalidArgumentError, match="gpkg"):
        qgis_attribute_join(
            target_path="/tmp/wards.gpkg",
            join_path="/tmp/counts.csv",
            output_path=str(tmp_path / "out.csv"),
            target_field="zone_id",
            join_field="code",
        )
    with pytest.raises(InvalidArgumentError, match="join_fields"):
        qgis_attribute_join(
            target_path="/tmp/wards.gpkg",
            join_path="/tmp/counts.csv",
            output_path=str(tmp_path / "out.gpkg"),
            target_field="zone_id",
            join_field="code",
            join_fields=[],
        )
    fake_executor.responses["attribute_join"] = _fail(
        "attribute_join",
        "FIELD_NOT_FOUND: n_persons. Available: ['zone_id', 'code']",
    )
    with pytest.raises(FieldNotFoundError, match="n_persons") as caught:
        qgis_attribute_join(
            target_path="/tmp/wards.gpkg",
            join_path="/tmp/counts.csv",
            output_path=str(tmp_path / "out.gpkg"),
            target_field="zone_id",
            join_field="code",
        )
    text = str(caught.value)
    assert "zone_id" in text and "code" in text
    assert "Field 'zone_id' not found" not in text


def test_sample_raster_sends_band_and_maps_empty(fake_executor, tmp_path):
    out = tmp_path / "sampled.gpkg"
    fake_executor.responses["sample_raster"] = {
        "output_path": str(out),
        "n_input": 5,
        "n_with_value": 4,
        "n_nodata": 1,
        "field_name": "lulc",
        "band": 1,
        "points_crs": "EPSG:4326",
        "raster_crs": "EPSG:4326",
    }
    result = qgis_sample_raster(
        points_path="/tmp/stops.gpkg",
        raster_path="/tmp/lulc.tif",
        output_path=str(out),
        field_name="lulc",
    )
    _command, params = fake_executor.calls[-1]
    assert params["band"] == 1
    assert params["field_name"] == "lulc"
    assert result.n_nodata == 1
    fake_executor.responses["sample_raster"] = _fail(
        "sample_raster",
        "SAMPLE_EMPTY: 0 of 5 points (EPSG:4326) hit a value on band 1 of the raster (EPSG:3857).",
    )
    with pytest.raises(SampleRasterEmptyError, match="EPSG:3857"):
        qgis_sample_raster(
            points_path="/tmp/stops.gpkg",
            raster_path="/tmp/lulc.tif",
            output_path=str(out),
        )
    with pytest.raises(InvalidArgumentError, match="band"):
        qgis_sample_raster(
            points_path="/tmp/stops.gpkg",
            raster_path="/tmp/lulc.tif",
            output_path=str(out),
            band=0,
        )


def test_nearest_omits_max_distance_until_set(fake_executor, tmp_path):
    out = tmp_path / "nearest.gpkg"
    fake_executor.responses["nearest"] = {
        "output_path": str(out),
        "n_target": 3,
        "n_join": 8,
        "n_matched": 3,
        "n_unmatched": 0,
        "n_output": 3,
        "distance_field": "distance_m",
        "measure_crs": "EPSG:32654",
        "max_distance_m": None,
        "joined_fields": ["name"],
    }
    result = qgis_nearest(
        target_path="/tmp/wards.gpkg",
        join_path="/tmp/stations.gpkg",
        output_path=str(out),
    )
    params = fake_executor.calls[-1][1]
    assert "max_distance_m" not in params
    assert "join_fields" not in params
    assert params["distance_field"] == "distance_m"
    assert result.measure_crs == "EPSG:32654"
    assert result.max_distance_m is None

    fake_executor.responses["nearest"]["max_distance_m"] = 400
    qgis_nearest(
        target_path="/tmp/wards.gpkg",
        join_path="/tmp/stations.gpkg",
        output_path=str(out),
        max_distance_m=400,
    )
    assert fake_executor.calls[-1][1]["max_distance_m"] == 400


def test_nearest_maps_crs_empty_and_missing_layer(fake_executor, tmp_path):
    out = str(tmp_path / "nearest.gpkg")
    fake_executor.responses["nearest"] = _fail(
        "nearest", "NEAREST_CRS: no projected CRS can be chosen for target CRS unknown."
    )
    with pytest.raises(NearestCrsError, match="unknown"):
        qgis_nearest(target_path="/tmp/a.gpkg", join_path="/tmp/b.gpkg", output_path=out)
    fake_executor.responses["nearest"] = _fail("nearest", "NEAREST_EMPTY: 0 of 3 target features")
    with pytest.raises(NearestEmptyError, match="metres"):
        qgis_nearest(target_path="/tmp/a.gpkg", join_path="/tmp/b.gpkg", output_path=out)
    fake_executor.responses["nearest"] = _fail("nearest", "LAYER_NOT_FOUND: /tmp/missing.gpkg")
    with pytest.raises(LayerNotFoundError):
        qgis_nearest(target_path="/tmp/missing.gpkg", join_path="/tmp/b.gpkg", output_path=out)
    with pytest.raises(InvalidArgumentError, match="max_distance_m"):
        qgis_nearest(
            target_path="/tmp/a.gpkg",
            join_path="/tmp/b.gpkg",
            output_path=out,
            max_distance_m=-1,
        )
    fake_executor.responses["nearest"] = _fail(
        "nearest", "FIELD_NOT_FOUND: station. Available: ['name', 'code']"
    )
    with pytest.raises(FieldNotFoundError, match="station") as caught:
        qgis_nearest(
            target_path="/tmp/a.gpkg",
            join_path="/tmp/b.gpkg",
            output_path=out,
            join_fields=["station"],
        )
    assert "name" in str(caught.value) and "code" in str(caught.value)


def test_erase_dispatches_and_maps_empty(fake_executor, tmp_path):
    out = tmp_path / "erased.gpkg"
    fake_executor.responses["erase"] = {
        "output_path": str(out),
        "n_input": 10,
        "n_overlay": 2,
        "n_output": 7,
    }
    result = qgis_erase(
        path="/tmp/wards.gpkg", overlay_path="/tmp/water.gpkg", output_path=str(out)
    )
    command, params = fake_executor.calls[-1]
    assert command == "erase"
    assert set(params) == {"path", "overlay_path", "output_path"}
    assert result.n_output == 7
    fake_executor.responses["erase"] = _fail("erase", "ERASE_EMPTY: 0 of 10 input features")
    with pytest.raises(EraseEmptyError, match="geometry_type"):
        qgis_erase(path="/tmp/wards.gpkg", overlay_path="/tmp/water.gpkg", output_path=str(out))
    fake_executor.responses["erase"] = _fail(
        "erase",
        "ERASE_MASK: 2 overlay polygons (EPSG:4326) could not be unioned, so nothing was written.",
    )
    with pytest.raises(InvalidArgumentError, match="unioned"):
        qgis_erase(path="/tmp/wards.gpkg", overlay_path="/tmp/water.gpkg", output_path=str(out))
    fake_executor.responses["erase"] = _fail(
        "erase", "ERASE_CRS: overlay CRS EPSG:4326 could not be transformed into input CRS unknown."
    )
    with pytest.raises(InvalidArgumentError, match="unknown"):
        qgis_erase(path="/tmp/wards.gpkg", overlay_path="/tmp/water.gpkg", output_path=str(out))


def test_plugin_applies_the_crs_raster_and_erase_decisions():
    """The pure decisions are what the plugin handlers call. No QGIS."""
    source = (
        Path(__file__).resolve().parents[1] / "qgis_mcp_workflows_plugin" / "plugin.py"
    ).read_text(encoding="utf-8")
    assert "def _memory_fields" in source
    assert 'self._memory_fields(target, "attribute_join"' in source
    assert 'self._memory_fields(target, "nearest"' in source
    assert "out.setCrs(crs)" in source
    assert "raster_sample_action" in source
    assert "erase_keeps_all" in source
    assert "erase_mask_detail" in source

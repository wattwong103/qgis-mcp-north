"""Trajectory lines, metres of line inside zones, and polygon area in square metres.

No QGIS. The PNG trajectory tool, aggregate statistics, and $area stay as they are.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from qgis_mcp_workflows.errors import (
    AreaCrsError,
    AreaEmptyError,
    ExecutorError,
    FieldNotFoundError,
    InputFileNotFoundError,
    InvalidArgumentError,
    LayerNotFoundError,
    LengthCrsError,
    LengthEmptyError,
    TrajectoryLinesEmptyError,
    TrajectoryLinesTooManyError,
)
from qgis_mcp_workflows.trajectory_lines import (
    MAX_POINTS,
    CapExceeded,
    check_max_points,
    check_sample_rate,
    empty_detail,
    encoding_detail,
    stream_lines,
    stride_for,
)
from qgis_mcp_workflows_plugin.geometry import (
    area_crs_detail,
    area_empty_detail,
    area_geometry_detail,
    length_crs_detail,
    length_empty_detail,
    length_geometry_detail,
    map_area_m2,
    map_length_m,
    sum_zone_length,
)
from qgis_mcp_workflows_plugin.trajectory_lines import MAX_POINTS as PLUGIN_MAX_POINTS

REPO = Path(__file__).resolve().parent.parent


def _row(i, trip, mode="walk", lon=139.7, lat=35.68):
    return {
        "lon": str(lon + i * 0.01),
        "lat": str(lat),
        "datetime": f"2020-01-01 00:{i % 60:02d}:00",
        "trip_id": trip,
        "mode": mode,
    }


def _pulls(n, trip="t"):
    pulled = {"n": 0}

    def rows():
        for i in range(n):
            pulled["n"] += 1
            yield _row(i, trip)

    return rows(), pulled


def test_plugin_and_server_trajectory_modules_match():
    server = (REPO / "src" / "qgis_mcp_workflows" / "trajectory_lines.py").read_bytes()
    plugin = (REPO / "qgis_mcp_workflows_plugin" / "trajectory_lines.py").read_bytes()
    assert server == plugin
    assert MAX_POINTS == PLUGIN_MAX_POINTS == 2_000_000


def test_one_line_per_trip_keeps_file_order_and_the_png_column_defaults():
    rows = [
        _row(0, "b"),
        _row(1, "a"),
        _row(2, "b"),
        _row(3, "a", mode="rail"),
    ]
    rows[0]["lon"] = "139.80"
    rows[1]["lon"] = "139.70"
    rows[2]["lon"] = "139.81"
    rows[3]["lon"] = "139.71"
    # Times are out of order on purpose: the line follows the file, not a sort.
    rows[1]["datetime"] = "2020-01-02 00:00:00"
    rows[3]["datetime"] = "2019-01-01 00:00:00"
    built = stream_lines(
        iter(rows),
        lon_col="lon",
        lat_col="lat",
        time_col="datetime",
        id_col="trip_id",
        mode_col="mode",
        sample_rate=1,
        max_points=100,
    )
    assert [line["trip_id"] for line in built["lines"]] == ["b", "a"]
    assert built["lines"][1]["coordinates"] == [(139.70, 35.68), (139.71, 35.68)]
    assert built["lines"][1]["datetime_start"] == "2020-01-02 00:00:00"
    assert built["lines"][1]["datetime_end"] == "2019-01-01 00:00:00"
    assert built["lines"][0]["mode"] == "walk"
    assert built["lines"][1]["mode"] is None
    assert built["n_mixed_mode"] == 1
    assert len(built["lines"]) == 2
    assert built["downsampled"] is False
    assert built["n_rows"] == 4
    assert built["n_short"] == 0


def test_a_one_point_trip_is_not_a_line_and_bad_rows_are_skipped():
    rows = [
        _row(0, "only"),
        {"lon": "nope", "lat": "35", "datetime": "t", "trip_id": "bad"},
        {"lon": "139", "lat": "35", "datetime": "t", "trip_id": "  "},
        _row(1, "ok"),
        _row(2, "ok"),
    ]
    built = stream_lines(
        iter(rows),
        lon_col="lon",
        lat_col="lat",
        time_col="datetime",
        id_col="trip_id",
        mode_col=None,
        sample_rate=1.0,
        max_points=10,
    )
    assert len(built["lines"]) == 1
    assert built["lines"][0]["trip_id"] == "ok"
    assert "mode" not in built["lines"][0]
    assert built["n_short"] == 1
    assert built["n_skipped"] == 2
    assert built["n_mixed_mode"] == 0
    assert built["n_points"] == 3


def test_sample_rate_strides_like_the_png_and_the_cap_stops_the_read():
    assert stride_for(1) == 1
    assert stride_for(0.5) == 2
    assert stride_for(0.01) == 100
    assert check_sample_rate(1) == 1.0
    assert check_sample_rate(0) is None
    assert check_sample_rate(True) is None
    assert check_sample_rate(1.5) is None
    assert check_max_points(1) == 1
    assert check_max_points(MAX_POINTS) == MAX_POINTS
    assert check_max_points(MAX_POINTS + 1) is None
    assert check_max_points(1.0) is None
    rows = [_row(i, "a") for i in range(6)]
    built = stream_lines(
        iter(rows),
        lon_col="lon",
        lat_col="lat",
        time_col="datetime",
        id_col="trip_id",
        mode_col=None,
        sample_rate=0.5,
        max_points=10,
    )
    assert built["downsampled"] is True
    assert built["n_rows"] == 6
    kept = [xy[0] for xy in built["lines"][0]["coordinates"]]
    assert kept == pytest.approx([139.70, 139.72, 139.74])
    source, pulled = _pulls(10)
    with pytest.raises(CapExceeded) as caught:
        stream_lines(
            source,
            lon_col="lon",
            lat_col="lat",
            time_col="datetime",
            id_col="trip_id",
            mode_col=None,
            sample_rate=1,
            max_points=3,
        )
    assert pulled["n"] == 4
    assert "TRAJECTORY_LINES_CAP" in str(caught.value)
    assert "not read" in str(caught.value)
    detail = empty_detail(3, 1, 1, 0)
    assert detail.startswith("TRAJECTORY_LINES_EMPTY:")


def test_a_crossing_line_is_summed_from_the_pieces_inside_the_zone():
    # 1000 m cut into 400 inside this zone and 600 outside. The zone gets 400.
    assert sum_zone_length([400.0, 0.0, None, -5]) == 400.0
    assert sum_zone_length([600.0]) == 600.0
    assert sum_zone_length([400.0]) + sum_zone_length([600.0]) == 1000.0
    assert map_length_m(100.0, 0.3048) == pytest.approx(30.48)
    assert map_area_m2(100.0, 0.3048) == pytest.approx(100.0 * 0.3048 * 0.3048)
    assert map_length_m(-1, 1) is None
    assert map_area_m2(True, 1) is None
    assert "LENGTH_CRS" in length_crs_detail("EPSG:4326")
    assert "EPSG:6677" in length_empty_detail(2, "line", "EPSG:4326", 23, "polygon", "EPSG:6677")
    assert "polygon" in length_geometry_detail("line", "EPSG:4326", "point", "EPSG:4326")
    assert "AREA_CRS" in area_crs_detail("unknown")
    assert "AREA_EMPTY" in area_empty_detail(0, "polygon", "EPSG:4326")
    assert "AREA_GEOMETRY" in area_geometry_detail("line", "EPSG:3857")


def test_aggregate_still_has_no_length_mode(fake_executor, tmp_path):
    from qgis_mcp_workflows.server import qgis_aggregate_to_zones
    from qgis_mcp_workflows_plugin.aggregate import STATISTICS, normalize_statistic

    assert STATISTICS == ("count", "sum", "mean")
    assert normalize_statistic("length") is None
    out = tmp_path / "zones.gpkg"
    with pytest.raises(InvalidArgumentError, match="count, sum, or mean"):
        qgis_aggregate_to_zones(
            target_path="zones.gpkg",
            join_path="lines.gpkg",
            output_path=str(out),
            statistic="length",
        )
    assert fake_executor.calls == []


def test_trajectory_lines_dispatches_a_csv_and_refuses_past_the_cap(fake_executor, tmp_path):
    from qgis_mcp_workflows.server import qgis_render_trajectory, qgis_trajectory_lines

    csv_path = tmp_path / "trips.csv"
    csv_path.write_text("lon,lat,datetime,trip_id,mode\n139.7,35.6,t,a,walk\n", encoding="utf-8")
    out = tmp_path / "lines.gpkg"
    fake_executor.responses["trajectory_lines"] = {
        "output_path": str(out),
        "n_rows": 4,
        "n_points": 4,
        "n_lines": 1,
        "n_skipped": 0,
        "n_short": 0,
        "n_mixed_mode": 0,
        "crs": "EPSG:4326",
        "sample_rate": 1.0,
        "downsampled": False,
    }
    result = qgis_trajectory_lines(input_path=str(csv_path), output_path=str(out))
    command, params = fake_executor.calls[-1]
    assert command == "trajectory_lines"
    assert params["lon_col"] == "lon"
    assert params["lat_col"] == "lat"
    assert params["time_col"] == "datetime"
    assert params["id_col"] == "trip_id"
    assert "mode_col" not in params
    assert params["sample_rate"] == 1.0
    assert params["max_points"] == MAX_POINTS
    assert os.path.isabs(params["input_path"])
    assert result.n_lines == 1
    assert result.crs == "EPSG:4326"
    assert result.downsampled is False
    assert qgis_trajectory_lines is not qgis_render_trajectory

    with pytest.raises(FieldNotFoundError, match="trip_id"):
        qgis_trajectory_lines(
            input_path=str(csv_path), output_path=str(out), id_col="missing"
        )
    assert fake_executor.calls[-1][0] == "trajectory_lines"

    def capped(_params):
        raise ExecutorError("trajectory_lines", "TRAJECTORY_LINES_CAP: 4 points, cap 3.")

    fake_executor.responses["trajectory_lines"] = capped
    with pytest.raises(TrajectoryLinesTooManyError, match="Next:") as caught:
        qgis_trajectory_lines(input_path=str(csv_path), output_path=str(out), max_points=3)
    assert "sample_rate" in str(caught.value)

    def empty(_params):
        raise ExecutorError("trajectory_lines", empty_detail(1, 1, 1, 0))

    fake_executor.responses["trajectory_lines"] = empty
    with pytest.raises(TrajectoryLinesEmptyError, match="Next:"):
        qgis_trajectory_lines(input_path=str(csv_path), output_path=str(out))

    with pytest.raises(InvalidArgumentError, match="CSV"):
        qgis_trajectory_lines(input_path=str(tmp_path / "t.gpx"), output_path=str(out))
    with pytest.raises(InputFileNotFoundError):
        qgis_trajectory_lines(input_path=str(tmp_path / "missing.csv"), output_path=str(out))
    with pytest.raises(InvalidArgumentError, match="sample_rate"):
        qgis_trajectory_lines(input_path=str(csv_path), output_path=str(out), sample_rate=0)
    with pytest.raises(InvalidArgumentError, match="max_points"):
        qgis_trajectory_lines(
            input_path=str(csv_path), output_path=str(out), max_points=MAX_POINTS + 1
        )


def test_length_and_area_dispatch_measured_files(fake_executor, tmp_path):
    from qgis_mcp_workflows.server import qgis_length_in_zones, qgis_polygon_area

    out = tmp_path / "zones.gpkg"
    fake_executor.responses["length_in_zones"] = {
        "output_path": str(out),
        "n_zones": 23,
        "n_lines": 4,
        "n_with_length": 10,
        "total_length_m": 1500.5,
        "field_name": "length_m",
        "measure_crs": "EPSG:32654",
        "source_crs": "EPSG:4326",
    }
    result = qgis_length_in_zones(
        zones_path="wards.gpkg", lines_path="tracks.gpkg", output_path=str(out)
    )
    command, params = fake_executor.calls[-1]
    assert command == "length_in_zones"
    assert "field_name" not in params
    assert os.path.isabs(params["zones_path"])
    assert os.path.isabs(params["lines_path"])
    assert result.field_name == "length_m"
    assert result.total_length_m == 1500.5
    assert result.measure_crs == "EPSG:32654"
    assert result.source_crs == "EPSG:4326"
    assert result.n_with_length == 10

    fake_executor.responses["polygon_area"] = {
        "output_path": str(out),
        "n_input": 23,
        "n_output": 23,
        "n_with_area": 23,
        "total_area_m2": 9000.0,
        "field_name": "area_m2",
        "measure_crs": "EPSG:32654",
        "source_crs": "EPSG:4326",
    }
    area = qgis_polygon_area(path="wards.gpkg", output_path=str(out))
    assert fake_executor.calls[-1][0] == "polygon_area"
    assert "field_name" not in fake_executor.calls[-1][1]
    assert area.field_name == "area_m2"
    assert area.total_area_m2 == 9000.0
    assert area.n_output == 23

    def no_length(_params):
        raise ExecutorError(
            "length_in_zones",
            length_empty_detail(2, "line", "EPSG:4326", 23, "polygon", "EPSG:4326"),
        )

    fake_executor.responses["length_in_zones"] = no_length
    with pytest.raises(LengthEmptyError, match="Next:") as caught:
        qgis_length_in_zones(
            zones_path="/tmp/wards.gpkg", lines_path="/tmp/tracks.gpkg", output_path=str(out)
        )
    assert "qgis_layer_inspect" in str(caught.value)

    def bad_lines(_params):
        raise ExecutorError(
            "length_in_zones",
            length_geometry_detail("polygon", "EPSG:4326", "point", "EPSG:4326"),
        )

    fake_executor.responses["length_in_zones"] = bad_lines
    with pytest.raises(InvalidArgumentError, match="line"):
        qgis_length_in_zones(
            zones_path="/tmp/wards.gpkg", lines_path="/tmp/pts.gpkg", output_path=str(out)
        )

    def no_crs(_params):
        raise ExecutorError("length_in_zones", length_crs_detail("EPSG:4326"))

    fake_executor.responses["length_in_zones"] = no_crs
    with pytest.raises(LengthCrsError, match="Next:"):
        qgis_length_in_zones(
            zones_path="/tmp/wards.gpkg", lines_path="/tmp/tracks.gpkg", output_path=str(out)
        )

    def no_area(_params):
        raise ExecutorError("polygon_area", area_empty_detail(0, "polygon", "EPSG:4326"))

    fake_executor.responses["polygon_area"] = no_area
    with pytest.raises(AreaEmptyError, match="Next:"):
        qgis_polygon_area(path="/tmp/wards.gpkg", output_path=str(out))

    def area_crs(_params):
        raise ExecutorError("polygon_area", area_crs_detail("unknown"))

    fake_executor.responses["polygon_area"] = area_crs
    with pytest.raises(AreaCrsError, match="Next:"):
        qgis_polygon_area(path="/tmp/wards.gpkg", output_path=str(out))

    def area_geom(_params):
        raise ExecutorError("polygon_area", area_geometry_detail("line", "EPSG:4326"))

    fake_executor.responses["polygon_area"] = area_geom
    with pytest.raises(InvalidArgumentError, match="polygon"):
        qgis_polygon_area(path="/tmp/lines.gpkg", output_path=str(out))

    def missing(_params):
        raise ExecutorError("polygon_area", "LAYER_NOT_FOUND: /tmp/wards.gpkg")

    fake_executor.responses["polygon_area"] = missing
    with pytest.raises(LayerNotFoundError):
        qgis_polygon_area(path="/tmp/wards.gpkg", output_path=str(out))


def test_new_tools_do_not_overwrite_committed_zone_assets(fake_executor, tmp_path):
    from qgis_mcp_workflows.server import (
        qgis_length_in_zones,
        qgis_polygon_area,
        qgis_trajectory_lines,
    )

    csv_path = tmp_path / "trips.csv"
    csv_path.write_text("lon,lat,datetime,trip_id\n", encoding="utf-8")
    for name in ("zones_tokyo23.gpkg", "zones_mesh_l3.gpkg"):
        target = str(REPO / "assets" / name)
        with pytest.raises(InvalidArgumentError, match=name):
            qgis_polygon_area(path="wards.gpkg", output_path=target)
        with pytest.raises(InvalidArgumentError, match=name):
            qgis_length_in_zones(
                zones_path="wards.gpkg", lines_path="tracks.gpkg", output_path=target
            )
        with pytest.raises(InvalidArgumentError, match=name):
            qgis_trajectory_lines(input_path=str(csv_path), output_path=target)
    assert fake_executor.calls == []


def test_results_are_recorded_and_compound_mode_does_not_grow():
    from qgis_mcp_workflows.provenance import WRITTEN_BY_MODEL
    from qgis_mcp_workflows.server import (
        LengthInZonesResult,
        PolygonAreaResult,
        TrajectoryLinesResult,
    )

    lines = TrajectoryLinesResult(
        output_path="/tmp/lines.gpkg",
        n_rows=2,
        n_points=2,
        n_lines=1,
        n_skipped=0,
        n_short=0,
        n_mixed_mode=0,
        crs="EPSG:4326",
        sample_rate=1.0,
        downsampled=False,
    )
    length = LengthInZonesResult(
        output_path="/tmp/len.gpkg",
        n_zones=1,
        n_lines=1,
        n_with_length=1,
        total_length_m=10.0,
        field_name="length_m",
        measure_crs="EPSG:32654",
        source_crs="EPSG:4326",
    )
    area = PolygonAreaResult(
        output_path="/tmp/area.gpkg",
        n_input=1,
        n_output=1,
        n_with_area=1,
        total_area_m2=20.0,
        field_name="area_m2",
        measure_crs="EPSG:32654",
        source_crs="EPSG:4326",
    )
    assert WRITTEN_BY_MODEL["TrajectoryLinesResult"](lines) == ["/tmp/lines.gpkg"]
    assert WRITTEN_BY_MODEL["LengthInZonesResult"](length) == ["/tmp/len.gpkg"]
    assert WRITTEN_BY_MODEL["PolygonAreaResult"](area) == ["/tmp/area.gpkg"]
    compound = (REPO / "src" / "qgis_mcp_workflows" / "compound.py").read_text(encoding="utf-8")
    for name in ("qgis_trajectory_lines", "qgis_length_in_zones", "qgis_polygon_area"):
        assert name not in compound


def _function_body(path: Path, name: str) -> str:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(name)


def test_png_aggregate_and_expression_handlers_stay_put():
    server = REPO / "src" / "qgis_mcp_workflows" / "server.py"
    render = _function_body(server, "qgis_render_trajectory")
    assert "rows = list(reader)" in render
    assert "downsampled = True" in render
    assert "stream_lines" not in render
    assert "qgis_trajectory_lines" not in render
    expression = _function_body(server, "qgis_expression")
    assert "$area" not in expression
    assert "polygon_area" not in expression
    plugin = REPO / "qgis_mcp_workflows_plugin" / "plugin.py"
    aggregate = _function_body(plugin, "aggregate_to_zones")
    assert "length_m" not in aggregate
    assert "intersection(" not in aggregate
    expression_handler = _function_body(plugin, "apply_expression")
    assert "plan_buffer" not in expression_handler
    assert "area_m2" not in expression_handler


def test_a_non_utf8_body_is_an_encoding_error_not_sample_rate(fake_executor, tmp_path):
    import io

    from qgis_mcp_workflows.server import _csv_fieldnames, qgis_trajectory_lines

    csv_path = tmp_path / "trips.csv"
    header = b"lon,lat,datetime,trip_id\n"
    row = b"139.7,35.6,2020-01-01 00:00:00,trip\n"
    # Past the first decode buffer, so the ASCII header check does not see the byte.
    padding = row * ((io.DEFAULT_BUFFER_SIZE // len(row)) + 2)
    csv_path.write_bytes(header + padding + b"\xff\n")
    assert _csv_fieldnames(str(csv_path), "qgis_trajectory_lines") == [
        "lon",
        "lat",
        "datetime",
        "trip_id",
    ]
    with pytest.raises(UnicodeError), csv_path.open(encoding="utf-8-sig", newline="") as handle:
        handle.read()
    detail = encoding_detail(str(csv_path))
    assert detail.startswith("TRAJECTORY_LINES_ENCODING:")
    assert "sample_rate" not in detail
    assert "TRAJECTORY_LINES_ARG" not in detail
    out = tmp_path / "lines.gpkg"

    def fail(_params):
        raise ExecutorError("trajectory_lines", detail)

    fake_executor.responses["trajectory_lines"] = fail
    with pytest.raises(InvalidArgumentError, match="UTF-8") as caught:
        qgis_trajectory_lines(input_path=str(csv_path), output_path=str(out))
    text = str(caught.value)
    assert "sample_rate" not in text
    assert "Next:" in text
    assert "UTF-8" in text
    body = _function_body(REPO / "qgis_mcp_workflows_plugin" / "plugin.py", "trajectory_lines")
    handler = body[body.index("except UnicodeError"): body.index("if not built")]
    assert "encoding_detail(input_path)" in handler
    assert "arg_detail" not in handler


def test_clip_writes_a_shared_edge_and_erase_still_drops_a_leftover_line():
    from qgis_mcp_workflows_plugin.geometry import keep_single_part

    # A polygon that only shares a boundary comes back as a line. Clip writes it.
    assert keep_single_part(False, False) is True
    # Erase drops that line so it is not stored on a polygon layer.
    assert keep_single_part(False, True) is False
    assert keep_single_part(True, True) is True
    assert keep_single_part(True, False) is True
    assert keep_single_part(None, True) is True
    plugin = REPO / "qgis_mcp_workflows_plugin" / "plugin.py"
    clip = _function_body(plugin, "clip")
    erase = _function_body(plugin, "erase")
    helper = _function_body(plugin, "_same_type_parts")
    assert "_same_type_parts(cut, geom_type)" in clip
    assert "drop_other_type" not in clip
    assert "drop_other_type=True" in erase
    assert "keep_single_part" in helper


def test_plugin_handlers_measure_without_iface_or_processing():
    plugin = REPO / "qgis_mcp_workflows_plugin" / "plugin.py"
    source = plugin.read_text(encoding="utf-8")
    table = source[source.find("handlers = {") : source.find("handler = handlers.get")]
    expected = {
        "trajectory_lines": ("stream_lines", "fromPolylineXY"),
        "length_in_zones": ("plan_buffer", "intersection", "sum_zone_length", "map_length_m"),
        "polygon_area": ("plan_buffer", "map_area_m2"),
    }
    for name, needles in expected.items():
        body = _function_body(plugin, name)
        assert "self.iface" not in body
        assert "processing.run" not in body
        assert "native:" not in body
        assert "$area" not in body
        assert f'"{name}"' in table
        for needle in needles:
            assert needle in body
        if name == "length_in_zones":
            assert "map_length_m(inter.length()" in body
            assert ".length()" not in body.replace("inter.length()", "")
        if name == "polygon_area":
            assert "QgsExpression" not in body

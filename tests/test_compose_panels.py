"""Tests for qgis_compose_panels — FakeExecutor, no QGIS (TASK-22).

The server reads the CSV, decides every colour scale and its ticks, and sends
the plugin finished panels and groups; these tests lock that half down. The
drawing half is covered live in tests/test_panels_live.py.
"""

from __future__ import annotations

import os

import pytest

from qgis_mcp_workflows import provenance
from qgis_mcp_workflows.errors import (
    ExecutorError,
    FieldNotFoundError,
    InputFileNotFoundError,
    InvalidArgumentError,
    JoinError,
    LayerNotFoundError,
    PluginOutdatedError,
)
from qgis_mcp_workflows.panels import GroupScale, group_scales, log_ticks, ticks
from qgis_mcp_workflows.server import qgis_compose_panels

COLUMNS = {"a": [0.1, 0.2], "b": [0.3, 0.4], "c": [1.0, 2.0], "d": [3.0, 8.0]}


def _layer_keys(*keys):
    """A get_field_values reply: the zones layer's join keys as text."""
    return {"values": sorted(keys)}


@pytest.fixture(autouse=True)
def zones_layer(fake_executor):
    """Every test's zones layer carries 13101 and 13102 unless it says otherwise."""
    fake_executor.responses["get_field_values"] = _layer_keys("13101", "13102")
    return fake_executor


def _rendered(fake_executor):
    return [c for c, _ in fake_executor.calls if c == "compose_panels"]


@pytest.fixture
def csv_path(tmp_path):
    path = tmp_path / "shares.csv"
    lines = ["zone_id,a,b,c,d"]
    for i, key in enumerate(("13101", "13102")):
        lines.append(",".join([key] + [str(COLUMNS[c][i]) for c in "abcd"]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _plugin_result(params):
    n = len(params["panels"])
    return {
        "output_path": params["output_path"], "format": "png", "n_panels": n, "n_layers": n,
        "items": [f"panel:{i}" for i in range(n)], "page_size_mm": [160.0, 140.0], "fonts_missing": [],
        "n_matched": 2, "n_unmatched": 0, "panel_boxes_mm": [[0.0, 0.0, 10.0, 10.0]] * n,
        "colorbar_boxes_mm": [[12.0, 0.0, 3.5, 10.0]] * len(params["groups"]),
    }


def _call(csv_path, tmp_path, **overrides):
    args = {"zones_path": str(tmp_path / "zones.gpkg"), "value_csv": csv_path, "value_fields": list("abcd"),
            "rows": 2, "cols": 2, "output_path": str(tmp_path / "fig.png")}
    args.update(overrides)
    return qgis_compose_panels(**args)


def test_dispatches_one_panel_per_column_with_row_scales(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    _call(csv_path, tmp_path)
    command, params = fake_executor.calls[-1]
    assert command == "compose_panels"
    for i, field in enumerate("abcd"):
        assert params["panels"][i]["values"] == dict(zip(("13101", "13102"), COLUMNS[field], strict=True))
    assert [p["group"] for p in params["panels"]] == [0, 0, 1, 1]
    scales = group_scales([COLUMNS[c] for c in "abcd"], 2, 2, "row", None, 100.0)
    assert [g["ticks"] for g in params["groups"]] == [[list(t) for t in ticks(s, 5, ".3g")] for s in scales]
    assert [g["palette"] for g in params["groups"]] == ["YlOrRd", "YlOrRd"]
    assert params["colorbar_position"] == "right"


def test_column_scales_put_one_bar_under_each_column(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    _call(csv_path, tmp_path, share_scale="column", palettes=["Reds", "Blues"], colorbar_labels=["Share"])
    params = fake_executor.calls[-1][1]
    assert [p["group"] for p in params["panels"]] == [0, 1, 0, 1]
    assert [g["palette"] for g in params["groups"]] == ["Reds", "Blues"]
    assert [g["label"] for g in params["groups"]] == ["Share", "Share"]
    assert params["colorbar_position"] == "bottom"


@pytest.mark.parametrize("overrides", [
    {"value_fields": list("abc")},
    {"rows": 0, "cols": 2, "value_fields": []},
    {"row_labels": ["Origins"]},
    {"column_titles": ["Simulated", "Observed", "Extra"]},
    {"palettes": ["Reds", "Blues", "Greens"]},
    {"colorbar_labels": ["a", "b", "c"]},
    {"tick_format": "q"},
    {"tick_format": "{0}"},
    {"n_ticks": 1},
    {"cap_percentile": 0},
    {"cap_percentile": 101},
    {"output_path": "x.jpg"},
    {"extent": [139.0, 35.0, 139.1]},
], ids=lambda o: ",".join(o))
def test_argument_errors_are_refused(fake_executor, csv_path, tmp_path, overrides):
    with pytest.raises(InvalidArgumentError, match="Next:"):
        _call(csv_path, tmp_path, **overrides)
    assert fake_executor.calls == []


def test_a_vmin_above_the_data_is_refused(fake_executor, csv_path, tmp_path):
    # Row 0 tops out at 0.4: a scale from 0.5 down to 0.4 would run backwards.
    with pytest.raises(InvalidArgumentError, match=r"vmin.*row 0.*Next:"):
        _call(csv_path, tmp_path, vmin=0.5)
    assert _rendered(fake_executor) == []


def test_a_missing_csv_column_is_named(fake_executor, csv_path, tmp_path):
    with pytest.raises(FieldNotFoundError, match="'e'"):
        _call(csv_path, tmp_path, value_fields=list("abce"))


def test_blank_and_nan_cells_stay_out_of_the_scale(fake_executor, tmp_path):
    path = tmp_path / "gaps.csv"
    path.write_text("zone_id,v\n1,0.5\n2,\n3,nan\n4,x\n5,inf\n6,2.0\n", encoding="utf-8")
    fake_executor.responses["get_field_values"] = _layer_keys(*"123456")
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(str(path), tmp_path, value_fields=["v"], rows=1, cols=1)
    params = fake_executor.calls[-1][1]
    assert params["panels"][0]["values"] == {"1": 0.5, "6": 2.0}
    assert (result.groups[0].vmin, result.groups[0].vmax) == (0.0, 2.0)


def test_a_csv_that_is_not_utf8_is_refused(fake_executor, tmp_path):
    # Japanese CSVs are often CP932; the open() error would reach the client untyped.
    path = tmp_path / "cp932.csv"
    path.write_bytes("zone_id,name,v\n13101,千代田区,1.0\n".encode("cp932"))
    with pytest.raises(InvalidArgumentError, match=r"UTF-8.*Next:"):
        _call(str(path), tmp_path, value_fields=["v"], rows=1, cols=1)
    assert fake_executor.calls == []


def test_repeated_keys_are_refused(fake_executor, tmp_path):
    # One row per OD pair would otherwise keep each zone's last row and draw a wrong map.
    path = tmp_path / "long.csv"
    path.write_text("zone_id,v\n13101,1.0\n13102,2.0\n13101,3.0\n", encoding="utf-8")
    with pytest.raises(InvalidArgumentError, match=r"13101.*one row per zone.*Next:"):
        _call(str(path), tmp_path, value_fields=["v"], rows=1, cols=1)
    assert fake_executor.calls == []


def test_a_single_panel_works(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(csv_path, tmp_path, value_fields=["a"], rows=1, cols=1, share_scale="all")
    params = fake_executor.calls[-1][1]
    assert len(params["panels"]) == 1 and len(params["groups"]) == 1
    assert result.n_panels == 1 and result.groups[0].panels == [0]


def test_the_result_reports_scales_and_is_a_written_file(fake_executor, csv_path, tmp_path):
    def written(params):
        with open(params["output_path"], "wb") as f:
            f.write(b"\x89PNG")
        return _plugin_result(params)

    fake_executor.responses["compose_panels"] = written
    result = _call(csv_path, tmp_path, cap_percentile=50)
    assert result.groups[1].capped and result.groups[1].data_max == 8.0
    assert result.groups[1].vmax == pytest.approx(2.5)
    assert provenance.written_files(result) == [provenance.normalise(result.output_path)]
    assert (result.n_csv_keys_unmatched, result.csv_keys_unmatched_sample) == (0, [])


def _one_panel_csv(tmp_path, body):
    path = tmp_path / "one.csv"
    path.write_text("zone_id,v\n" + body, encoding="utf-8")
    return str(path)


def test_csv_keys_the_layer_lacks_stay_out_of_the_scale(fake_executor, tmp_path):
    # A total row and a negative key from another zone system: neither is drawn,
    # so neither may move vmin, vmax or data_max (review of PR #38).
    csv = _one_panel_csv(tmp_path, "13101,0.2\n13102,0.4\nTOTAL,1.0\n99999,-0.5\n88888,\n")
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(csv, tmp_path, value_fields=["v"], rows=1, cols=1)
    assert fake_executor.calls[0] == ("get_field_values",
                                      {"path": os.path.abspath(str(tmp_path / "zones.gpkg")), "field": "zone_id"})
    assert fake_executor.calls[-1][1]["panels"][0]["values"] == {"13101": 0.2, "13102": 0.4}
    group = result.groups[0]
    assert (group.vmin, group.vmax, group.data_max, group.capped) == (0.0, 0.4, 0.4, False)
    assert result.n_csv_keys_unmatched == 3
    assert result.csv_keys_unmatched_sample == ["88888", "99999", "TOTAL"]


def test_the_cap_percentile_is_taken_over_drawn_zones_only(fake_executor, tmp_path):
    fake_executor.responses["get_field_values"] = _layer_keys("1", "2", "3")
    csv = _one_panel_csv(tmp_path, "1,1.0\n2,2.0\n3,3.0\nTOTAL,100.0\n")
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(csv, tmp_path, value_fields=["v"], rows=1, cols=1, cap_percentile=50)
    assert result.groups[0].vmax == pytest.approx(2.0)  # 2.5 if TOTAL counted
    assert result.groups[0].data_max == 3.0


def test_the_unmatched_sample_holds_at_most_five_keys(fake_executor, tmp_path):
    csv = _one_panel_csv(tmp_path, "13101,0.2\n" + "".join(f"9{i},1.0\n" for i in range(7)))
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(csv, tmp_path, value_fields=["v"], rows=1, cols=1)
    assert result.n_csv_keys_unmatched == 7
    assert result.csv_keys_unmatched_sample == ["90", "91", "92", "93", "94"]


def test_a_csv_with_no_key_on_the_layer_is_refused_before_rendering(fake_executor, tmp_path):
    fake_executor.responses["get_field_values"] = _layer_keys("13101", "13102")
    csv = _one_panel_csv(tmp_path, "13101.0,0.2\n13102.0,0.4\n")
    with pytest.raises(JoinError, match=r"JOIN_NO_MATCH on zone_id.*13101\.0.*13101'.*Next:"):
        _call(csv, tmp_path, value_fields=["v"], rows=1, cols=1)
    assert _rendered(fake_executor) == []


def test_a_plugin_without_get_field_values_says_to_restart_qgis(fake_executor, csv_path, tmp_path):
    def old_plugin(params):
        raise ExecutorError("get_field_values", "Unknown command type: get_field_values")

    fake_executor.responses["get_field_values"] = old_plugin
    with pytest.raises(ExecutorError, match=r"older than this server.*Next: restart QGIS"):
        _call(csv_path, tmp_path)
    assert _rendered(fake_executor) == []


def test_a_group_left_without_values_renders_and_is_flagged(fake_executor, tmp_path, caplog):
    # Codex review of TASK-24; North 2026-11-10 chose "render and flag": row 0's only
    # numbers sit on TOTAL, so after filtering its scale has nothing behind it.
    path = tmp_path / "rows.csv"
    path.write_text("zone_id,a,b,c,d\n13101,,,1.0,2.0\n13102,,,3.0,4.0\nTOTAL,9.0,9.0,9.0,9.0\n",
                    encoding="utf-8")
    fake_executor.responses["compose_panels"] = _plugin_result
    with caplog.at_level("WARNING", logger="QgisMcpWorkflowsServer"):
        result = _call(str(path), tmp_path)
    assert _rendered(fake_executor) == ["compose_panels"]
    assert [g.empty for g in result.groups] == [True, False]
    assert result.groups[1].data_max == 4.0
    assert "row 0" in caplog.text and "no value" in caplog.text


def test_the_old_plugin_check_matches_the_plugins_own_words():
    # _layer_join_keys spots an old plugin by this text; the plugin is a separate package, so pin it here.
    from tests.plugin_contract import PLUGIN_PATH

    assert '"message": f"Unknown command type: {cmd_type}"' in PLUGIN_PATH.read_text(encoding="utf-8")


def test_keys_on_the_layer_without_any_number_are_refused_before_rendering(fake_executor, tmp_path):
    # Review of TASK-24: keys match, but every cell is blank, so no zone has a value to draw.
    csv = _one_panel_csv(tmp_path, "13101,\n13102,x\nTOTAL,5.0\n")
    with pytest.raises(InvalidArgumentError, match=r"no number for any zone on the layer.*'v'.*Next:"):
        _call(csv, tmp_path, value_fields=["v"], rows=1, cols=1)
    assert _rendered(fake_executor) == []


def _diff_csv(tmp_path):
    path = tmp_path / "diff.csv"
    path.write_text(
        "zone_id,sim,obs\n13101,0.4,0.1\n13102,0.2,0.5\nTOTAL,9,1\n",
        encoding="utf-8",
    )
    return str(path)


def test_a_difference_column_is_joined_into_the_panels(fake_executor, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(
        _diff_csv(tmp_path), tmp_path, value_fields=["sim", "diff"], rows=1, cols=2,
        difference_columns=["diff = sim - obs"],
    )
    params = fake_executor.calls[-1][1]
    assert params["panels"][0]["values"] == {"13101": 0.4, "13102": 0.2}
    # TOTAL is not a zone, so 8 does not enter the scale. 13102 is 0.2 - 0.5.
    diff = params["panels"][1]["values"]
    assert set(diff) == {"13101", "13102"}
    assert diff["13101"] == pytest.approx(0.3)
    assert diff["13102"] == pytest.approx(-0.3)
    assert "extents" not in params
    assert result.difference_columns == ["diff"]
    assert result.panel_extents is None
    assert result.groups[0].data_max == 0.4
    assert result.groups[0].vmin == -0.3


def test_a_blank_operand_stays_out_of_the_difference(fake_executor, tmp_path):
    path = tmp_path / "gap.csv"
    path.write_text("zone_id,sim,obs\n13101,0.4,0.1\n13102,0.8,\n", encoding="utf-8")
    fake_executor.responses["compose_panels"] = _plugin_result
    _call(
        str(path), tmp_path, value_fields=["sim", "diff"], rows=1, cols=2,
        difference_columns=['"diff" = "sim" - "obs"'],
    )
    panels = fake_executor.calls[-1][1]["panels"]
    assert panels[0]["values"]["13102"] == 0.8
    assert "13102" not in panels[1]["values"]
    assert panels[1]["values"]["13101"] == pytest.approx(0.3)


@pytest.mark.parametrize("kwargs,match", [
    ({"difference_columns": ['"share" = "sim" / sum("sim")']}, r"name = left - right.*qgis_expression"),
    ({"difference_columns": ["sim = sim - obs"]}, r"already a CSV column"),
    ({"difference_columns": ["diff = sim - missing"]}, r"missing"),
    ({"difference_columns": ["diff = sim - obs"], "value_fields": ["sim"], "rows": 1, "cols": 1},
     r"not a panel"),
], ids=["expression", "collision", "operand", "unused"])
def test_bad_difference_columns_are_refused(fake_executor, tmp_path, kwargs, match):
    with pytest.raises((InvalidArgumentError, FieldNotFoundError), match=match):
        _call(_diff_csv(tmp_path), tmp_path, **kwargs)
    assert fake_executor.calls == []


def test_panel_extents_are_one_box_per_panel(fake_executor, csv_path, tmp_path):
    def rendered(params):
        body = _plugin_result(params)
        body["extents_applied"] = True
        return body

    boxes = [[139.0, 35.6, 139.8, 35.8], [139.1, 35.5, 139.9, 35.7],
             [139.0, 35.4, 139.7, 35.6], [139.2, 35.5, 139.6, 35.8]]
    fake_executor.responses["compose_panels"] = rendered
    result = _call(csv_path, tmp_path, panel_extents=boxes)
    params = fake_executor.calls[-1][1]
    assert params["extents"] == boxes
    assert params["extent"] is None
    assert result.panel_extents == boxes


def test_panel_extents_and_a_shared_extent_are_refused(fake_executor, csv_path, tmp_path):
    with pytest.raises(InvalidArgumentError, match=r"extent and panel_extents.*Next:"):
        _call(csv_path, tmp_path, extent=[139.0, 35.0, 140.0, 36.0],
              panel_extents=[[139.0, 35.0, 140.0, 36.0]])
    assert fake_executor.calls == []


@pytest.mark.parametrize("boxes", [
    [[139.0, 35.0, 140.0, 36.0]],
    [[140.0, 35.0, 139.0, 36.0], [0, 0, 1, 1], [0, 0, 1, 1], [0, 0, 1, 1]],
    [[139.0, 35.0, 140.0, "x"], [0, 0, 1, 1], [0, 0, 1, 1], [0, 0, 1, 1]],
    [[0, 0, 1, 1], [0, 1.0, 1.0, 1.0], [0, 0, 1, 1], [0, 0, 1, 1]],
], ids=["length", "order", "text", "flat-y"])
def test_a_bad_panel_extent_is_refused(fake_executor, csv_path, tmp_path, boxes):
    with pytest.raises(InvalidArgumentError, match=r"panel_extents.*Next:"):
        _call(csv_path, tmp_path, panel_extents=boxes)
    assert fake_executor.calls == []


def test_an_old_plugin_that_ignores_panel_extents_is_outdated(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    boxes = [[0.0, 0.0, 1.0, 1.0]] * 4
    with pytest.raises(PluginOutdatedError, match="Next:"):
        _call(csv_path, tmp_path, panel_extents=boxes)


def test_other_plugin_errors_from_get_field_values_pass_through(fake_executor, csv_path, tmp_path):
    def missing_field(params):
        raise ExecutorError("get_field_values", "Field 'zone_id' not found on the layer. Next: pass join_field")

    fake_executor.responses["get_field_values"] = missing_field
    with pytest.raises(ExecutorError, match=r"Field 'zone_id' not found"):
        _call(csv_path, tmp_path)


def _log_csv(tmp_path, rows):
    path = tmp_path / "log.csv"
    path.write_text("zone_id,a,b\n" + "".join(f"{key},{a},{b}\n" for key, a, b in rows), encoding="utf-8")
    return str(path)


def test_log_scale_dispatches_log10_values_and_reports_real_units(fake_executor, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    csv = _log_csv(tmp_path, [("13101", "0.1", "1.0"), ("13102", "0", "10.0")])
    result = _call(csv, tmp_path, value_fields=["a", "b"], rows=1, cols=2, scale="log")
    params = fake_executor.calls[-1][1]
    assert params["panels"][0]["values"] == pytest.approx({"13101": -1.0})
    assert params["panels"][1]["values"] == pytest.approx({"13101": 0.0, "13102": 1.0})
    group = params["groups"][0]
    assert (group["vmin"], group["vmax"]) == pytest.approx((-1.0, 1.0))
    scale = GroupScale(vmin=0.1, vmax=10.0, data_max=10.0, capped=False, panels=(0, 1))
    assert group["ticks"] == [list(t) for t in log_ticks(scale, 5, ".3g")]
    assert [label for _, label in group["ticks"]] == ["0.1", "1", "10"]
    assert result.groups[0].scale == "log"
    assert (result.groups[0].vmin, result.groups[0].vmax) == pytest.approx((0.1, 10.0))
    assert result.log_dropped == [1, 0]


def test_log_refuses_difference_columns_and_nonpositive_vmin(fake_executor, csv_path, tmp_path):
    with pytest.raises(InvalidArgumentError, match=r"log.*difference.*Next:"):
        _call(csv_path, tmp_path, value_fields=["a", "b", "c", "e"], difference_columns=["e = a - b"],
              scale="log")
    with pytest.raises(InvalidArgumentError, match=r"vmin.*log.*Next:"):
        _call(csv_path, tmp_path, scale="log", vmin=0)
    assert _rendered(fake_executor) == []


def test_log_refuses_a_group_with_no_positive_value(fake_executor, tmp_path):
    csv = _log_csv(tmp_path, [("13101", "1.0", "0"), ("13102", "2.0", "0")])
    with pytest.raises(InvalidArgumentError, match=r"row 1.*no positive.*Next:"):
        _call(csv, tmp_path, value_fields=["a", "b"], rows=2, cols=1, scale="log")
    assert _rendered(fake_executor) == []


def test_a_panel_without_positive_values_renders_in_a_mixed_log_group(fake_executor, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    csv = _log_csv(tmp_path, [("13101", "1.0", "0"), ("13102", "2.0", "-3")])
    result = _call(csv, tmp_path, value_fields=["a", "b"], rows=1, cols=2, scale="log")
    assert fake_executor.calls[-1][1]["panels"][1]["values"] == {}
    assert result.log_dropped == [0, 2]


def _boundary_file(tmp_path, name="wards.gpkg"):
    path = tmp_path / name
    path.write_bytes(b"SQLite format 3\x00")
    return str(path)


def test_boundaries_are_dispatched_and_echoed(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = lambda p: {**_plugin_result(p), "n_boundaries": 1}
    wards = _boundary_file(tmp_path)
    _call(csv_path, tmp_path, boundary_paths=[wards], boundary_width_mm=0.5, boundary_color="#111111")
    params = fake_executor.calls[-1][1]
    assert params["boundary_paths"] == [os.path.abspath(wards)]
    assert (params["boundary_width_mm"], params["boundary_color"]) == (0.5, "#111111")


def test_boundaries_stay_out_of_a_call_without_them(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    _call(csv_path, tmp_path)
    assert "boundary_paths" not in fake_executor.calls[-1][1]


def test_a_missing_boundary_file_is_refused_before_drawing(fake_executor, csv_path, tmp_path):
    with pytest.raises(InputFileNotFoundError, match="boundary_paths"):
        _call(csv_path, tmp_path, boundary_paths=[str(tmp_path / "nope.gpkg")])
    assert _rendered(fake_executor) == []


def test_an_old_plugin_that_ignores_boundaries_is_reported(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    with pytest.raises(PluginOutdatedError):
        _call(csv_path, tmp_path, boundary_paths=[_boundary_file(tmp_path)])


def test_boundary_layer_errors_keep_their_hint(fake_executor, csv_path, tmp_path):
    wards = _boundary_file(tmp_path)

    def unreadable(params):
        raise ExecutorError("compose_panels", f"BOUNDARY_UNREADABLE: {params['boundary_paths'][0]}")

    fake_executor.responses["compose_panels"] = unreadable
    with pytest.raises(LayerNotFoundError, match=r"wards.gpkg"):
        _call(csv_path, tmp_path, boundary_paths=[wards])

    def points(params):
        raise ExecutorError("compose_panels", "BOUNDARY_LAYER: x.geojson is a point layer; boundaries are "
                                              "lines or polygons. Next: pass a line or polygon file")

    fake_executor.responses["compose_panels"] = points
    with pytest.raises(InvalidArgumentError, match=r"point layer.*Next:"):
        _call(csv_path, tmp_path, boundary_paths=[wards])


def test_map_crs_is_normalised_and_echoed(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = lambda p: {**_plugin_result(p), "map_crs": p["map_crs"]}
    result = _call(csv_path, tmp_path, map_crs=6677)
    assert fake_executor.calls[-1][1]["map_crs"] == "EPSG:6677"
    assert result.map_crs == "EPSG:6677"


def test_map_crs_stays_out_of_a_call_without_it(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    result = _call(csv_path, tmp_path)
    assert "map_crs" not in fake_executor.calls[-1][1]
    assert result.map_crs is None


def test_an_empty_map_crs_is_refused(fake_executor, csv_path, tmp_path):
    with pytest.raises(InvalidArgumentError, match=r"map_crs.*Next:"):
        _call(csv_path, tmp_path, map_crs="  ")
    assert _rendered(fake_executor) == []


def test_an_old_plugin_that_ignores_map_crs_is_reported(fake_executor, csv_path, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    with pytest.raises(PluginOutdatedError):
        _call(csv_path, tmp_path, map_crs="EPSG:6677")


def test_an_invalid_map_crs_keeps_its_hint(fake_executor, csv_path, tmp_path):
    def invalid(params):
        raise ExecutorError("compose_panels", "MAP_CRS: EPSG:99999 is not a valid CRS. "
                                              "Next: pass an EPSG code such as EPSG:6677")

    fake_executor.responses["compose_panels"] = invalid
    with pytest.raises(InvalidArgumentError, match=r"EPSG:99999.*EPSG:6677.*Next:"):
        _call(csv_path, tmp_path, map_crs="EPSG:99999")


def test_log_counts_non_finite_values_as_dropped(fake_executor, tmp_path):
    fake_executor.responses["compose_panels"] = _plugin_result
    csv = _log_csv(tmp_path, [("13101", "0.1", "1.0"), ("13102", "inf", "10.0")])
    result = _call(csv, tmp_path, value_fields=["a", "b"], rows=1, cols=2, scale="log")
    assert result.log_dropped == [1, 0]


@pytest.mark.parametrize(("given", "sent"), [("6677", "EPSG:6677"), ("epsg:6677", "EPSG:6677"),
                                             ("ESRI:54030", "ESRI:54030")])
def test_map_crs_accepts_authority_codes(fake_executor, csv_path, tmp_path, given, sent):
    fake_executor.responses["compose_panels"] = lambda p: {**_plugin_result(p), "map_crs": p["map_crs"]}
    _call(csv_path, tmp_path, map_crs=given)
    assert fake_executor.calls[-1][1]["map_crs"] == sent


@pytest.mark.parametrize("given", ["+proj=longlat +nadgrids=https://example.org/g.tif", "EPSG:6677 +x",
                                   "C:/grids/x.gsb", "PROJCS[\"x\"]", "EPSG:"])
def test_map_crs_refuses_anything_but_an_authority_code(fake_executor, csv_path, tmp_path, given):
    with pytest.raises(InvalidArgumentError, match=r"map_crs.*EPSG:6677.*Next:"):
        _call(csv_path, tmp_path, map_crs=given)
    assert _rendered(fake_executor) == []


def test_too_many_boundary_files_are_refused(fake_executor, csv_path, tmp_path):
    files = [_boundary_file(tmp_path, f"b{i}.gpkg") for i in range(9)]
    with pytest.raises(InvalidArgumentError, match=r"boundary_paths.*8.*Next:"):
        _call(csv_path, tmp_path, boundary_paths=files)
    assert _rendered(fake_executor) == []

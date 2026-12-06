"""Shared scale groups and colour-bar ticks for qgis_compose_panels (TASK-22).

Pure math, server side: the plugin only colours and draws what these decide.
"""

from __future__ import annotations

import pytest

from qgis_mcp_workflows.panels import (
    GroupScale,
    group_scales,
    log_ticks,
    panel_group,
    parse_difference_columns,
    percentile,
    split_positive,
    subtract_columns,
    ticks,
)


def _scale(vmin, vmax, capped=False):
    return GroupScale(vmin=vmin, vmax=vmax, data_max=vmax, capped=capped, panels=(0,))


def test_log_ticks_fall_on_decades():
    got = log_ticks(_scale(0.001, 1.0), 5, ".2g")
    assert [label for _, label in got] == ["0.001", "0.01", "0.1", "1"]
    assert [pos for pos, _ in got] == pytest.approx([0.0, 1 / 3, 2 / 3, 1.0], abs=1e-12)


def test_log_ticks_fall_back_to_log_spacing_inside_one_decade():
    assert [label for _, label in log_ticks(_scale(2.0, 8.0), 3, ".2g")] == ["2", "4", "8"]


def test_log_ticks_mark_a_capped_top():
    got = log_ticks(_scale(0.01, 0.9, capped=True), 5, ".2g")
    assert [label for _, label in got] == ["0.01", "0.1", "≥ 0.9"]
    assert [pos for pos, _ in got] == pytest.approx([0.0, 0.5117, 1.0], abs=1e-4)


def test_log_ticks_flat_group_has_one_tick():
    assert log_ticks(_scale(0.5, 0.5), 5, ".2g") == [(0.0, "0.5")]


def test_group_scales_log_starts_at_the_smallest_value():
    log = group_scales([[0.01, 0.1], [1.0]], 1, 2, "row", None, 100.0, scale="log")
    assert (log[0].vmin, log[0].vmax) == (0.01, 1.0)
    linear = group_scales([[0.01, 0.1], [1.0]], 1, 2, "row", None, 100.0)
    assert linear[0].vmin == 0.0


def test_split_positive_drops_zero_negative_and_nonfinite():
    assert split_positive({"a": 0.0, "b": -1.0, "c": 2.0, "d": float("inf")}) == ({"c": 2.0}, 3)


def test_panel_group_by_row_column_and_all():
    assert [panel_group(i, 2, 2, "row") for i in range(4)] == [0, 0, 1, 1]
    assert [panel_group(i, 2, 2, "column") for i in range(4)] == [0, 1, 0, 1]
    assert {panel_group(i, 2, 2, "all") for i in range(4)} == {0}


def test_percentile_matches_numpy_linear():
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([0, 10], 98) == pytest.approx(9.8)
    assert percentile([5], 98) == 5


def test_row_groups_share_one_capped_scale():
    cols = [[0, 1, 2, 100], [0, 1, 2, 3], [0, 4], [0, 8]]  # 2 x 2, row-major
    a, b = group_scales(cols, 2, 2, "row", None, 98)
    assert a.panels == (0, 1) and b.panels == (2, 3)
    assert a.vmin == 0 and a.vmax == pytest.approx(percentile([0, 1, 2, 100, 0, 1, 2, 3], 98))
    assert a.capped and a.data_max == 100
    assert b.vmax == pytest.approx(percentile([0, 4, 0, 8], 98)) and b.capped


def test_vmin_defaults_to_zero_or_the_negative_minimum():
    assert group_scales([[2, 3]], 1, 1, "all", None, 100)[0].vmin == 0
    assert group_scales([[-2, 3]], 1, 1, "all", None, 100)[0].vmin == -2


def test_ticks_mark_a_capped_top():
    s = GroupScale(vmin=0.0, vmax=0.04, data_max=0.09, capped=True, panels=(0,))
    assert ticks(s, 3, ".0%") == [(0.0, "0%"), (0.5, "2%"), (1.0, "≥ 4%")]


def test_a_flat_group_has_one_tick():
    s = group_scales([[0, 0], [0, 0]], 1, 2, "row", None, 100)[0]
    assert s.vmin == s.vmax == 0 and ticks(s, 5, ".1f") == [(0.0, "0.0")]
    assert not s.empty  # flat is not empty: its zones have values, all zero


def test_a_difference_column_parses_bare_and_quoted_names():
    one = parse_difference_columns(['diff = sim - obs'])
    assert (one[0].name, one[0].left, one[0].right) == ("diff", "sim", "obs")
    quoted = parse_difference_columns(['"net flux" = "sim share" - "obs share"'])
    assert (quoted[0].name, quoted[0].left, quoted[0].right) == ("net flux", "sim share", "obs share")
    assert parse_difference_columns(None) == []
    assert parse_difference_columns([]) == []


@pytest.mark.parametrize("entry", [
    "sim + obs",
    '"share" = "trips" / sum("trips")',
    "diff = sim",
    " = sim - obs",
    3,
])
def test_a_difference_that_is_not_subtraction_is_refused(entry):
    with pytest.raises(ValueError, match=r"name = left - right"):
        parse_difference_columns([entry])


def test_a_difference_name_cannot_be_repeated():
    with pytest.raises(ValueError, match="diff"):
        parse_difference_columns(["diff = sim - obs", "diff = a - b"])


def test_subtraction_drops_a_zone_missing_either_column():
    diff = subtract_columns({"13101": 0.4, "13102": 0.8}, {"13101": 0.1})
    assert set(diff) == {"13101"}
    assert diff["13101"] == pytest.approx(0.3)


def test_a_group_without_values_is_flagged_empty():
    # TASK-24 (North 2026-11-10: render and flag): row 0 has no value at all, row 1 does.
    empty, full = group_scales([[], [], [1.0], [2.0]], 2, 2, "row", None, 100)
    assert empty.empty and not full.empty
    assert (empty.vmin, empty.vmax, empty.data_max, empty.capped) == (0.0, 0.0, 0.0, False)


def test_a_capped_flat_scale_keeps_its_top_mark():
    # Codex 2026-12-06: values [1, 1, 100] capped at the 50th percentile give vmin = vmax = 1 but
    # saturate everything above 1, so the single tick must read "≥ 1", linear or log.
    capped_flat = GroupScale(vmin=1.0, vmax=1.0, data_max=100.0, capped=True, panels=(0,))
    assert log_ticks(capped_flat, 5, ".3g") == [(0.0, "≥ 1")]
    assert ticks(capped_flat, 5, ".3g") == [(0.0, "≥ 1")]

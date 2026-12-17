"""Key joins, field summaries, nearest picks, and CSV URIs. No QGIS."""

from __future__ import annotations

import math

import pytest

from qgis_mcp_workflows_plugin.tableops import (
    DISTINCT_CAP,
    PAIR_LIMIT,
    SUMMARY_LIST_LIMIT,
    SummaryTooMany,
    as_number,
    attr_join_empty_detail,
    delimited_csv_uri,
    erase_crs_detail,
    erase_keeps_all,
    erase_mask_detail,
    join_key,
    joined_names,
    match_keys,
    pairs_exceed,
    pick_nearest,
    raster_sample_action,
    sample_keys,
    summarize_numeric,
    summarize_values,
    table_index,
)


def test_csv_uri_accepts_windows_and_macos_paths():
    windows = delimited_csv_uri(r"C:\Users\me\zones.csv")
    assert windows == "file:///C:/Users/me/zones.csv?delimiter=,&detectTypes=no&geomType=none"
    mac = delimited_csv_uri("/Users/me/zones.csv")
    assert mac == "file:///Users/me/zones.csv?delimiter=,&detectTypes=no&geomType=none"
    spaced = delimited_csv_uri(r"C:\Users\me\My Documents\zones.csv")
    assert spaced == (
        "file:///C:/Users/me/My%20Documents/zones.csv?delimiter=,&detectTypes=no&geomType=none"
    )
    unc = delimited_csv_uri(r"\\server\share\zones.csv")
    assert unc == "file://server/share/zones.csv?delimiter=,&detectTypes=no&geomType=none"


def test_csv_uri_cannot_smuggle_delimited_text_options():
    """A `?` in the path must not become provider options such as wktField."""
    sneaky = delimited_csv_uri("/tmp/zones.csv?delimiter=;&wktField=geom#frag")
    path, query = sneaky.split("?", 1)
    assert path.startswith("file:///tmp/zones.csv%3F")
    assert query == "delimiter=,&detectTypes=no&geomType=none"
    assert "wktField" not in query
    assert "delimiter=;" not in query


def test_join_key_matches_whole_numbers_and_refuses_blanks():
    assert join_key(13101) == "13101"
    assert join_key(13101.0) == "13101"
    assert join_key("13101.0") == "13101"
    assert join_key(" 13101 ") == "13101"
    assert join_key("13101.5") == "13101.5"
    assert join_key("MFS01") == "MFS01"
    assert join_key(True) == "true"
    assert join_key(False) == "false"
    assert join_key(None) is None
    assert join_key("") is None
    assert join_key("  ") is None
    assert join_key(float("nan")) is None
    assert join_key("1e2") == "1e2"


def test_join_key_keeps_two_zero_padded_codes_apart():
    padded_a = join_key("013101")
    padded_b = join_key("011002")
    assert padded_a == "013101"
    assert padded_b == "011002"
    assert padded_a != padded_b
    assert padded_a != join_key(13101)
    assert padded_a != join_key("13101.0")
    assert padded_b != join_key(11002)
    assert padded_b != join_key(11002.0)
    assert padded_b != join_key("11002.0")
    assert join_key("011002.0") == "011002"
    assert join_key("13101.0") == join_key(13101) == join_key(13101.0)
    index, _duplicates = table_index([padded_a, padded_b])
    rows, matched = match_keys(
        [join_key("13101"), join_key("11002.0"), padded_a, padded_b],
        index,
    )
    assert rows == [None, None, 0, 1]
    assert matched == 2


def test_table_index_keeps_the_first_row_and_counts_repeats():
    index, duplicates = table_index(["a", None, "a", "b"])
    assert index == {"a": 0, "b": 3}
    assert duplicates == 1
    rows, matched = match_keys(["b", "a", "missing", None], index)
    assert rows == [3, 0, None, None]
    assert matched == 2
    assert sample_keys(["a", "a", None, "b"]) == ["a", "b"]


def test_joined_names_suffix_collisions():
    assert joined_names(["zone_id", "n"], ["zone_id"], "") == ["zone_id_j", "n"]
    assert joined_names(["n"], ["n", "n_j"], "p_") == ["p_n"]
    assert joined_names(["n"], ["n", "n_j"], "")[0].startswith("n_j")


def test_numeric_summary_uses_population_stdev_and_text_is_distinct():
    summary = summarize_values([1, 2, 3, None])
    assert summary["kind"] == "numeric"
    assert summary["count"] == 3
    assert summary["n_null"] == 1
    assert summary["mean"] == 2
    assert summary["sum"] == 6
    assert summary["minimum"] == 1
    assert summary["maximum"] == 3
    assert summary["stdev"] == pytest.approx(math.sqrt(2 / 3))
    text = summarize_values([1, "a", 1, None])
    assert text["kind"] == "text"
    assert text["distinct_values"] == ["1", "a"]
    assert text["distinct_count"] == 2
    assert text["n_null"] == 1
    numbers = summarize_values(["12.5", "7"])
    assert numbers["kind"] == "numeric"
    assert numbers["sum"] == 19.5
    blanks = summarize_values([1, "", "  ", 3])
    assert blanks["kind"] == "numeric"
    assert blanks["n_null"] == 2
    assert blanks["count"] == 2
    assert blanks["sum"] == 4
    blank_text = summarize_values(["", "a"])
    assert blank_text["kind"] == "text"
    assert blank_text["n_null"] == 1
    assert blank_text["distinct_values"] == ["a"]
    assert blank_text["count"] == 1
    assert summarize_values([None, None])["count"] == 0
    assert as_number(True) is None
    streamed = summarize_numeric(["4", None, "6"])
    assert streamed["mean"] == 5
    assert streamed["n_null"] == 1


def test_summarize_values_stops_when_the_feature_count_is_unknown():
    """A CSV often has featureCount() == -1. The scan must still stop."""
    pulled = [0]

    def values():
        while True:
            pulled[0] += 1
            yield f"code-{pulled[0]}"

    with pytest.raises(SummaryTooMany) as caught:
        summarize_values(values(), limit=3)
    assert caught.value.n == 4
    assert pulled[0] == 4
    assert SUMMARY_LIST_LIMIT == 200000
    assert "FIELD_SUMMARY_TOO_MANY" in str(caught.value)


def test_distinct_cap_stops():
    values = [f"k{i}" for i in range(DISTINCT_CAP + 3)]
    summary = summarize_values(values)
    assert summary["distinct_capped"] is True
    assert summary["distinct_count"] == DISTINCT_CAP
    assert len(summary["distinct_values"]) == 50


def test_nearest_tie_and_max_distance():
    chosen = pick_nearest([[5.0, 1.0, 1.0], [None, 9.0]], max_distance=4)
    assert chosen[0] == (1, 1.0)
    assert chosen[1] == (None, None)
    assert pick_nearest([[0.0]], max_distance=0) == [(0, 0.0)]
    assert pairs_exceed(500, 501) is True
    assert pairs_exceed(10, 10) is False
    assert pairs_exceed(-1, PAIR_LIMIT) is False
    detail = attr_join_empty_detail(2, 3, "zone_id", "code", ["13101"], ["13102"])
    assert detail.startswith("ATTR_JOIN_EMPTY:")
    assert "13101" in detail and "13102" in detail


def test_blank_overlay_keeps_features_and_a_failed_union_does_not():
    assert erase_keeps_all(0) is True
    assert erase_keeps_all(3) is False
    assert erase_keeps_all(True) is False
    assert erase_mask_detail(2, "EPSG:4326").startswith("ERASE_MASK:")
    assert "EPSG:6677" in erase_crs_detail("EPSG:4326", "EPSG:6677")


def test_raster_sample_outside_the_extent_is_null():
    assert raster_sample_action(True, True) == "value"
    assert raster_sample_action(False, True) == "identify"
    assert raster_sample_action(True, False) == "null"
    assert raster_sample_action(False, False) == "null"

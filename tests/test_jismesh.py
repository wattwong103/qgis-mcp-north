"""JIS X 0410 mesh decoder (TASK-26): server and plugin twins, pinned to PFLOW and GUFM.

The pinned centres were computed 2026-12-06 by running, read-only,
PFLOW ``10_people/analysis/gps_val/spatial_bin.py`` (``to_mesh_code``,
``mesh_centroid``) and GUFM ``gen-ufm/src/mobility/vocab.py`` (``mesh_code``,
``mesh_code_l4``). Both agree on every code below, and each centre encodes back
to its own code, so the cells this tool draws are the cells their counts used.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from qgis_mcp_workflows.jismesh import (
    CELL_DEG,
    MAX_CELLS,
    MESH_CRS,
    cell_bounds,
    check_codes,
    code_level,
)

REPO = Path(__file__).resolve().parent.parent

# code -> cell centre (lon, lat) from PFLOW spatial_bin.mesh_centroid
PINNED = {
    "53394611": (139.76875, 35.67916666666667),    # L3, Tokyo Station
    "533946111": (139.765625, 35.677083333333336),  # SW
    "533946112": (139.771875, 35.677083333333336),  # SE
    "533946113": (139.765625, 35.68125),            # NW (Tokyo Station)
    "533946114": (139.771875, 35.68125),            # NE
    "533945263": (139.703125, 35.68958333333333),   # Shinjuku
    "533944353": (139.565625, 35.697916666666664),  # Mitaka
    "533926523": (139.778125, 35.547916666666666),  # Haneda
    "533955372": (139.721875, 35.77708333333333),   # Akabane
}


def test_server_and_plugin_share_one_decoder():
    server = (REPO / "src" / "qgis_mcp_workflows" / "jismesh.py").read_bytes()
    plugin = (REPO / "qgis_mcp_workflows_plugin" / "jismesh.py").read_bytes()
    assert server == plugin
    assert MESH_CRS == "EPSG:6668"
    assert MAX_CELLS == 250_000


@pytest.mark.parametrize("code", sorted(PINNED))
def test_pinned_codes_decode_to_their_pflow_and_gufm_cells(code):
    lon_min, lat_min, lon_max, lat_max = cell_bounds(code)
    centre = ((lon_min + lon_max) / 2, (lat_min + lat_max) / 2)
    assert centre == pytest.approx(PINNED[code], abs=1e-9)
    dlon, dlat = CELL_DEG[code_level(code)]
    assert lon_max - lon_min == pytest.approx(dlon, abs=1e-12)
    assert lat_max - lat_min == pytest.approx(dlat, abs=1e-12)


def test_quadrants_tile_their_level3_cell():
    parent = cell_bounds("53394611")
    quads = [cell_bounds(f"53394611{q}") for q in "1234"]
    union = (min(b[0] for b in quads), min(b[1] for b in quads),
             max(b[2] for b in quads), max(b[3] for b in quads))
    assert union == pytest.approx(parent, abs=1e-12)
    assert quads[0][:2] == pytest.approx(parent[:2], abs=1e-12)   # SW shares the SW corner
    assert quads[3][2:] == pytest.approx(parent[2:], abs=1e-12)   # NE shares the NE corner


@pytest.mark.parametrize("code", [
    "5339461", "5339461130", "533946110", "533946115", "53394811", "29394611",
    "53214611", "53544611", "533946113.0", " 533946113", "", 533946113,
])
def test_invalid_codes_have_no_level(code):
    assert code_level(code) is None


def test_cell_bounds_refuses_an_invalid_code():
    with pytest.raises(ValueError):
        cell_bounds("533946115")


def test_check_codes_counts_blanks_duplicates_and_bad():
    assert check_codes(["533946113", "", "  ", "533946113", "533946114", "x", "533946113.0"]) == {
        "codes": ["533946113", "533946114"], "level": 4, "levels": {3: 0, 4: 2},
        "n_blank": 2, "n_duplicate": 1, "n_bad": 2, "bad": ["'x'", "'533946113.0'"],
    }


def test_check_codes_reports_mixed_levels():
    result = check_codes(["53394611", "533946113"])
    assert result["level"] is None
    assert result["levels"] == {3: 1, 4: 1}


@pytest.mark.parametrize(("west", "east"), [
    ("53394600", "53394601"),      # L3 neighbours inside one 10 km cell
    ("53394609", "53394700"),      # across a 10 km (second-order) boundary
    ("533946111", "533946112"),    # L4 SW | SE
    ("533946113", "533946114"),    # L4 NW | NE
])
def test_neighbouring_cells_share_exact_east_west_edges(west, east):
    assert cell_bounds(west)[2] == cell_bounds(east)[0]


@pytest.mark.parametrize(("south", "north"), [
    ("53394600", "53394610"),
    ("53394690", "53395600"),      # across a 10 km (second-order) boundary
    ("533946111", "533946113"),
])
def test_neighbouring_cells_share_exact_north_south_edges(south, north):
    assert cell_bounds(south)[3] == cell_bounds(north)[1]

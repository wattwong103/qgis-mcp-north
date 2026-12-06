"""qgis_mesh_cells — FakeExecutor, no QGIS (TASK-26).

The server reads the mesh-code column, refuses what is not a code, and sends
the plugin the valid unique codes. Writing the polygons is covered live in
tests/test_mesh_cells_live.py.
"""

from __future__ import annotations

import pytest

from qgis_mcp_workflows import provenance
from qgis_mcp_workflows.errors import FieldNotFoundError, InvalidArgumentError
from qgis_mcp_workflows.jismesh import cell_bounds
from qgis_mcp_workflows.server import qgis_mesh_cells


def _csv(tmp_path, codes, header="mesh"):
    path = tmp_path / "codes.csv"
    path.write_text(f"{header},v\n" + "".join(f"{code},1\n" for code in codes), encoding="utf-8")
    return str(path)


def _reply(params):
    boxes = [cell_bounds(code) for code in params["codes"]]
    return {
        "output_path": params["output_path"], "n_output": len(boxes),
        "level": 4 if len(params["codes"][0]) == 9 else 3,
        "extent": [min(b[0] for b in boxes), min(b[1] for b in boxes),
                   max(b[2] for b in boxes), max(b[3] for b in boxes)],
        "crs": "EPSG:6668",
    }


def _calls(fake_executor):
    return [c for c, _ in fake_executor.calls if c == "mesh_cells"]


def test_dispatches_valid_unique_codes_and_reports_counts(fake_executor, tmp_path):
    fake_executor.responses["mesh_cells"] = _reply
    result = qgis_mesh_cells(value_csv=_csv(tmp_path, ["533946113", "", "533946113", "533946114"]),
                             output_path=str(tmp_path / "cells.gpkg"))
    command, params = fake_executor.calls[-1]
    assert command == "mesh_cells"
    assert params["codes"] == ["533946113", "533946114"]
    assert params["id_field"] == "mesh"
    assert (result.n_output, result.n_blank, result.n_duplicate, result.level) == (2, 1, 1, 4)
    assert result.cell_size_deg == [1 / 160, 1 / 240]
    assert (result.crs, result.id_field) == ("EPSG:6668", "mesh")


def test_bad_codes_are_refused_with_samples(fake_executor, tmp_path):
    with pytest.raises(InvalidArgumentError, match=r"533946113\.0.*text.*Next:"):
        qgis_mesh_cells(value_csv=_csv(tmp_path, ["533946114", "533946113.0"]),
                        output_path=str(tmp_path / "cells.gpkg"))
    assert _calls(fake_executor) == []


def test_mixed_levels_are_refused_with_counts(fake_executor, tmp_path):
    with pytest.raises(InvalidArgumentError, match=r"level 3: 1.*level 4: 2.*Next:"):
        qgis_mesh_cells(value_csv=_csv(tmp_path, ["53394611", "533946113", "533946114"]),
                        output_path=str(tmp_path / "cells.gpkg"))
    assert _calls(fake_executor) == []


def test_no_valid_code_and_missing_column_are_refused(fake_executor, tmp_path):
    with pytest.raises(InvalidArgumentError, match=r"no JIS mesh code.*Next:"):
        qgis_mesh_cells(value_csv=_csv(tmp_path, ["", "  "]), output_path=str(tmp_path / "cells.gpkg"))
    with pytest.raises(FieldNotFoundError):
        qgis_mesh_cells(value_csv=_csv(tmp_path, ["533946113"]), output_path=str(tmp_path / "cells.gpkg"),
                        mesh_field="code")
    assert _calls(fake_executor) == []


def test_output_must_be_gpkg_or_geojson_and_not_the_l3_asset(fake_executor, tmp_path):
    from qgis_mcp_workflows.helpers import bundled_asset

    codes = _csv(tmp_path, ["533946113"])
    with pytest.raises(InvalidArgumentError, match="Next:"):
        qgis_mesh_cells(value_csv=codes, output_path=str(tmp_path / "cells.shp"))
    asset = bundled_asset("assets", "zones_mesh_l3.gpkg")
    assert asset, "assets/zones_mesh_l3.gpkg ships with the repo"
    with pytest.raises(InvalidArgumentError, match=r"zones_mesh_l3.*Next:"):
        qgis_mesh_cells(value_csv=codes, output_path=asset)
    assert _calls(fake_executor) == []


def test_too_many_cells_are_refused(fake_executor, tmp_path, monkeypatch):
    monkeypatch.setattr("qgis_mcp_workflows.jismesh.MAX_CELLS", 1)
    with pytest.raises(InvalidArgumentError, match=r"at most 1.*Next:"):
        qgis_mesh_cells(value_csv=_csv(tmp_path, ["533946113", "533946114"]),
                        output_path=str(tmp_path / "cells.gpkg"))
    assert _calls(fake_executor) == []


def test_bom_header_reads_and_padded_codes_are_refused(fake_executor, tmp_path):
    fake_executor.responses["mesh_cells"] = _reply
    bom = tmp_path / "bom.csv"
    bom.write_text("﻿mesh,v\n533946113,1\n", encoding="utf-8")
    assert qgis_mesh_cells(value_csv=str(bom), output_path=str(tmp_path / "a.gpkg")).n_output == 1
    with pytest.raises(InvalidArgumentError, match=r"' 533946113'.*Next:"):
        qgis_mesh_cells(value_csv=_csv(tmp_path, [" 533946113"]), output_path=str(tmp_path / "b.gpkg"))


def test_mesh_cells_result_is_a_recorded_file(fake_executor, tmp_path):
    def written(params):
        with open(params["output_path"], "wb") as f:
            f.write(b"SQLite format 3\x00")
        return _reply(params)

    fake_executor.responses["mesh_cells"] = written
    result = qgis_mesh_cells(value_csv=_csv(tmp_path, ["533946113"]), output_path=str(tmp_path / "cells.gpkg"))
    assert provenance.written_files(result) == [provenance.normalise(result.output_path)]


@pytest.mark.parametrize("field", ["level", "LEVEL", "fid", "Fid", ""])
def test_reserved_or_blank_mesh_field_is_refused(fake_executor, tmp_path, field):
    with pytest.raises(InvalidArgumentError, match=r"mesh_field.*Next:"):
        qgis_mesh_cells(value_csv=_csv(tmp_path, ["533946113"], header=field or "mesh"),
                        output_path=str(tmp_path / "cells.gpkg"), mesh_field=field)
    assert _calls(fake_executor) == []

"""Tests for qgis_eval — mocked plugin executor.

Verifies MCP-side handling of return_vars capture and exception passthrough.
The plugin handler does the actual exec() in QGIS; here we mock its responses.
"""

from __future__ import annotations

from qgis_mcp_workflows.server import qgis_eval


def test_simple_return_vars_captured(fake_executor):
    fake_executor.responses["execute_code"] = {
        "executed": True,
        "stdout": "",
        "stderr": "",
        "return_values": {"x": 42, "y": "hello"},
    }
    result = qgis_eval(code="x = 42\ny = 'hello'", return_vars=["x", "y"])
    cmd, params = fake_executor.calls[0]
    assert cmd == "execute_code"
    assert params["code"] == "x = 42\ny = 'hello'"
    assert params["return_vars"] == ["x", "y"]
    assert result.return_values == {"x": 42, "y": "hello"}
    assert result.exception is None


def test_non_serializable_falls_back_to_repr(fake_executor):
    """Plugin's _json_safe() converts QgsGeometry / QgsVectorLayer to repr() strings."""
    fake_executor.responses["execute_code"] = {
        "executed": True,
        "stdout": "",
        "stderr": "",
        "return_values": {"layer": "<QgsVectorLayer: 'zones'>"},
    }
    result = qgis_eval(code="layer = iface.activeLayer()", return_vars=["layer"])
    assert result.return_values["layer"].startswith("<QgsVectorLayer")


def test_exception_populates_exception_field(fake_executor):
    fake_executor.responses["execute_code"] = {
        "executed": False,
        "error": "division by zero",
        "traceback": "Traceback ...\nZeroDivisionError: division by zero\n",
        "stdout": "",
        "stderr": "",
    }
    result = qgis_eval(code="1/0")
    assert result.exception is not None
    assert "division by zero" in result.exception
    assert result.return_values is None


def test_no_return_vars_omits_return_values(fake_executor):
    """Without return_vars, the return_values field stays None."""
    fake_executor.responses["execute_code"] = {
        "executed": True,
        "stdout": "hello\n",
        "stderr": "",
    }
    result = qgis_eval(code="print('hello')")
    params = fake_executor.calls[0][1]
    assert params.get("return_vars") is None
    assert result.return_values is None
    assert result.stdout == "hello\n"


def test_unset_var_omitted_from_return_values(fake_executor):
    """Plugin omits unbound vars; MCP passes the dict through verbatim."""
    fake_executor.responses["execute_code"] = {
        "executed": True,
        "stdout": "",
        "stderr": "",
        "return_values": {"defined": 1},  # 'undefined' omitted by plugin
    }
    result = qgis_eval(code="defined = 1", return_vars=["defined", "undefined"])
    assert "undefined" not in result.return_values
    assert result.return_values["defined"] == 1


def _execute_code_handler_types() -> list[str]:
    """Exception names the plugin's ``execute_code`` catches, read from its source."""
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "qgis_mcp_workflows_plugin" / "plugin.py").read_text(
        encoding="utf-8"
    )
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name == "execute_code":
            return [
                handler.type.id
                for stmt in ast.walk(node)
                if isinstance(stmt, ast.Try)
                for handler in stmt.handlers
                if isinstance(handler.type, ast.Name)
            ]
    raise AssertionError("execute_code not found in plugin.py")


def test_execute_code_catches_base_exception():
    """TASK-30: sys.exit() or KeyboardInterrupt in eval code must not end the runner.

    Every handler above execute_code catches Exception only, so a SystemExit that
    execute_code lets through ends the headless runner (and its loaded project).
    The live check is tests/test_headless_executor.py::test_eval_sys_exit_keeps_the_runner.
    """
    assert "BaseException" in _execute_code_handler_types()


def test_description_lists_the_confirmed_crash_traps():
    """TASK-32: the notes reproduced on QGIS 3.34 stay in qgis_eval's description,
    and docs/DESIGN.md §4 keeps the same list."""
    from pathlib import Path

    doc = " ".join(qgis_eval.__doc__.split())
    for phrase in (
        "Crash traps",
        "ranges = layer.renderer().ranges()",
        "ranges[0].symbol().clone()",
        "QgsPalLayerSettings().format().buffer()",
        "After ``setRenderer``, the old renderer and its symbols are freed",
        "GUI thread: no dialogs, event loops or long loops",
        "Headless stops a call at its timeout",
    ):
        assert phrase in doc, phrase
    design = (Path(__file__).resolve().parents[1] / "docs" / "DESIGN.md").read_text(encoding="utf-8")
    for phrase in (
        "Crash traps, in the description (TASK-32)",
        "`layer.renderer().ranges()[0].symbol().clone()` segfaulted",
        "`QgsPalLayerSettings().format().buffer()`",
        "After `setRenderer`, the old renderer and its symbols are freed",
        "GUI thread",
    ):
        assert phrase in design, phrase

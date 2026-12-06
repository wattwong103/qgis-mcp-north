"""A config.toml that does not parse, cannot be read, or holds a bad value.

FakeExecutor, no QGIS. A broken file used to be dropped whole, so a Windows
user who wrote ``recipe_dir = "C:\\Users\\..."`` also lost
``allow_python_eval = false`` and qgis_eval ran. Now eval fails closed, and the
eval refusal, the recipe refusal, and qgis_diagnose name the file and the fix
(TASK-27).
"""

from __future__ import annotations

import importlib.metadata
from pathlib import Path

import pytest

from qgis_mcp_workflows import server
from qgis_mcp_workflows.errors import InvalidArgumentError, PythonEvalDisabledError
from qgis_mcp_workflows.helpers import DEFAULT_HOST, DEFAULT_PORT
from qgis_mcp_workflows.server import qgis_diagnose, qgis_eval, qgis_recipe

BS = chr(92)  # one backslash, spelled out so no shell or editor rewrites it
WINDOWS_DIR = f"C:{BS}Users{BS}me{BS}recipes"
_ENV = (
    "QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL",
    "QGIS_MCP_WORKFLOWS_RECIPE_DIR",
    "QGIS_MCP_WORKFLOWS_TRANSPORT",
    "QGIS_MCP_WORKFLOWS_HOST",
    "QGIS_MCP_WORKFLOWS_PORT",
)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "config.toml"
    monkeypatch.setattr(server, "config_path", lambda: path)
    return path


def _backslash_config(path: Path, eval_line: str = "allow_python_eval = false") -> None:
    """The mistake a Windows user makes: a backslash path in a double-quoted string."""
    path.write_text(f'{eval_line}\nrecipe_dir = "{WINDOWS_DIR}"\n', encoding="utf-8")


def _assert_names_the_problem(text: str, path: Path) -> None:
    assert str(path) in text
    assert "line 2" in text  # where tomllib stopped
    assert "single quotes" in text and "forward slashes" in text


# --- qgis_eval fails closed ----------------------------------------------------


def test_backslash_path_does_not_turn_eval_back_on(fake_executor, cfg):
    _backslash_config(cfg)
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError) as exc:
        qgis_eval(code="x = 1")
    text = str(exc.value)
    _assert_names_the_problem(text, cfg)
    assert "QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=1" in text
    assert "Next:" in text
    assert fake_executor.calls == []


def test_a_broken_file_refuses_eval_even_without_the_key(fake_executor, cfg):
    cfg.write_text(f'recipe_dir = "{WINDOWS_DIR}"\n', encoding="utf-8")
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError):
        qgis_eval(code="x = 1")
    assert fake_executor.calls == []


def test_the_environment_still_decides_over_a_broken_file(fake_executor, cfg, monkeypatch):
    _backslash_config(cfg)
    monkeypatch.setenv("QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL", "1")
    fake_executor.responses["execute_code"] = {"executed": True, "stdout": "", "stderr": ""}
    qgis_eval(code="x = 1")
    assert fake_executor.calls[0][0] == "execute_code"

    monkeypatch.setenv("QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL", "0")
    assert server.allow_python_eval() is False
    # An unknown value refuses on its own, before the file is read.
    monkeypatch.setenv("QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL", "yes")
    assert server.allow_python_eval() is False


def test_a_file_that_is_not_utf8_refuses_eval_and_readers_do_not_raise(fake_executor, cfg):
    # Notepad's old "Unicode" option writes UTF-16 with a byte-order mark.
    cfg.write_bytes("allow_python_eval = false\ntransport = 'headless'\n".encode("utf-16"))
    assert server.allow_python_eval() is False
    assert server.resolve_transport(None) == ("auto", "default")
    assert server.resolve_endpoint() == (DEFAULT_HOST, DEFAULT_PORT)
    with pytest.raises(PythonEvalDisabledError, match="UTF-8") as exc:
        qgis_eval(code="x = 1")
    assert str(cfg) in str(exc.value)
    assert fake_executor.calls == []


def test_an_unreadable_file_refuses_eval(fake_executor, cfg, monkeypatch):
    cfg.write_text("allow_python_eval = true\n", encoding="utf-8")
    real_open = Path.open

    def deny(self, *args, **kwargs):
        if self == cfg:
            raise PermissionError(13, "Permission denied", str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError, match="cannot be read"):
        qgis_eval(code="x = 1")
    assert server.resolve_transport(None) == ("auto", "default")
    assert fake_executor.calls == []


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:  # Windows without Developer Mode
        pytest.skip(f"cannot create a symlink here: {exc}")


def test_a_directory_at_the_config_path_refuses_eval(fake_executor, cfg):
    cfg.mkdir()
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError, match="directory"):
        qgis_eval(code="x = 1")
    assert server.resolve_transport(None) == ("auto", "default")
    assert fake_executor.calls == []


def test_a_dangling_symlink_refuses_eval(fake_executor, cfg, tmp_path):
    # The link once pointed at a file that said allow_python_eval = false.
    _symlink_or_skip(cfg, tmp_path / "gone.toml")
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError, match="link"):
        qgis_eval(code="x = 1")
    assert fake_executor.calls == []


def test_a_symlink_loop_refuses_eval(cfg, tmp_path):
    other = tmp_path / "other.toml"
    _symlink_or_skip(cfg, other)
    _symlink_or_skip(other, cfg)
    assert server.allow_python_eval() is False
    assert server.resolve_transport(None) == ("auto", "default")


def test_a_symlink_to_a_good_file_is_read(cfg, tmp_path):
    real = tmp_path / "real.toml"
    real.write_text("allow_python_eval = false\ntransport = 'headless'\n", encoding="utf-8")
    _symlink_or_skip(cfg, real)
    assert server.allow_python_eval() is False
    assert server.resolve_transport(None) == ("headless", str(cfg))


@pytest.mark.parametrize(
    "body",
    [
        "n = " + "9" * 5000,  # ValueError: over the 4300-digit int conversion limit
        "a = " + "[" * 5000 + "]" * 5000,  # RecursionError inside tomllib
        "a = " + "{b = " * 3000 + "1" + "}" * 3000,  # RecursionError, inline tables
    ],
    ids=["huge-int", "deep-array", "deep-inline-table"],
)
def test_parser_errors_that_are_not_toml_decode_errors_fail_closed(fake_executor, cfg, body):
    cfg.write_text(f"allow_python_eval = false\n{body}\n", encoding="utf-8")
    assert server.allow_python_eval() is False
    assert server.resolve_transport(None) == ("auto", "default")
    assert server.resolve_endpoint() == (DEFAULT_HOST, DEFAULT_PORT)
    with pytest.raises(PythonEvalDisabledError) as exc:
        qgis_eval(code="x = 1")
    assert str(cfg) in str(exc.value)
    assert fake_executor.calls == []


def test_an_oversized_file_is_not_parsed(cfg):
    cfg.write_text("allow_python_eval = true\n" + "# padding\n" * 200_000, encoding="utf-8")
    assert server.allow_python_eval() is False
    assert "larger than" in server.user_config_problem().error


def test_a_long_bad_value_is_truncated_in_the_refusal(fake_executor, cfg):
    cfg.write_text(f"allow_python_eval = '{'x' * 5000}'\n", encoding="utf-8")
    with pytest.raises(PythonEvalDisabledError) as exc:
        qgis_eval(code="x = 1")
    assert len(str(exc.value)) < 1500
    assert "x" * 5000 not in str(exc.value)


def test_a_utf8_byte_order_mark_is_read(cfg):
    # Windows PowerShell 5.1 `Set-Content -Encoding UTF8` writes one.
    cfg.write_bytes(b"\xef\xbb\xbf" + b"transport = 'headless'\nallow_python_eval = true\n")
    assert server.resolve_transport(None) == ("headless", str(cfg))
    assert server.allow_python_eval() is True


@pytest.mark.parametrize(
    ("toml_value", "named"),
    [('"false"', "'false'"), ('"true"', "'true'"), ("0", "0")],
)
def test_a_non_boolean_value_refuses_eval_and_names_it(fake_executor, cfg, toml_value, named):
    cfg.write_text(f"allow_python_eval = {toml_value}\n", encoding="utf-8")
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError) as exc:
        qgis_eval(code="x = 1")
    text = str(exc.value)
    assert f"allow_python_eval = {named}" in text
    assert "boolean" in text
    assert str(cfg) in text
    assert fake_executor.calls == []


@pytest.mark.parametrize(
    ("toml_text", "where"),
    [
        ("[recipes]\nallow_python_eval = false\n", "[recipes]"),
        ("[a.b]\nallow_python_eval = true\n", "[a.b]"),  # misplaced true refuses too
        ("[[profiles]]\nallow_python_eval = false\n", "[profiles]"),
        ("x = { allow_python_eval = false }\n", "[x]"),
    ],
    ids=["table", "dotted-table-true", "array-of-tables", "inline-table"],
)
def test_the_eval_key_inside_a_table_refuses_eval(fake_executor, cfg, toml_text, where):
    # TOML puts every key after a [table] header into that table, so the
    # top level has no allow_python_eval and the default (on) would apply.
    cfg.write_text(toml_text, encoding="utf-8")
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError) as exc:
        qgis_eval(code="x = 1")
    text = str(exc.value)
    assert where in text
    assert "above the first [table]" in text
    assert str(cfg) in text
    assert fake_executor.calls == []


def test_a_top_level_eval_key_wins_over_a_nested_copy(cfg):
    cfg.write_text("allow_python_eval = false\n[recipes]\nallow_python_eval = true\n", encoding="utf-8")
    assert server.allow_python_eval() is False


# tomllib in CPython 3.12.16 raises RecursionError ("TOML key has more than
# the allowed 1000 parts") past this, and eval then fails closed. 1000 parts
# still parses there and on older 3.12, and a recursive walk of the dict hits
# the recursion limit, so these tests keep exercising the iterative search.
_DEEP_KEY_PARTS = 1000


def test_a_very_deep_table_without_the_key_leaves_eval_on(cfg):
    cfg.write_text("[" + ".".join(["t"] * _DEEP_KEY_PARTS) + "]\nx = 1\n", encoding="utf-8")
    assert server.allow_python_eval() is True


def _deep_header(root: str, depth: int = _DEEP_KEY_PARTS - 1) -> str:
    """A dotted header of ``_DEEP_KEY_PARTS`` whose ``root`` value is a deep table."""
    return "[" + ".".join([root] + ["t"] * depth) + "]\nx = 1\n"


def test_a_deeply_nested_eval_value_refuses_without_overflowing(fake_executor, cfg):
    cfg.write_text(_deep_header("allow_python_eval"), encoding="utf-8")
    assert server.allow_python_eval() is False
    with pytest.raises(PythonEvalDisabledError, match="table") as exc:
        qgis_eval(code="x = 1")
    assert "not a TOML boolean" in str(exc.value)
    assert fake_executor.calls == []


def test_a_deeply_nested_recipe_dir_is_named_without_overflowing(fake_executor, cfg, tmp_path):
    cfg.write_text(_deep_header("recipe_dir"), encoding="utf-8")
    with pytest.raises(InvalidArgumentError, match="table"):
        qgis_recipe(
            name="tokyo_jgd2011",
            layer_path="/tmp/wards.gpkg",
            output_path=str(tmp_path / "out.gpkg"),
        )
    assert fake_executor.calls == []


@pytest.mark.parametrize(
    "toml_text",
    [
        _deep_header("transport"),
        _deep_header("host"),
        _deep_header("port"),
        "port = 'abc'\n",
        "port = true\n",
        "host = 5\ntransport = ['plugin']\n",
    ],
    ids=["deep-transport", "deep-host", "deep-port", "port-text", "port-bool", "wrong-types"],
)
def test_bad_transport_host_or_port_values_fall_back_without_crashing_startup(cfg, toml_text):
    # main() calls these two before the MCP handshake; a raise here closes the
    # connection before the client can show any error.
    cfg.write_text(toml_text, encoding="utf-8")
    assert server.resolve_transport(None) == ("auto", "default")
    assert server.resolve_endpoint() == (DEFAULT_HOST, DEFAULT_PORT)


def test_good_host_and_port_values_are_still_read(cfg):
    cfg.write_text("host = '127.0.0.1'\nport = 9999\n", encoding="utf-8")
    assert server.resolve_endpoint() == ("127.0.0.1", 9999)
    cfg.write_text("port = '9998'\n", encoding="utf-8")
    assert server.resolve_endpoint() == (DEFAULT_HOST, 9998)


def test_recipe_dir_inside_a_table_is_named(fake_executor, cfg, tmp_path):
    cfg.write_text("[paths]\nrecipe_dir = 'C:/Users/me/recipes'\n", encoding="utf-8")
    with pytest.raises(InvalidArgumentError) as exc:
        qgis_recipe(
            name="tokyo_jgd2011",
            layer_path="/tmp/wards.gpkg",
            output_path=str(tmp_path / "out.gpkg"),
        )
    text = str(exc.value)
    assert "[paths]" in text and "above the first [table]" in text
    assert "until recipe_dir is set" not in text
    assert fake_executor.calls == []


def test_a_missing_or_empty_file_leaves_eval_on(cfg):
    assert server.allow_python_eval() is True
    cfg.write_text("", encoding="utf-8")
    assert server.allow_python_eval() is True


# --- qgis_recipe names the real reason -------------------------------------------


def test_recipe_refusal_names_the_parse_error_not_a_missing_key(fake_executor, cfg, tmp_path):
    _backslash_config(cfg, eval_line="allow_python_eval = true")
    with pytest.raises(InvalidArgumentError) as exc:
        qgis_recipe(
            name="tokyo_jgd2011",
            layer_path="/tmp/wards.gpkg",
            output_path=str(tmp_path / "out.gpkg"),
        )
    text = str(exc.value)
    _assert_names_the_problem(text, cfg)
    assert "tokyo_jgd2011" in text
    assert "until recipe_dir is set" not in text
    assert "Next:" in text
    assert fake_executor.calls == []


def test_a_non_string_recipe_dir_is_named(fake_executor, cfg, tmp_path):
    cfg.write_text("recipe_dir = 5\n", encoding="utf-8")
    with pytest.raises(InvalidArgumentError) as exc:
        qgis_recipe(
            name="tokyo_jgd2011",
            layer_path="/tmp/wards.gpkg",
            output_path=str(tmp_path / "out.gpkg"),
        )
    text = str(exc.value)
    assert "recipe_dir = 5" in text
    assert str(cfg) in text
    assert "until recipe_dir is set" not in text
    assert fake_executor.calls == []


def test_builtin_recipes_still_run_over_a_broken_file(fake_executor, cfg, tmp_path):
    _backslash_config(cfg)
    fake_executor.responses["run_recipe"] = {
        "output_path": str(tmp_path / "out.gpkg"),
        "n_input": 3,
        "n_output": 3,
        "recipe": "centroids",
    }
    result = qgis_recipe(
        name="centroids",
        layer_path="/tmp/wards.gpkg",
        output_path=str(tmp_path / "out.gpkg"),
    )
    assert result.source == "builtin"
    assert fake_executor.calls[0][0] == "run_recipe"


# --- qgis_diagnose -----------------------------------------------------------------


def _healthy_backend(fake_executor) -> None:
    """A diagnose reply whose plugin version matches the server, so status stays healthy."""
    try:
        version = importlib.metadata.version("qgis-mcp-workflows")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown (editable install?)"
    fake_executor.responses["diagnose"] = {
        "status": "healthy",
        "checks": [{"name": "plugin_version", "status": "ok", "detail": version}],
    }


def _config_check(result) -> dict:
    return next(c for c in result.checks if c["name"] == "config_file")


def test_diagnose_reports_a_broken_config(fake_executor, cfg):
    _healthy_backend(fake_executor)
    _backslash_config(cfg)
    result = qgis_diagnose()
    check = _config_check(result)
    assert check["status"] == "error"
    detail = check["detail"]
    assert detail["path"] == str(cfg)
    assert "line 2" in detail["error"]
    assert "single quotes" in detail["hint"] and "forward slashes" in detail["hint"]
    assert "qgis_eval" in detail["effect"]
    assert result.status == "degraded"


def test_diagnose_reports_a_missing_and_a_good_config(fake_executor, cfg):
    _healthy_backend(fake_executor)
    result = qgis_diagnose()
    assert _config_check(result) == {
        "name": "config_file",
        "status": "ok",
        "detail": {"path": str(cfg), "present": False},
    }
    assert result.status == "healthy"

    cfg.write_text("allow_python_eval = false\n", encoding="utf-8")
    _healthy_backend(fake_executor)  # FakeExecutor returns the same dict, which diagnose appends to
    result = qgis_diagnose()
    assert _config_check(result)["status"] == "ok"
    assert _config_check(result)["detail"] == {"path": str(cfg), "present": True}
    assert result.status == "healthy"

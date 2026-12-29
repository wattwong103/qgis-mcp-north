"""Tests for install.py — symlinks, client configs, CLI parsing.

Uses monkeypatched home/appdata directories so we never touch the real QGIS profile
or Claude Desktop config. Symlink creation may fall back to a junction on Windows
without admin; tests assert the target exists either way. A link a test sets up
itself goes through ``_dir_link``, which makes a junction where the host refuses
a symlink, so these tests also run on Windows without Developer Mode.
"""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def install_mod(tmp_path, monkeypatch):
    """Load install.py as a module, redirected to tmp_path for home + appdata."""
    spec = importlib.util.spec_from_file_location("install_mod", REPO_ROOT / "install.py")
    install = importlib.util.module_from_spec(spec)
    sys.modules["install_mod"] = install
    spec.loader.exec_module(install)

    fake_home = tmp_path / "home"
    fake_appdata = tmp_path / "appdata"
    fake_home.mkdir()
    fake_appdata.mkdir()

    monkeypatch.setattr(install, "_home", lambda: fake_home)
    monkeypatch.setattr(install, "_appdata", lambda: fake_appdata)

    yield install


_ERROR_PRIVILEGE_NOT_HELD = 1314


def _dir_link(link: Path, source: Path) -> None:
    """Set up a directory link before the call under test, on any host.

    A symlink where the host allows one. Windows refuses that without Developer
    Mode or admin (WinError 1314), so there it is a real junction, made with
    CPython's ``_winapi`` rather than install.py's own link code.
    """
    try:
        link.symlink_to(source, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != _ERROR_PRIVILEGE_NOT_HELD:
            raise
        import _winapi

        _winapi.CreateJunction(str(source), str(link))


# ── qgis_plugins_dir ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "platform,expected_segments",
    [
        ("linux", [".local", "share", "QGIS", "QGIS3", "profiles", "default", "python", "plugins"]),
        ("darwin", ["Library", "Application Support", "QGIS", "QGIS3", "profiles", "default", "python", "plugins"]),
        ("win32", ["QGIS", "QGIS3", "profiles", "default", "python", "plugins"]),
    ],
)
def test_qgis_plugins_dir_per_platform(install_mod, monkeypatch, platform, expected_segments):
    monkeypatch.setattr(sys, "platform", platform)
    p = install_mod.qgis_plugins_dir("default")
    path_str = str(p)
    for seg in expected_segments:
        assert seg in path_str, f"{seg!r} not in {path_str!r} (platform={platform})"


# ── install_plugin ──────────────────────────────────────────────────────────


def test_install_plugin_creates_symlink(install_mod):
    target = install_mod.install_plugin("default")
    assert target.exists()
    # Symlink or junction on Windows — both are reported as "exists" + dir-like.
    assert target.is_dir() or target.is_symlink()


def test_install_plugin_idempotent(install_mod, capsys):
    install_mod.install_plugin("default")
    capsys.readouterr()  # clear
    install_mod.install_plugin("default")  # second call
    out = capsys.readouterr().out
    assert "already linked" in out or "Linked:" in out


def test_install_plugin_replaces_stale_symlink(install_mod, tmp_path):
    """If a non-matching link/dir exists at the target, it gets replaced."""
    target_dir = install_mod.qgis_plugins_dir("default")
    target_dir.mkdir(parents=True, exist_ok=True)
    stale_target = target_dir / "qgis_mcp_workflows_plugin"
    other_src = tmp_path / "stale_source"
    other_src.mkdir()
    # Create a non-matching symlink (or plain dir if symlink fails on Windows)
    try:
        stale_target.symlink_to(other_src, target_is_directory=True)
    except OSError:
        stale_target.mkdir()

    install_mod.install_plugin("default")
    # After install, the target should exist and point at the real PLUGIN_SRC.
    # The previous target directory is not deleted by following the link.
    assert other_src.is_dir()
    final = target_dir / "qgis_mcp_workflows_plugin"
    assert final.exists()
    if final.is_symlink():
        assert final.resolve() == install_mod.PLUGIN_SRC.resolve()


def test_uninstall_plugin_removes_symlink(install_mod):
    install_mod.install_plugin("default")
    target = install_mod.qgis_plugins_dir("default") / "qgis_mcp_workflows_plugin"
    assert target.exists()
    install_mod.uninstall_plugin("default")
    assert not target.exists()


def test_uninstall_plugin_when_not_installed(install_mod, capsys):
    install_mod.uninstall_plugin("default")
    out = capsys.readouterr().out
    assert "Not installed" in out


# ── QGIS 4 profiles ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_qgis_plugins_dir_qgis4(install_mod, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    p = install_mod.qgis_plugins_dir("default", major="QGIS4")
    assert "QGIS4" in p.parts and "QGIS3" not in p.parts


# These tests make real links. Spoofing darwin on Windows sends a refused
# symlink (WinError 1314) down the POSIX branch, which has no junction
# fallback, so a Windows host keeps its own platform and QGIS layout.
_LINK_PLATFORM = "win32" if os.name == "nt" else "darwin"


def _qgis_root(tmp_path: Path) -> Path:
    """The fixture's QGIS settings root on ``_LINK_PLATFORM``."""
    if _LINK_PLATFORM == "win32":
        return tmp_path / "appdata" / "QGIS"
    return tmp_path / "home" / "Library" / "Application Support" / "QGIS"


def _make_qgis4_base(install_mod, monkeypatch, tmp_path):
    """Pretend QGIS 4 Desktop has run once: only its QGIS/QGIS4 dir exists.

    Built from literal segments, not from install.py's own path helpers, so an
    off-by-one in those helpers cannot make this test agree with itself.
    """
    monkeypatch.setattr(sys, "platform", _LINK_PLATFORM)
    base = _qgis_root(tmp_path) / "QGIS4"
    base.mkdir(parents=True)
    return base / "profiles" / "default" / "python" / "plugins" / "qgis_mcp_workflows_plugin"


def test_install_plugin_links_qgis4_when_present(install_mod, monkeypatch, tmp_path):
    """QGIS 4 Desktop reads QGIS/QGIS4/profiles/<p>; linking only QGIS3 left
    the plugin invisible there (found 2026-10-02 on QGIS 4.2.2)."""
    q4_target = _make_qgis4_base(install_mod, monkeypatch, tmp_path)
    q3_target = install_mod.install_plugin("default")
    assert q3_target.exists()
    assert q4_target.exists()
    if q4_target.is_symlink():
        assert q4_target.resolve() == install_mod.PLUGIN_SRC.resolve()


def test_install_plugin_skips_qgis4_when_absent(install_mod, monkeypatch, tmp_path):
    """No QGIS 4 on the machine: don't invent a QGIS4 settings tree."""
    monkeypatch.setattr(sys, "platform", _LINK_PLATFORM)
    install_mod.install_plugin("default")
    assert not (_qgis_root(tmp_path) / "QGIS4").exists()


def test_uninstall_plugin_removes_qgis4_link(install_mod, monkeypatch, tmp_path):
    q4_target = _make_qgis4_base(install_mod, monkeypatch, tmp_path)
    install_mod.install_plugin("default")
    install_mod.uninstall_plugin("default")
    assert not q4_target.exists()


# ── configure_client ────────────────────────────────────────────────────────


def test_configure_client_writes_mcpservers_block(install_mod):
    install_mod.configure_client("claude-desktop", remote=False)
    cfg_path = install_mod._client_registry()["claude-desktop"]["path"]
    data = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    assert "mcpServers" in data
    assert "qgis-workflows" in data["mcpServers"]


def test_configure_client_preserves_existing_keys(install_mod):
    cfg_path = Path(install_mod._client_registry()["claude-desktop"]["path"])
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({"mcpServers": {"existing-server": {"command": "x"}}, "other_key": 42}),
        encoding="utf-8",
    )

    install_mod.configure_client("claude-desktop", remote=False)
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "existing-server" in data["mcpServers"]
    assert "qgis-workflows" in data["mcpServers"]
    assert data["other_key"] == 42


def test_configure_client_creates_backup_when_replacing(install_mod):
    cfg_path = Path(install_mod._client_registry()["claude-desktop"]["path"])
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

    install_mod.configure_client("claude-desktop", remote=False)
    backup = cfg_path.with_suffix(cfg_path.suffix + ".bak")
    assert backup.exists(), "backup .bak file should be created when config exists"


def test_configure_cli_client_invokes_mcp_add(install_mod, monkeypatch):
    """claude-code / codex / grok run `<cli> mcp add qgis-workflows -- <launch>`."""
    recorded: list[list[str]] = []

    def fake_which(name):
        if name in {"claude", "codex", "grok", "uv"}:
            return f"/bin/{name}"
        return None

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        return R()

    monkeypatch.setattr(install_mod.shutil, "which", fake_which)
    monkeypatch.setattr(install_mod.subprocess, "run", fake_run)

    install_mod.configure_client("claude-code", remote=False)
    install_mod.configure_client("codex", remote=False)
    install_mod.configure_client("grok", remote=False)

    add_calls = [c for c in recorded if "add" in c]
    assert len(add_calls) == 3
    for call in add_calls:
        assert "qgis-workflows" in call
        assert "--" in call
        assert "qgis-mcp-workflows-server" in call
        assert "src/qgis_mcp_workflows/server.py" not in call
        joined = " ".join(call)
        assert "--directory" in joined
    claude_add = next(c for c in add_calls if c[0] == "/bin/claude")
    assert "-s" in claude_add and "user" in claude_add


def test_configure_grok_writes_toml_when_cli_missing(install_mod, monkeypatch):
    def fake_which(name):
        if name == "uv":
            return "/bin/uv"
        return None

    monkeypatch.setattr(install_mod.shutil, "which", fake_which)
    install_mod.configure_client("grok", remote=False)
    toml_path = install_mod._home() / ".grok" / "config.toml"
    text = toml_path.read_text(encoding="utf-8")
    assert "[mcp_servers.qgis-workflows]" in text
    assert "qgis-mcp-workflows-server" in text
    assert "server.py" not in text


def test_unconfigure_cli_uses_qgis_workflows_name(install_mod, monkeypatch):
    recorded: list[list[str]] = []

    def fake_which(name):
        return f"/bin/{name}" if name in {"claude", "uv"} else None

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        return R()

    monkeypatch.setattr(install_mod.shutil, "which", fake_which)
    monkeypatch.setattr(install_mod.subprocess, "run", fake_run)
    install_mod.unconfigure_client("claude-code")
    assert recorded
    assert recorded[0][-1] == "qgis-workflows"


def test_configure_client_remote_uses_uvx(install_mod, monkeypatch):
    """A desktop client does not inherit the shell PATH, so the stored command
    is the uvx that ``which`` found when install.py ran."""
    uvx = r"C:\Users\me\AppData\Local\uv\uvx.exe"
    monkeypatch.setattr(install_mod.shutil, "which", lambda name: uvx if name == "uvx" else None)
    install_mod.configure_client("claude-desktop", remote=True)
    cfg_path = install_mod._client_registry()["claude-desktop"]["path"]
    data = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    entry = data["mcpServers"]["qgis-workflows"]
    assert entry["command"] == uvx


# ── CLI parsing ─────────────────────────────────────────────────────────────


def test_unknown_client_exits(install_mod, monkeypatch):
    """install.main() exits with an error when --clients lists an unknown client."""
    # main() installs the plugin and runs setup_venv() before it validates --clients.
    # Unstubbed, setup_venv() ran a real `uv sync` (pipeline extras only, no --frozen) on
    # this repo's own .venv: it pruned pytest's dependencies mid-run and rewrote uv.lock,
    # in the Dropbox-synced clone every machine shares (found with TASK-25).
    monkeypatch.setattr(install_mod, "setup_venv", lambda: None)
    monkeypatch.setattr(install_mod, "install_plugin", lambda profile: None)
    monkeypatch.setattr(sys, "argv", ["install.py", "--non-interactive", "--clients", "not-a-real-client"])
    with pytest.raises(SystemExit) as exc:
        install_mod.main()
    assert "Unknown clients" in str(exc.value) or exc.value.code is not None


def test_client_config_carries_dropbox_root(install_mod, monkeypatch):
    monkeypatch.setenv("DROPBOX_ROOT", "H:/Dropbox")
    install_mod.configure_client("claude-desktop", remote=False)
    cfg_path = install_mod._client_registry()["claude-desktop"]["path"]
    entry = json.loads(Path(cfg_path).read_text(encoding="utf-8"))["mcpServers"]["qgis-workflows"]
    assert entry["env"]["DROPBOX_ROOT"] == "H:/Dropbox"


def test_client_config_without_dropbox_root_has_no_env(install_mod, monkeypatch):
    monkeypatch.delenv("DROPBOX_ROOT", raising=False)
    assert "env" not in install_mod._server_entry("claude-desktop", remote=False)


def test_zed_entry_carries_dropbox_root(install_mod, monkeypatch):
    monkeypatch.setenv("DROPBOX_ROOT", "/Users/north/Dropbox")
    entry = install_mod._server_entry("zed", remote=False)
    assert entry["command"]["env"]["DROPBOX_ROOT"] == "/Users/north/Dropbox"


def test_zed_local_entry_uses_real_transport_and_directory(install_mod, monkeypatch):
    monkeypatch.setattr(install_mod.shutil, "which", lambda name: "/bin/uv" if name == "uv" else None)
    entry = install_mod._zed_local_entry()
    command = entry["command"]
    assert command["env"]["QGIS_MCP_WORKFLOWS_TRANSPORT"] == "auto"
    assert "QGIS_MCP_TRANSPORT" not in command["env"]
    assert "stdio" not in command["args"]
    assert "--no-sync" not in command["args"]
    assert "--directory" in command["args"]
    assert "qgis-mcp-workflows-server" in command["args"]


def test_zed_remote_entry_uses_real_transport(install_mod):
    command = install_mod._zed_remote_entry()["command"]
    assert command["env"]["QGIS_MCP_WORKFLOWS_TRANSPORT"] == "auto"
    assert "QGIS_MCP_TRANSPORT" not in command["env"]


def test_setup_venv_syncs_pipeline_extras(install_mod, monkeypatch):
    recorded = []

    def fake_which(name):
        return "/bin/uv" if name == "uv" else None

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        return None

    monkeypatch.setattr(install_mod.shutil, "which", fake_which)
    monkeypatch.setattr(install_mod.subprocess, "run", fake_run)
    install_mod.setup_venv()
    assert recorded
    cmd = recorded[0]
    assert cmd[:2] == ["/bin/uv", "sync"]
    for extra in ("pptx", "network", "duckdb", "drm", "trajectory"):
        assert extra in cmd
        assert cmd[cmd.index(extra) - 1] == "--extra"


def test_tracked_mcp_json_never_gets_a_machine_path(install_mod, monkeypatch):
    monkeypatch.setenv("DROPBOX_ROOT", "H:/Dropbox")
    assert "env" not in install_mod._server_entry("cursor", remote=False, pass_env=False)


def test_tracked_mcp_json_runs_the_machine_local_venv_with_pipeline_extras(install_mod):
    # TASK-28. --isolated (TASK-25) built a throwaway env in uv's cache per launch,
    # hard-linked from the cache. An MCP client kills the server, so uv never
    # deleted it: 862 leaked envs pushed one cached file to NTFS's 1024-link cap,
    # and every launch then died in uv as "Connection closed". .venv is now
    # Dropbox-ignored, one per machine, so plain `uv run` reuses it. --frozen
    # keeps uv.lock as is; the extras match what setup_venv() installs, so no
    # tool loses its optional dependency.
    entry = json.loads((REPO_ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["qgis-workflows"]
    args = entry["args"]
    assert entry["command"] == "uv"
    assert args[0] == "run"
    assert "--isolated" not in args
    assert "--frozen" in args
    assert "--no-sync" not in args
    for extra in install_mod.PIPELINE_EXTRAS:
        assert extra in args
        assert args[args.index(extra) - 1] == "--extra"
    assert args[-1] == "qgis-mcp-workflows-server"
    # Tracked file: nothing machine-specific (no absolute path, no env values).
    assert not entry.get("env")
    assert "cwd" not in entry
    for arg in args:
        assert not Path(arg).is_absolute() and ":" not in arg


def test_project_local_config_never_gets_dropbox_root(install_mod, monkeypatch, tmp_path):
    # .vscode/mcp.json lives in the Dropbox-synced repo: another machine would
    # inherit this machine's root.
    monkeypatch.setenv("DROPBOX_ROOT", "H:/Dropbox")
    cfg = tmp_path / "proj" / "mcp.json"
    monkeypatch.setattr(install_mod, "_client_registry",
                        lambda: {"vscode": {"path": cfg, "key": "mcpServers", "project_local": True}})
    install_mod.configure_client("vscode", remote=False)
    entry = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["qgis-workflows"]
    assert "env" not in entry
    assert entry["command"] == "uv"


# ── Windows junctions, GUI uv path, config.toml quoting ────────────────────


def _refuse_rmtree(monkeypatch, install_mod):
    def rmtree(path):
        raise AssertionError(f"rmtree must not follow a plugin link: {path}")

    monkeypatch.setattr(install_mod.shutil, "rmtree", rmtree)


def _as_windows_junction(monkeypatch, install_mod, target: Path):
    """A real symlink that ``Path.is_symlink`` denies, with junction lstat bits.

    Python before 3.13 reports a directory junction as a plain directory.
    ``shutil.rmtree`` then either raises or deletes the plugin tree.
    """
    real_is_symlink = Path.is_symlink
    real_lstat = os.lstat

    def is_symlink(self):
        if self == target:
            return False
        return real_is_symlink(self)

    class _JunctionStat:
        st_file_attributes = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
        st_reparse_tag = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT
        st_mode = 0o040755

    def lstat(path, *args, **kwargs):
        if Path(path) == target:
            return _JunctionStat()
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "is_symlink", is_symlink)
    monkeypatch.setattr(install_mod.os, "lstat", lstat)


def test_second_install_keeps_a_windows_junction(install_mod, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "win32")
    target = install_mod.qgis_plugins_dir("default") / "qgis_mcp_workflows_plugin"
    target.parent.mkdir(parents=True)
    _dir_link(target, install_mod.PLUGIN_SRC)
    _as_windows_junction(monkeypatch, install_mod, target)
    _refuse_rmtree(monkeypatch, install_mod)

    install_mod.install_plugin("default")

    assert "already linked" in capsys.readouterr().out
    assert (install_mod.PLUGIN_SRC / "metadata.txt").is_file()
    assert target.exists()


def test_uninstall_removes_a_windows_junction_not_the_tree(install_mod, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    target = install_mod.qgis_plugins_dir("default") / "qgis_mcp_workflows_plugin"
    target.parent.mkdir(parents=True)
    _dir_link(target, install_mod.PLUGIN_SRC)
    _as_windows_junction(monkeypatch, install_mod, target)
    _refuse_rmtree(monkeypatch, install_mod)

    def rmdir(path):
        Path(path).unlink()

    monkeypatch.setattr(install_mod.os, "rmdir", rmdir)
    install_mod.uninstall_plugin("default")
    assert not target.exists()
    assert (install_mod.PLUGIN_SRC / "metadata.txt").is_file()


def test_junction_reparse_keeps_metacharacters_out_of_a_shell(install_mod):
    """``&`` and ``%`` must be path characters, not a ``cmd`` command line."""
    source = r"C:\src\100%done\plugin & notes"
    data = install_mod._junction_reparse_data(source)
    tag, data_len, reserved, subst_off, subst_len, print_off, print_len = struct.unpack_from(
        "<IHHHHHH", data
    )
    assert tag == 0xA0000003
    assert reserved == 0
    assert subst_off == 0
    assert len(data) == 8 + data_len
    body = data[16:]
    substitute = body[subst_off : subst_off + subst_len].decode("utf-16le")
    printed = body[print_off : print_off + print_len].decode("utf-16le")
    assert substitute == "\\??\\C:\\src\\100%done\\plugin & notes"
    assert printed == r"C:\src\100%done\plugin & notes"
    assert body[subst_len : subst_len + 2] == b"\x00\x00"
    assert b"cmd" not in data
    assert b"mklink" not in data


def test_junction_reparse_uses_the_unc_nt_prefix(install_mod):
    data = install_mod._junction_reparse_data(r"\\server\share\qgis plugin")
    _, _, _, _, subst_len, print_off, print_len = struct.unpack_from("<IHHHHHH", data)
    body = data[16:]
    substitute = body[:subst_len].decode("utf-16le")
    printed = body[print_off : print_off + print_len].decode("utf-16le")
    assert substitute == "\\??\\UNC\\server\\share\\qgis plugin"
    assert printed == r"\\server\share\qgis plugin"


def test_windows_junction_does_not_invoke_cmd(install_mod, monkeypatch):
    link = Path(r"C:\Users\me&co\plugins\qgis_mcp_workflows_plugin")
    source = Path(r"C:\src\100%done\plugin")
    seen: dict[str, str] = {}

    monkeypatch.setattr(install_mod.os, "mkdir", lambda _path: None)
    monkeypatch.setattr(install_mod, "_is_dir_link", lambda _path: True)
    monkeypatch.setattr(install_mod, "_points_at", lambda _path, _source: True)
    monkeypatch.setattr(
        install_mod.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("cmd must not run")),
    )

    def fake_set(link_text, source_text):
        seen["link"] = link_text
        seen["source"] = source_text

    monkeypatch.setattr(install_mod, "_set_junction_reparse", fake_set)
    install_mod._windows_junction(link, source)
    assert seen["link"] == str(link)
    assert seen["source"] == str(source)
    assert "100%done" in install_mod._junction_reparse_data(seen["source"]).decode(
        "utf-16le", errors="ignore"
    )


def test_windows_symlink_denial_uses_a_junction(install_mod, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        Path,
        "symlink_to",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(OSError(1314, "privilege")),
    )
    seen: list[tuple[str, str]] = []
    real_set = install_mod._set_junction_reparse

    def fake_set(link, source):
        seen.append((link, source))
        if os.name == "nt":
            # The real reparse call needs no privilege; the symlink below does.
            real_set(link, source)
            return
        os.rmdir(link)
        os.symlink(source, link, target_is_directory=True)

    monkeypatch.setattr(install_mod, "_set_junction_reparse", fake_set)
    monkeypatch.setattr(
        install_mod.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("cmd must not run")),
    )
    target = install_mod.install_plugin("default")
    assert seen
    assert Path(seen[0][1]).resolve() == install_mod.PLUGIN_SRC.resolve()
    # Python before 3.13 does not count a junction as a symlink.
    assert target.is_symlink() or os.path.isjunction(target)
    assert target.resolve() == install_mod.PLUGIN_SRC.resolve()


def test_windows_junction_failure_is_not_reported_as_linked(install_mod, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        Path,
        "symlink_to",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(OSError(1314, "privilege")),
    )

    def fake_set(_link, _source):
        raise OSError(3, "The system cannot find the path specified.")

    monkeypatch.setattr(install_mod, "_set_junction_reparse", fake_set)
    with pytest.raises(SystemExit, match="junction"):
        install_mod.install_plugin("default")
    assert "Linked:" not in capsys.readouterr().out


def test_second_install_accepts_extended_length_readlink(install_mod, monkeypatch, capsys):
    """``os.readlink`` on Windows keeps ``\\\\?\\``. That must still count as ours.

    ``Path.resolve`` leaves a prefix that was already on the input, so a string
    compare against ``C:\\...`` fails and the second install removes the link.
    """
    monkeypatch.setattr(sys, "platform", "win32")
    windows_plugin = r"C:\src\qgis\qgis_mcp_workflows_plugin"
    monkeypatch.setattr(install_mod, "PLUGIN_SRC", Path(windows_plugin))
    target = install_mod.qgis_plugins_dir("default") / "qgis_mcp_workflows_plugin"
    target.parent.mkdir(parents=True)
    target.mkdir()
    _as_windows_junction(monkeypatch, install_mod, target)
    _refuse_rmtree(monkeypatch, install_mod)
    monkeypatch.setattr(
        install_mod.os.path,
        "samefile",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("simulated")),
    )
    monkeypatch.setattr(install_mod.os, "readlink", lambda _path: "\\\\?\\" + windows_plugin)

    def rmdir(path):
        raise AssertionError(f"should keep the junction: {path}")

    monkeypatch.setattr(install_mod.os, "rmdir", rmdir)
    install_mod.install_plugin("default")
    assert "already linked" in capsys.readouterr().out


def test_nt_prefix_and_case_still_match_the_plugin(install_mod, monkeypatch):
    windows_plugin = r"C:\SRC\Qgis\qgis_mcp_workflows_plugin"
    monkeypatch.setattr(install_mod, "PLUGIN_SRC", Path(r"c:\src\qgis\qgis_mcp_workflows_plugin"))
    monkeypatch.setattr(
        install_mod.os.path,
        "samefile",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("simulated")),
    )
    monkeypatch.setattr(install_mod.os, "readlink", lambda _path: "\\??\\" + windows_plugin)
    assert install_mod._same_install(Path(r"C:\Users\me\plugins\qgis_mcp_workflows_plugin"))


def test_junction_to_another_directory_is_unlinked_not_followed(install_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    target = install_mod.qgis_plugins_dir("default") / "qgis_mcp_workflows_plugin"
    target.parent.mkdir(parents=True)
    _dir_link(target, outside)
    _as_windows_junction(monkeypatch, install_mod, target)
    _refuse_rmtree(monkeypatch, install_mod)

    def rmdir(path):
        Path(path).unlink()

    monkeypatch.setattr(install_mod.os, "rmdir", rmdir)
    install_mod.install_plugin("default")
    # The junction mock hides lstat, so os.path.islink is not the check.
    # readlink is the OS target: the outside directory stays, the link moves.
    # A real junction reads back with the ``\\?\`` prefix.
    assert marker.is_file()
    assert os.readlink(target).removeprefix("\\\\?\\") == str(install_mod.PLUGIN_SRC)


@pytest.mark.parametrize("profile", ["../evil", r"..\..\Windows", "C:/Windows", "", ".."])
def test_profile_cannot_escape_the_qgis_tree(install_mod, profile):
    with pytest.raises(SystemExit, match="folder name"):
        install_mod.install_plugin(profile)


def test_absolute_profile_is_refused(install_mod, tmp_path):
    outside = tmp_path / "outside-profile"
    with pytest.raises(SystemExit, match="folder name"):
        install_mod.install_plugin(str(outside))
    assert not outside.exists()


def test_gui_config_does_not_pin_uv_from_the_current_directory(install_mod, monkeypatch, tmp_path):
    cwd = tmp_path / "repo"
    real_bin = tmp_path / "bin"
    cwd.mkdir()
    real_bin.mkdir()
    # Windows finds a command only under a PATHEXT extension.
    exe = "uv.exe" if os.name == "nt" else "uv"
    planted = cwd / exe
    planted.write_text("#!/bin/sh\n")
    planted.chmod(0o755)
    real_uv = real_bin / exe
    real_uv.write_text("#!/bin/sh\n")
    real_uv.chmod(0o755)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATH", os.pathsep.join((str(cwd), str(real_bin))))
    found = install_mod._tool_command("uv", portable=False)
    assert found is not None
    # which() spells the extension as PATHEXT does (``uv.EXE``).
    assert os.path.normcase(found) == os.path.normcase(str(real_uv))

    monkeypatch.setenv("PATH", str(cwd))
    assert install_mod._tool_command("uv", portable=False) == "uv"


def test_gui_client_config_uses_absolute_uv(install_mod, monkeypatch):
    uv = "/opt/homebrew/bin/uv"
    monkeypatch.setattr(install_mod.shutil, "which", lambda name: uv if name == "uv" else None)
    entry = install_mod._server_entry("claude-desktop", remote=False)
    assert entry["command"] == uv
    zed = install_mod._server_entry("zed", remote=False)
    assert zed["command"]["path"] == uv


def test_synced_client_config_keeps_the_uv_command_name(install_mod, monkeypatch):
    monkeypatch.setattr(
        install_mod.shutil, "which", lambda name: "/opt/homebrew/bin/uv" if name == "uv" else None
    )
    entry = install_mod._server_entry("cursor", remote=False, pass_env=False)
    assert entry["command"] == "uv"


def test_grok_toml_round_trips_a_windows_path(install_mod, monkeypatch):
    """``C:\\Users`` in a double-quoted TOML string is a ``\\U`` escape.

    The grok fallback must write a value tomllib reads back as the same path.
    """
    uv = "C:\\Users\\me\\AppData\\Local\\uv\\uv.exe"
    repo = "C:\\Users\\me\\qgis-mcp-north"
    monkeypatch.setattr(install_mod.shutil, "which", lambda name: uv if name == "uv" else None)
    monkeypatch.setattr(install_mod, "REPO_DIR", Path(repo))
    install_mod.configure_client("grok", remote=False)
    text = (install_mod._home() / ".grok" / "config.toml").read_text(encoding="utf-8")
    table = tomllib.loads(text)["mcp_servers"]["qgis-workflows"]
    assert table["command"] == uv
    assert repo in table["args"]

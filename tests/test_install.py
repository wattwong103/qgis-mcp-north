"""Tests for install.py — symlinks, client configs, CLI parsing.

Uses monkeypatched home/appdata directories so we never touch the real QGIS profile
or Claude Desktop config. Symlink creation may fall back to a junction on Windows
without admin; tests assert the target exists either way.
"""

from __future__ import annotations

import importlib.util
import json
import sys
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


def _make_qgis4_base(install_mod, monkeypatch, tmp_path):
    """Pretend QGIS 4 Desktop has run once: only its QGIS/QGIS4 dir exists.

    Built from literal segments, not from install.py's own path helpers, so an
    off-by-one in those helpers cannot make this test agree with itself.
    """
    monkeypatch.setattr(sys, "platform", "darwin")
    base = tmp_path / "home" / "Library" / "Application Support" / "QGIS" / "QGIS4"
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


def test_install_plugin_skips_qgis4_when_absent(install_mod, monkeypatch):
    """No QGIS 4 on the machine: don't invent a QGIS4 settings tree."""
    monkeypatch.setattr(sys, "platform", "darwin")
    install_mod.install_plugin("default")
    support = install_mod._home() / "Library" / "Application Support" / "QGIS"
    assert not (support / "QGIS4").exists()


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


def test_configure_client_remote_uses_uvx(install_mod):
    install_mod.configure_client("claude-desktop", remote=True)
    cfg_path = install_mod._client_registry()["claude-desktop"]["path"]
    data = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    entry = data["mcpServers"]["qgis-workflows"]
    assert entry["command"] == "uvx"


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

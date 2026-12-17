#!/usr/bin/env python3
"""Multi-client installer for QGIS MCP.

Symlinks the QGIS plugin and configures MCP clients (Claude Desktop,
Claude Code, Codex CLI, Grok, Cursor, VS Code Copilot, Windsurf, Zed).

Usage:
    python install.py                          # Interactive menu
    python install.py --non-interactive --clients claude-desktop,claude-code,codex,grok
    python install.py --remote                 # Use uvx (no local clone needed)
    python install.py --uninstall --clients cursor
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
PLUGIN_SRC = REPO_DIR / "qgis_mcp_workflows_plugin"
GITHUB_URL = "git+https://github.com/wattwong103/qgis-mcp-workflows.git"

# ── Platform helpers ────────────────────────────────────────────────────────


def _home() -> Path:
    return Path.home()


def _appdata() -> Path:
    """Windows %APPDATA% or fallback."""
    return Path(os.environ.get("APPDATA", _home() / "AppData" / "Roaming"))


# QGIS keeps one settings tree per major version (QGIS/QGIS3, QGIS/QGIS4); a
# plugin linked into one is invisible to the other.
QGIS_MAJORS = ("QGIS3", "QGIS4")


def _qgis_base(major: str) -> Path:
    """Per-major settings tree, e.g. ~/Library/Application Support/QGIS/QGIS4."""
    root = {
        "linux": _home() / ".local" / "share" / "QGIS",
        "darwin": _home() / "Library" / "Application Support" / "QGIS",
        "win32": _appdata() / "QGIS",
    }.get(sys.platform)
    if root is None:
        sys.exit(f"Unsupported platform: {sys.platform}")
    return root / major


def qgis_plugins_dir(profile: str, major: str = "QGIS3") -> Path:
    return _qgis_base(major) / "profiles" / profile / "python" / "plugins"


def _plugin_targets(profile: str) -> list[Path]:
    """QGIS3 always (the historical default); other majors only once their
    Desktop has created its settings tree, so no empty QGIS4 tree is invented."""
    targets = []
    for major in QGIS_MAJORS:
        if major == "QGIS3" or _qgis_base(major).is_dir():
            targets.append(qgis_plugins_dir(profile, major) / "qgis_mcp_workflows_plugin")
    return targets


# ── Client config paths ────────────────────────────────────────────────────

ClientInfo = dict[str, str | Path | bool]


def _client_registry() -> dict[str, ClientInfo]:
    """Return per-client metadata.  Paths resolved at call time."""
    home = _home()
    appdata = _appdata()

    if sys.platform == "darwin":
        claude_cfg = (
            home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        )
    elif sys.platform == "win32":
        claude_cfg = appdata / "Claude" / "claude_desktop_config.json"
    else:
        claude_cfg = home / ".config" / "Claude" / "claude_desktop_config.json"

    cursor_cfg = home / ".cursor" / "mcp.json"
    windsurf_cfg = home / ".windsurf" / "mcp.json"
    vscode_cfg = REPO_DIR / ".vscode" / "mcp.json"

    if sys.platform == "darwin":
        zed_cfg = home / ".config" / "zed" / "settings.json"
    elif sys.platform == "win32":
        zed_cfg = appdata / "Zed" / "settings.json"
    else:
        zed_cfg = home / ".config" / "zed" / "settings.json"

    return {
        "claude-desktop": {"path": claude_cfg, "key": "mcpServers"},
        "cursor": {"path": cursor_cfg, "key": "mcpServers"},
        "vscode": {"path": vscode_cfg, "key": "mcpServers", "project_local": True},
        "windsurf": {"path": windsurf_cfg, "key": "mcpServers"},
        "zed": {"path": zed_cfg, "key": "context_servers"},
        "claude-code": {"cli": "claude", "add_prefix": ["mcp", "add", "-s", "user"], "remove_cmd": ["mcp", "remove", "-s", "user"]},
        "codex": {"cli": "codex", "add_prefix": ["mcp", "add"], "remove_cmd": ["mcp", "remove"]},
        "grok": {"cli": "grok", "add_prefix": ["mcp", "add"], "remove_cmd": ["mcp", "remove"]},
    }


# ── MCP server entry builders ──────────────────────────────────────────────


def _venv_python() -> Path:
    """Return the Python executable inside the project venv."""
    if sys.platform == "win32":
        return REPO_DIR / ".venv" / "Scripts" / "python.exe"
    return REPO_DIR / ".venv" / "bin" / "python"


def _tool_command(name: str, portable: bool) -> str | None:
    """``uv`` / ``uvx`` for a client config.

    A desktop client does not inherit the shell PATH, so a user-level config
    stores the absolute path found while install.py was running. A config that
    syncs to another machine (``.vscode/mcp.json``, the tracked ``.mcp.json``)
    keeps the bare name: an absolute path from this computer would not exist there.
    """
    found = shutil.which(name)
    if not found:
        return None
    return name if portable else found


# Weekly deck, GUFM routing, DuckDB renders, the DRM prep script, and
# speed-binned trajectories. Names match pyproject optional-dependencies.
PIPELINE_EXTRAS = ("pptx", "network", "duckdb", "drm", "trajectory")


def _sync_command(uv: str) -> list[str]:
    cmd = [uv, "sync"]
    for extra in PIPELINE_EXTRAS:
        cmd.extend(["--extra", extra])
    return cmd


def setup_venv() -> None:
    """Create venv and install dependencies, including the figure-pipeline extras.

    Always syncs. A venv that can import the package may still lack python-pptx,
    networkx, or duckdb, and ``qgis_figures_to_pptx`` is the call that used to
    die without a hint.
    """
    uv = shutil.which("uv")
    if uv:
        print(f"  Setting up dependencies with uv (extras: {', '.join(PIPELINE_EXTRAS)})...")
        subprocess.run(_sync_command(uv), cwd=str(REPO_DIR), check=True)
    else:
        print("  uv not found, falling back to pip...")
        venv_dir = REPO_DIR / ".venv"
        if not venv_dir.exists():
            print("  Creating virtual environment...")
            subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
        python = str(_venv_python())
        extras = ",".join(PIPELINE_EXTRAS)
        subprocess.run(
            [python, "-m", "pip", "install", "-e", f".[{extras}]"],
            cwd=str(REPO_DIR),
            check=True,
        )

    print("  Dependencies installed.")


def _local_entry(portable: bool = False) -> dict:
    uv = _tool_command("uv", portable)
    if uv:
        return {
            # --directory, not a bare `uv run` plus "cwd": clients differ on whether
            # they honor cwd, and without it uv resolves the project from wherever
            # the client happened to launch — "Failed to spawn:
            # qgis-mcp-workflows-server". cwd is kept as belt-and-braces.
            #
            # No --no-sync either. setup_venv() runs first so deps normally exist,
            # but a wiped .venv then yields "ModuleNotFoundError: No module named
            # 'mcp'" at import, which the client reports only as a closed
            # connection. Syncing costs nothing when it's already in sync.
            "command": uv,
            "args": ["run", "--directory", str(REPO_DIR), "qgis-mcp-workflows-server"],
            "cwd": str(REPO_DIR),
        }
    # Fallback: run directly from the venv Python
    return {
        "command": str(_venv_python()),
        "args": [str(REPO_DIR / "src" / "qgis_mcp_workflows" / "server.py")],
    }


def _remote_entry(portable: bool = False) -> dict:
    return {
        "command": _tool_command("uvx", portable) or "uvx",
        "args": ["--from", GITHUB_URL, "qgis-mcp-workflows-server"],
    }


def _zed_local_entry(portable: bool = False) -> dict:
    # QGIS_MCP_WORKFLOWS_TRANSPORT is the real variable. "stdio" is not a
    # transport (the MCP channel is already stdio). --directory so uv finds
    # this repo no matter which folder Zed was opened from. No --no-sync: a
    # wiped .venv otherwise dies as a closed connection.
    transport_env = {"QGIS_MCP_WORKFLOWS_TRANSPORT": "auto"}
    uv = _tool_command("uv", portable)
    if uv:
        return {
            "command": {
                "path": uv,
                "args": ["run", "--directory", str(REPO_DIR), "qgis-mcp-workflows-server"],
                "env": transport_env,
            },
            "settings": {},
        }
    return {
        "command": {
            "path": str(_venv_python()),
            "args": [str(REPO_DIR / "src" / "qgis_mcp_workflows" / "server.py")],
            "env": transport_env,
        },
        "settings": {},
    }


def _zed_remote_entry(portable: bool = False) -> dict:
    return {
        "command": {
            "path": _tool_command("uvx", portable) or "uvx",
            "args": ["--from", GITHUB_URL, "qgis-mcp-workflows-server"],
            "env": {"QGIS_MCP_WORKFLOWS_TRANSPORT": "auto"},
        },
        "settings": {},
    }


def _with_dropbox_root(entry: dict) -> dict:
    """GUI clients do not inherit the shell environment; pass DROPBOX_ROOT through.

    The provenance recorder stores paths under it so figures replay on every
    machine. CLI clients (claude, codex, grok) inherit it from their shell.
    """
    root = os.environ.get("DROPBOX_ROOT", "").strip()
    if not root:
        return entry
    holder = entry["command"] if isinstance(entry.get("command"), dict) else entry
    holder.setdefault("env", {})["DROPBOX_ROOT"] = root
    return entry


def _server_entry(client: str, remote: bool, pass_env: bool = True) -> dict:
    # pass_env is false for a config that is copied to other machines.
    portable = not pass_env
    if client == "zed":
        entry = _zed_remote_entry(portable) if remote else _zed_local_entry(portable)
    else:
        entry = _remote_entry(portable) if remote else _local_entry(portable)
    return _with_dropbox_root(entry) if pass_env else entry


SERVER_NAME = "qgis-workflows"


def _launch_argv(remote: bool, portable: bool = False) -> list[str]:
    """Command + args used by CLI `mcp add` clients. Same as JSON `_local_entry`."""
    if remote:
        return [_tool_command("uvx", portable) or "uvx", "--from", GITHUB_URL, "qgis-mcp-workflows-server"]
    uv = _tool_command("uv", portable)
    if uv:
        return [uv, "run", "--directory", str(REPO_DIR), "qgis-mcp-workflows-server"]
    return [str(_venv_python()), str(REPO_DIR / "src" / "qgis_mcp_workflows" / "server.py")]


def _write_grok_toml(remote: bool) -> Path:
    """Merge [mcp_servers.qgis-workflows] into ~/.grok/config.toml (CLI missing)."""
    path = _home() / ".grok" / "config.toml"
    argv = _launch_argv(remote)
    command, args = argv[0], argv[1:]
    args_toml = ", ".join(json.dumps(a) for a in args)
    block = (
        f"\n[mcp_servers.{SERVER_NAME}]\n"
        f"command = {json.dumps(command)}\n"
        f"args = [{args_toml}]\n"
    )
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if path.exists():
        _backup(path)
    marker = f"[mcp_servers.{SERVER_NAME}]"
    if marker in existing:
        before, _, rest = existing.partition(marker)
        # Drop the old table body up to the next top-level [section] or EOF.
        idx = 0
        lines = rest.splitlines(keepends=True)
        # rest starts after the marker; skip remainder of that header line + body
        if lines:
            lines = lines[1:]
        while idx < len(lines):
            stripped = lines[idx].lstrip()
            if stripped.startswith("[") and not stripped.startswith("[mcp_servers." + SERVER_NAME):
                break
            idx += 1
        existing = before.rstrip() + "\n" + "".join(lines[idx:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(existing.rstrip() + "\n" + block, encoding="utf-8")
    return path


def _configure_cli_client(client_name: str, remote: bool) -> None:
    """Run `<cli> mcp add qgis-workflows -- <launch>` (Claude Code / Codex / Grok)."""
    info = _client_registry()[client_name]
    cli_name = str(info["cli"])
    cli_bin = shutil.which(cli_name)
    argv = _launch_argv(remote)
    add_prefix = list(info["add_prefix"])

    if not cli_bin:
        if client_name == "grok":
            written = _write_grok_toml(remote)
            print(f"  '{cli_name}' CLI not found; wrote {written}")
            return
        if client_name == "claude-code":
            # Project-local fallback so a clone still works without the CLI.
            mcp_path = REPO_DIR / ".mcp.json"
            config = _read_json(mcp_path)
            if mcp_path.exists():
                _backup(mcp_path)
            config.setdefault("mcpServers", {})
            # .mcp.json is tracked: no machine-specific DROPBOX_ROOT in it.
            config["mcpServers"][SERVER_NAME] = _server_entry("cursor", remote, pass_env=False)
            _write_json(mcp_path, config)
            print(f"  '{cli_name}' CLI not found; wrote {mcp_path}")
            print(f"  Or run: {cli_name} {' '.join(add_prefix)} {SERVER_NAME} -- {' '.join(argv)}")
            return
        print(f"  '{cli_name}' CLI not found in PATH - skipping.")
        print(f"  {cli_name} {' '.join(add_prefix)} {SERVER_NAME} -- {' '.join(argv)}")
        return

    remove_cmd = [cli_bin, *list(info["remove_cmd"]), SERVER_NAME]
    subprocess.run(remove_cmd, capture_output=True)
    result = subprocess.run(
        [cli_bin, *add_prefix, SERVER_NAME, "--", *argv],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        print(f"  Configured {cli_name} ({SERVER_NAME}, user scope).")
    else:
        err = (result.stderr or result.stdout or "").strip()
        print(f"  Failed to configure {cli_name}: {err}")


def _unconfigure_cli_client(client_name: str) -> None:
    info = _client_registry()[client_name]
    cli_name = str(info["cli"])
    cli_bin = shutil.which(cli_name)
    if not cli_bin:
        print(f"  '{cli_name}' CLI not found - skipping.")
        print(f"  Run: {cli_name} {' '.join(list(info['remove_cmd']))} {SERVER_NAME}")
        return
    result = subprocess.run(
        [cli_bin, *list(info["remove_cmd"]), SERVER_NAME],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        print(f"  Removed {SERVER_NAME} from {cli_name}.")
    else:
        err = (result.stderr or result.stdout or "").strip()
        print(f"  Not configured in {cli_name}: {err}")


# ── Plugin installation ────────────────────────────────────────────────────


def install_plugin(profile: str) -> Path:
    """Link the plugin into every installed QGIS major; returns the QGIS3 link."""
    targets = [_link_plugin(t) for t in _plugin_targets(profile)]
    return targets[0]


# Directory junctions are not symlinks until Python 3.13. shutil.rmtree on one
# either raises or follows it into the plugin tree.
_REPARSE_POINT = 0x400
_MOUNT_POINT = 0xA0000003


def _is_windows_junction(path: Path) -> bool:
    """True for a Windows directory junction. False on every other platform."""
    if sys.platform != "win32":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0) or 0
    tag = getattr(st, "st_reparse_tag", None)
    return bool(attrs & _REPARSE_POINT) and tag == _MOUNT_POINT


def _is_dir_link(path: Path) -> bool:
    return path.is_symlink() or _is_windows_junction(path)


def _same_install(path: Path) -> bool:
    """True when ``path`` is a link whose target is this checkout's plugin."""
    try:
        linked = os.readlink(path)
    except OSError:
        return False
    target = Path(linked)
    if not target.is_absolute():
        target = path.parent / target
    try:
        return target.resolve() == PLUGIN_SRC.resolve()
    except OSError:
        return False


def _remove_path(path: Path) -> None:
    """Remove a plugin install. A link or junction is removed; its target is not."""
    if _is_dir_link(path):
        # os.rmdir removes a directory symlink or junction and does not follow it.
        # unlink does that on POSIX; rmdir on a POSIX symlink fails.
        if sys.platform == "win32":
            os.rmdir(path)
        else:
            path.unlink()
        return
    if path.is_file() or path.is_symlink():
        path.unlink()
        return
    if path.is_dir():
        shutil.rmtree(path)


def _windows_junction(target: Path, source: Path) -> None:
    """``mklink /J``. A non-zero exit used to be ignored, and install still said Linked.

    The arguments stay separate. One pre-quoted string (``mklink /J "link"
    "target"``) is escaped again by ``list2cmdline``, and ``cmd /c`` then
    strips the outer quotes, so each path arrives as ``\\C:\\...\\``.
    """
    result = subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", str(target), str(source)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not _is_dir_link(target):
        detail = (result.stderr or result.stdout or "mklink failed").strip()
        raise SystemExit(
            f"Could not create a directory junction {target} -> {source}: {detail}"
        )


def _make_dir_link(target: Path, source: Path) -> None:
    try:
        target.symlink_to(source, target_is_directory=True)
    except OSError as exc:
        if sys.platform != "win32":
            raise SystemExit(f"Could not link {target} -> {source}: {exc}") from exc
        _windows_junction(target, source)


def _link_plugin(target: Path) -> Path:
    plugins_dir = target.parent

    if _is_dir_link(target) or target.exists():
        if _is_dir_link(target) and _same_install(target):
            print(f"  Plugin already linked: {target}")
            return target
        print(f"  Removing existing: {target}")
        _remove_path(target)

    plugins_dir.mkdir(parents=True, exist_ok=True)
    _make_dir_link(target, PLUGIN_SRC)

    print(f"  Linked: {target} -> {PLUGIN_SRC}")
    return target


def uninstall_plugin(profile: str) -> None:
    for target in _plugin_targets(profile):
        if _is_dir_link(target) or target.exists():
            _remove_path(target)
            print(f"  Removed: {target}")
        else:
            print(f"  Not installed: {target}")


# ── Client configuration ───────────────────────────────────────────────────


def _read_json(path: Path) -> dict:
    if path.exists():
        text = path.read_text(encoding="utf-8").strip()
        return json.loads(text) if text else {}
    return {}


def _backup(path: Path) -> None:
    if path.exists():
        bak = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, bak)
        print(f"  Backup: {bak}")


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def configure_client(client_name: str, remote: bool) -> None:
    registry = _client_registry()
    info = registry[client_name]

    if info.get("cli"):
        _configure_cli_client(client_name, remote)
        return

    path = Path(info["path"])
    key = info["key"]
    # A project-local config syncs with the repo to other machines: no machine's root in it.
    entry = _server_entry(client_name, remote, pass_env=not info.get("project_local", False))

    config = _read_json(path)
    if path.exists():
        _backup(path)

    config.setdefault(key, {})
    config[key]["qgis-workflows"] = entry
    _write_json(path, config)
    print(f"  Wrote: {path}")


def unconfigure_client(client_name: str) -> None:
    registry = _client_registry()
    info = registry[client_name]

    if info.get("cli"):
        _unconfigure_cli_client(client_name)
        return

    path = Path(info["path"])
    key = info["key"]

    config = _read_json(path)
    if key in config and "qgis-workflows" in config[key]:
        _backup(path)
        del config[key]["qgis-workflows"]
        if not config[key]:
            del config[key]
        _write_json(path, config)
        print(f"  Removed qgis from: {path}")
    else:
        print(f"  Not configured: {path}")


# ── Interactive menu ────────────────────────────────────────────────────────

ALL_CLIENTS = [
    "claude-desktop",
    "claude-code",
    "codex",
    "grok",
    "cursor",
    "vscode",
    "windsurf",
    "zed",
]


def interactive_menu() -> list[str]:
    print("\nAvailable MCP clients:")
    for i, name in enumerate(ALL_CLIENTS, 1):
        tag = " (project-local)" if name == "vscode" else ""
        tag = " (CLI mcp add)" if name in {"claude-code", "codex", "grok"} else tag
        print(f"  {i}. {name}{tag}")
    print("  a. All")
    print("  q. Skip client configuration")

    choice = input("\nSelect clients (comma-separated numbers, 'a', or 'q'): ").strip().lower()
    if choice == "q":
        return []
    if choice == "a":
        return list(ALL_CLIENTS)

    selected = []
    for part in choice.split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= len(ALL_CLIENTS):
            selected.append(ALL_CLIENTS[int(part) - 1])
    return selected


def interactive_mode_choice() -> bool:
    choice = input(
        "\nInstall mode:\n  1. Local dev (uv run from repo)\n  2. Remote (uvx from GitHub)\nChoice [1]: "
    ).strip()
    return choice == "2"


# ── Main ────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Install QGIS MCP plugin and configure MCP clients.",
    )
    parser.add_argument("--profile", default="default", help="QGIS profile name (default: default)")
    parser.add_argument(
        "--clients", help="Comma-separated client names (e.g. claude-desktop,cursor)"
    )
    parser.add_argument("--non-interactive", action="store_true", help="Skip interactive prompts")
    parser.add_argument(
        "--remote", action="store_true", help="Use uvx from GitHub instead of local uv run"
    )
    parser.add_argument("--uninstall", action="store_true", help="Remove plugin and client configs")
    args = parser.parse_args()

    print(f"QGIS MCP Workflows Installer ({'uninstall' if args.uninstall else 'install'})")
    print(f"Platform: {sys.platform}")
    print(f"Profile:  {args.profile}")
    print()

    # ── Plugin ──
    if args.uninstall:
        print("[1/3] Removing QGIS plugin...")
        uninstall_plugin(args.profile)
    else:
        print("[1/3] Installing QGIS plugin...")
        install_plugin(args.profile)

    # ── Dependencies (skip for uninstall and remote mode) ──
    if not args.uninstall and not args.remote:
        print("\n[2/3] Setting up dependencies...")
        setup_venv()

    # ── Clients ──
    if args.non_interactive:
        clients = [c.strip() for c in args.clients.split(",")] if args.clients else []
        remote = args.remote
    else:
        clients = interactive_menu()
        remote = interactive_mode_choice() if clients and not args.uninstall else args.remote

    valid = set(_client_registry())
    invalid = [c for c in clients if c not in valid]
    if invalid:
        sys.exit(f"Unknown clients: {', '.join(invalid)}.  Valid: {', '.join(sorted(valid))}")

    if clients:
        print(f"\n[3/3] {'Removing' if args.uninstall else 'Configuring'} MCP clients...")
        for client in clients:
            print(f"\n  -- {client} --")
            if args.uninstall:
                unconfigure_client(client)
            else:
                configure_client(client, remote)

    # ── Summary ──
    print("\n" + "=" * 50)
    if args.uninstall:
        print("Uninstall complete.")
    else:
        print("Installation complete.")
        print("\nNext steps:")
        print("  1. Restart QGIS and enable the 'QGIS MCP Workflows' plugin")
        print("  2. Click Run MCP on the toolbar (Plugins menu: QGIS MCP).")
        print("     The same button's menu has Auto-start on startup; it is off until you tick it.")
        print("  3. Restart your MCP client to pick up the new config")
        print("  4. Call qgis_diagnose. It compares the server and plugin versions")
        print("     (a mismatch is the 'Unknown command' you get after an upgrade).")
        print("  Transport defaults to auto. While QGIS Desktop is open and Run MCP")
        print("  was not clicked, tools fail instead of drawing an empty headless project.")
        print("  Set transport in ~/.config/qgis-mcp-workflows/config.toml")
        print("  (transport = \"plugin\" or \"headless\") or QGIS_MCP_WORKFLOWS_TRANSPORT.")


if __name__ == "__main__":
    main()

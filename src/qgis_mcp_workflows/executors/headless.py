"""Headless transport executor — long-lived QGIS Python subprocess on stdin/stdout.

Spawns ``python-qgis-ltr.bat`` (Windows / OSGeo4W) or ``qgis_python``
(Linux / macOS) running ``headless_runner.py``. Holds the subprocess open
across multiple ``dispatch()`` calls so that ``QgsApplication.initQgis`` —
which costs ~1-2 seconds — only pays once per server session.

Wire protocol: length-prefixed JSON, identical to the plugin transport's
TCP framing (``HEADER_STRUCT``: 4-byte big-endian uint32). The runner emits
``{"status": "ready"}`` once, then we exchange one request → one response
per ``dispatch`` call.

Launcher detection (in priority order):
    1. ``QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER`` env var (full path).
    2. Windows: ``M:\\QGIS LTR\\bin\\python-qgis-ltr.bat``,
       ``C:\\OSGeo4W\\bin\\python-qgis-ltr.bat``, then
       ``%ProgramFiles%\\QGIS *\\bin\\python-qgis*.bat`` (``ProgramFiles`` is
       usually ``C:\\Program Files``; a Windows install on another drive is
       not). A relative or glob-wildcard ``ProgramFiles`` is ignored. Several
       matches: the highest dotted version, not text order
       (``3.40.14`` before ``3.40.9``). A date with no dots
       (``QGIS-nightly-20261217``) is not a version.
    3. macOS: the Python bundled inside QGIS.app. QGIS 3 is
       ``Contents/MacOS/bin/python3``: ``QGIS-LTR.app``, then ``QGIS.app``,
       then any ``QGIS*.app``. QGIS 4 is last, via ``Contents/MacOS/python``,
       in the same name order. Each name is looked up under ``/Applications``
       and ``~/Applications`` together, so a newer build in either folder wins;
       the same unversioned name prefers ``/Applications``.
       Homebrew's ``/opt/homebrew/bin/python3`` is *not* used: it has no PyQGIS.
    4. Linux: assume ``sys.executable`` already has PyQGIS importable
       (apt/conda installs usually do).

macOS also needs ``PROJ_LIB`` and ``GDAL_DATA`` pointed into the app bundle's
``Contents/Resources`` (QGIS 3) or ``Contents/Resources/qgis`` (QGIS 4).
QGIS.app sets these itself when launched normally, but a
subprocess spawned from outside the bundle inherits nothing — and without them
PROJ cannot open ``proj.db``, so *every* CRS silently comes back invalid
(``QgsCoordinateReferenceSystem("EPSG:4326").isValid()`` is ``False``) and
renders reproject wrong rather than failing loudly. ``_bundle_env`` derives
both paths from the launcher and injects them.

Raises ``HeadlessUnavailableError`` when no launcher is reachable; the user
should either install OSGeo4W, set the env var, or use ``--transport=plugin``.

Deadline (TASK-33): every ``dispatch`` waits at most its ``timeout`` (the
per-tool value, ``TIMEOUT_DEFAULT`` when none). Past it a watchdog thread
stops the runner and its process tree, the blocked pipe read sees EOF, and
``HeadlessTimeoutError`` says the loaded project is gone. The next call starts
a fresh runner. The read stays a plain blocking read in this thread, so it
works on Windows, where ``select`` does not work on pipes.
``QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT`` raises every deadline to at least that
many seconds; ``0`` turns the deadline off.
"""

from __future__ import annotations

import contextlib
import glob
import json
import ntpath
import os
import platform
import re
import signal
import subprocess
import sys
import threading
from typing import ClassVar

from qgis_mcp_workflows.errors import (
    RENDER_DEADLINE_MARKER,
    ExecutorError,
    HeadlessTimeoutError,
    HeadlessUnavailableError,
    InvalidArgumentError,
    LayerNotFoundError,
    RenderTimeoutError,
)
from qgis_mcp_workflows.helpers import HEADER_STRUCT, TIMEOUT_DEFAULT, render_deadline

TIMEOUT_ENV_VAR = "QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT"
# initQgis plus the plugin import. A cold first start on Windows can take tens of
# seconds; a runner that has not said "ready" by then is not going to.
SPAWN_TIMEOUT = 120


class HeadlessExecutor:
    """Subprocess-backed executor satisfying the ``Executor`` Protocol."""

    _LAUNCHER_ENV_VAR: ClassVar[str] = "QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER"
    _DEFAULT_WINDOWS_LAUNCHERS: ClassVar[tuple[str, ...]] = (
        r"M:\QGIS LTR\bin\python-qgis-ltr.bat",
        r"C:\OSGeo4W\bin\python-qgis-ltr.bat",
        r"C:\OSGeo4W\bin\python-qgis.bat",
        r"C:\OSGeo4W64\bin\python-qgis-ltr.bat",
        r"C:\OSGeo4W64\bin\python-qgis.bat",
    )
    # macOS: QGIS ships its own Python inside the .app bundle. Order matters —
    # QGIS 3 before QGIS 4, and within each, LTR, then QGIS.app, then any
    # other name. /Applications and ~/Applications are compared together for
    # one suffix: a higher version wins wherever it sits; equal versions
    # prefer /Applications. QGIS 4 bundles (vcpkg builds) have no bin/python3;
    # their ``python`` is a wrapper that sets PYTHONHOME before exec'ing the
    # raw python3.12, which cannot find its stdlib on its own. Never resolve
    # (or realpath) past the wrapper: it locates the bundle from its own $0.
    _MACOS_LAUNCHER_SUFFIXES: ClassVar[tuple[str, ...]] = (
        "QGIS-LTR.app/Contents/MacOS/bin/python3",
        "QGIS.app/Contents/MacOS/bin/python3",
        "QGIS*.app/Contents/MacOS/bin/python3",
        "QGIS-LTR.app/Contents/MacOS/python",
        "QGIS.app/Contents/MacOS/python",
        "QGIS*.app/Contents/MacOS/python",
    )

    def __init__(self, launcher: str | None = None, runner_path: str | None = None) -> None:
        self._launcher = launcher or self._resolve_launcher()
        # Run the script by absolute path rather than via ``-m``: the QGIS
        # Python doesn't have ``qgis_mcp_workflows`` installed in its site-packages,
        # so the import-system resolution would fail before the runner could
        # bootstrap sys.path. Direct script invocation sidesteps that — the
        # runner then adds the repo root to sys.path so it can import
        # ``qgis_mcp_workflows_plugin``. Tests pass a fake runner here.
        self._runner_path = runner_path or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "headless_runner.py"
        )
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()  # serialize dispatch — one outstanding command at a time

    # -----------------------------------------------------------------
    # Launcher resolution
    # -----------------------------------------------------------------

    @classmethod
    def _resolve_launcher(cls) -> str:
        env_override = os.environ.get(cls._LAUNCHER_ENV_VAR)
        if env_override:
            if not os.path.exists(env_override):
                raise HeadlessUnavailableError(
                    f"{cls._LAUNCHER_ENV_VAR}={env_override!r} but file does not exist"
                )
            return env_override

        if platform.system() == "Windows":
            for candidate in cls._DEFAULT_WINDOWS_LAUNCHERS:
                if os.path.exists(candidate):
                    return candidate
            for pattern in _windows_launcher_globs():
                matches = glob.glob(pattern)
                if matches:
                    return _newest_launcher(matches)
            root = _windows_program_files()
            raise HeadlessUnavailableError(
                "no python-qgis(-ltr).bat found in M:\\QGIS LTR, C:\\OSGeo4W, "
                f"or {root}\\QGIS *"
            )
        if platform.system() == "Darwin":
            roots = ("/Applications", os.path.expanduser("~/Applications"))
            for suffix in cls._MACOS_LAUNCHER_SUFFIXES:
                # Both folders for this suffix, then the highest version.
                # Returning on the first folder hid a newer ~/Applications
                # build behind an older /Applications one.
                matches: list[str] = []
                for root in roots:
                    matches.extend(glob.glob(f"{glob.escape(root)}/{suffix}"))
                if matches:
                    return _newest_launcher(matches)
            raise HeadlessUnavailableError(
                "no QGIS.app found under /Applications or ~/Applications. "
                "Install QGIS from qgis.org, or set "
                "QGIS_MCP_WORKFLOWS_QGIS_LAUNCHER to the python inside its "
                "bundle (<QGIS.app>/Contents/MacOS/bin/python3 for QGIS 3, "
                "<QGIS.app>/Contents/MacOS/python for QGIS 4)."
            )

        # Linux: assume sys.executable already has PyQGIS importable.
        # Users who installed via apt/conda usually do, but if not they'll get
        # a clear ImportError from the runner.
        return sys.executable

    # -----------------------------------------------------------------
    # Subprocess lifecycle
    # -----------------------------------------------------------------

    def _ensure_proc(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc

        cmd = [self._launcher, self._runner_path]

        # Pass the repo root explicitly so the runner can put it on sys.path.
        env = os.environ.copy()
        env["QGIS_MCP_WORKFLOWS_REPO_ROOT"] = self._repo_root()
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        env.update(self._bundle_env(self._launcher))

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                # On Windows, .bat files require shell=False with the launcher
                # as argv[0]; subprocess handles that correctly.
                # POSIX: its own process group, so a deadline kill reaches
                # anything the runner started that still holds the pipes.
                start_new_session=os.name != "nt",
            )
        except (FileNotFoundError, OSError) as exc:
            raise HeadlessUnavailableError(f"failed to spawn {self._launcher!r}: {exc}") from exc

        # Wait for the runner's "ready" signal.
        spawn_deadline = deadline_from_env(SPAWN_TIMEOUT)
        ready, expired = self._read_within(proc, spawn_deadline)
        if expired:
            self._reap(proc)
            raise HeadlessUnavailableError(
                f"runner did not signal ready within {spawn_deadline:g} s, so it was stopped"
            )
        if ready is None or ready.get("status") != "ready":
            stderr_tail = self._drain_stderr(proc)
            self._kill_tree(proc)
            self._reap(proc)
            raise HeadlessUnavailableError(
                f"runner did not signal ready; stderr tail: {stderr_tail[-1000:]!r}"
            )

        self._proc = proc
        return proc

    @staticmethod
    def _bundle_env(launcher: str) -> dict[str, str]:
        """PROJ/GDAL data paths for a launcher living inside a macOS QGIS.app.

        Returns ``{}`` on every other platform and for any launcher that isn't
        inside an app bundle — Windows OSGeo4W and Linux packages set these up
        themselves. Existing values in the environment are respected: a user who
        has deliberately pointed PROJ_LIB at a custom grid directory keeps it.

        Two bundle layouts:

        - QGIS 3: launcher ``Contents/MacOS/bin/python3``, data in
          ``Contents/Resources/{proj,gdal}``, prefix ``Contents/MacOS``
          (QGIS resolves pkgDataPath as ``<prefix>/../Resources``).
        - QGIS 4: launcher ``Contents/MacOS/python``, data in
          ``Contents/Resources/qgis/{proj,gdal}``, prefix = the ``.app``
          itself (pkgDataPath is ``<prefix>/Contents/Resources/qgis``; the
          QGIS 3 prefix would point it at a directory that does not exist).
        """
        if platform.system() != "Darwin":
            return {}
        contents = _bundle_contents_dir(launcher)
        if contents is None:
            return {}
        resources = os.path.join(contents, "Resources")
        qgis4_data = os.path.join(resources, "qgis")
        # A QGIS 3 data tree wins outright: misreading a QGIS 3 bundle as QGIS 4
        # would drop PROJ_LIB and silently invalidate every CRS.
        is_qgis4 = not os.path.exists(os.path.join(resources, "proj", "proj.db")) and any(
            os.path.exists(os.path.join(qgis4_data, *marker))
            for marker in (("resources", "qgis.db"), ("proj", "proj.db"))
        )
        data_root = qgis4_data if is_qgis4 else resources
        if not os.path.isdir(data_root):
            return {}

        out: dict[str, str] = {}
        proj_dir = os.path.join(data_root, "proj")
        # PROJ 9.1+ reads PROJ_DATA before PROJ_LIB, so a user value in either
        # one means hands off both.
        if not (os.environ.get("PROJ_LIB") or os.environ.get("PROJ_DATA")) and os.path.exists(
            os.path.join(proj_dir, "proj.db")
        ):
            out["PROJ_LIB"] = proj_dir
            out["PROJ_DATA"] = proj_dir
        gdal_dir = os.path.join(data_root, "gdal")
        if not os.environ.get("GDAL_DATA") and os.path.exists(
            os.path.join(gdal_dir, "gdalvrt.xsd")
        ):
            out["GDAL_DATA"] = gdal_dir

        if not os.environ.get("QGIS_PREFIX_PATH"):
            if is_qgis4:
                out["QGIS_PREFIX_PATH"] = os.path.dirname(contents)
            elif os.path.isdir(os.path.join(contents, "MacOS")):
                out["QGIS_PREFIX_PATH"] = os.path.join(contents, "MacOS")
        return out

    def _repo_root(self) -> str:
        # src/qgis_mcp_workflows/executors/headless.py → repo root is 4 levels up
        here = os.path.abspath(__file__)
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(here))))

    @staticmethod
    def _kill_tree(proc: subprocess.Popen) -> None:
        """Stop the runner and whatever it started that still holds its pipes.

        Windows: the launcher is a ``.bat``, so ``proc`` is cmd.exe and the
        Python that holds stdout is its child. Killing cmd.exe alone would leave
        that Python running and the pipe open. POSIX: the runner leads its own
        process group (``start_new_session``).
        """
        if proc.poll() is not None:
            return
        if os.name == "nt":
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,  # never the MCP stdio pipe (test_subprocess_stdin)
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                )
        else:
            with contextlib.suppress(Exception):
                os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            proc.kill()

    @staticmethod
    def _reap(proc: subprocess.Popen) -> None:
        """Wait for a stopped runner and close its pipes. Never raises."""
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()

    @classmethod
    def _read_within(
        cls, proc: subprocess.Popen, seconds: float | None, request: dict | None = None
    ) -> tuple[dict | None, bool]:
        """Send ``request`` (if any) and read one message, within ``seconds``.

        Returns ``(message, expired)``. ``expired`` is True when the watchdog
        fired; the runner is then stopped (or being stopped) and must not be
        reused, even if a message slipped through just before the kill. The
        write is inside the deadline too: a runner that stops reading blocks it
        once the pipe buffer is full.
        """

        def _exchange() -> dict | None:
            if request is not None:
                cls._write_message(proc, request)
            return cls._read_message(proc)

        if seconds is None:
            return _exchange(), False
        state = threading.Lock()
        flags = {"done": False, "fired": False}

        def _expire() -> None:
            with state:
                if flags["done"]:
                    return
                flags["fired"] = True
            cls._kill_tree(proc)

        timer = threading.Timer(seconds, _expire)
        timer.daemon = True
        timer.start()
        error: Exception | None = None
        message: dict | None = None
        try:
            message = _exchange()
        except (OSError, ValueError) as exc:
            error = exc  # a kill can close the pipe under the write or the read
        finally:
            with state:
                flags["done"] = True
            timer.cancel()
        if error is not None and not flags["fired"]:
            raise error
        return message, flags["fired"]

    @staticmethod
    def _drain_stderr(proc: subprocess.Popen, max_bytes: int = 4000) -> str:
        try:
            data = proc.stderr.read(max_bytes) if proc.stderr else b""
            return data.decode("utf-8", errors="replace")
        except Exception:
            return ""

    # -----------------------------------------------------------------
    # Wire protocol
    # -----------------------------------------------------------------

    @staticmethod
    def _write_message(proc: subprocess.Popen, msg: dict) -> None:
        body = json.dumps(msg).encode("utf-8")
        assert proc.stdin is not None
        proc.stdin.write(HEADER_STRUCT.pack(len(body)))
        proc.stdin.write(body)
        proc.stdin.flush()

    @staticmethod
    def _read_message(proc: subprocess.Popen) -> dict | None:
        assert proc.stdout is not None
        header = proc.stdout.read(4)
        if len(header) < 4:
            return None
        (length,) = HEADER_STRUCT.unpack(header)
        body = b""
        while len(body) < length:
            chunk = proc.stdout.read(length - len(body))
            if not chunk:
                return None
            body += chunk
        return json.loads(body.decode("utf-8"))

    # -----------------------------------------------------------------
    # Executor Protocol
    # -----------------------------------------------------------------

    def dispatch(
        self, command: str, params: dict | None = None, timeout: int | None = None
    ) -> dict:
        with self._lock:
            seconds = deadline_from_env(timeout or TIMEOUT_DEFAULT)
            proc = self._ensure_proc()  # a spawn has its own deadline, outside this one
            request: dict = {"type": command, "params": params or {}}
            if seconds is not None:
                # TASK-34: QGIS cancels a render before the watchdog, so the
                # runner and its project usually survive a slow render.
                request["deadline_s"] = render_deadline(seconds)
            response, expired = self._read_within(proc, seconds, request)
            if expired:
                self._reap(proc)
                self._proc = None
                raise HeadlessTimeoutError(command, seconds)
            if response is None:
                # Stop whatever still holds stderr before reading it to EOF.
                self._kill_tree(proc)
                stderr_tail = self._drain_stderr(proc)
                self._reap(proc)
                self._proc = None
                raise HeadlessUnavailableError(
                    f"runner closed stdout while handling {command!r}; "
                    f"stderr tail: {stderr_tail[-1000:]!r}"
                )

        status = response.get("status")
        if status == "success":
            return response.get("result", {})

        message = response.get("message", "(no message)")
        raise _map_error(command, message)

    def shutdown(self) -> None:
        """Cleanly terminate the subprocess. Idempotent."""
        if self._proc is None or self._proc.poll() is not None:
            self._proc = None
            return
        try:
            with self._lock:
                if self._proc.poll() is None:
                    with contextlib.suppress(Exception):
                        self._write_message(self._proc, {"type": "shutdown"})
                        # drain the final response so the child sees clean EOF
                        self._read_message(self._proc)
                    try:
                        self._proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._kill_tree(self._proc)
                        self._reap(self._proc)
        finally:
            self._proc = None

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.shutdown()


# At least two numeric pieces. ``20261217`` alone is a date, not a version,
# and ``QGIS-LTR`` has none. The last such run in the name is the version
# (``QGIS-final-4_4_0-20261217`` is 4.4.0, not the date).
_VERSION_PARTS = re.compile(r"\d+(?:[._]\d+)+")


def _split_path(path: str) -> tuple[str, str]:
    """Parent and final component, splitting on ``/`` or ``\\``.

    ``os.path`` on Linux does not treat ``\\`` as a separator, and the Windows
    branch is unit-tested there.
    """
    trimmed = path.rstrip("\\/")
    cut = max(trimmed.rfind("/"), trimmed.rfind("\\"))
    if cut < 0:
        return "", trimmed
    return trimmed[:cut], trimmed[cut + 1 :]


def _qgis_install_name(path: str) -> str:
    """The ``QGIS 3.40.14`` folder or ``QGIS-final-4_10_0.app`` in ``path``."""
    current = path
    for _ in range(8):
        parent, name = _split_path(current)
        lower = name.lower()
        if lower.endswith(".app") or lower.startswith("qgis"):
            return name
        if not parent or parent == current:
            break
        current = parent
    return _split_path(path)[1]


def _version_key(name: str) -> tuple[int, ...]:
    """``(3, 40, 14)`` from ``QGIS 3.40.14`` or ``QGIS-final-4_10_0.app``."""
    found = _VERSION_PARTS.findall(name)
    if not found:
        return ()
    return tuple(int(part) for part in re.split(r"[._]", found[-1]))


def _in_user_applications(path: str) -> bool:
    root = os.path.expanduser("~/Applications").replace("\\", "/").rstrip("/")
    normalized = path.replace("\\", "/")
    return normalized == root or normalized.startswith(root + "/")


def _newest_launcher(matches: list[str]) -> str:
    """Highest QGIS version. Text order picks ``3.40.9`` over ``3.40.14``.

    Equal versions prefer ``/Applications`` over ``~/Applications``. A higher
    version in the user folder still wins.
    """

    def key(path: str) -> tuple:
        numbers = _version_key(_qgis_install_name(path))
        system = 0 if _in_user_applications(path) else 1
        return (numbers, system, path)

    return max(matches, key=key)


def _windows_program_files() -> str:
    # Windows environment lookup is case-insensitive. The block usually stores
    # this as ProgramFiles; the uppercase spelling is the documented name.
    # A relative value, or one with a glob metacharacter, would search outside
    # Program Files and then execute that python-qgis.bat.
    raw = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
    if not ntpath.isabs(raw) or any(ch in raw for ch in '*?[\r\n'):
        return r"C:\Program Files"
    return raw


def _windows_launcher_globs() -> tuple[str, ...]:
    root = _windows_program_files().rstrip("\\/")
    return (
        root + r"\QGIS *\bin\python-qgis-ltr.bat",
        root + r"\QGIS *\bin\python-qgis.bat",
    )


def _bundle_contents_dir(launcher: str) -> str | None:
    """``<X>.app/Contents`` for a launcher inside a macOS app bundle, else None.

    Walks up from the launcher instead of counting levels: QGIS 3 launchers sit
    one directory deeper (``MacOS/bin/python3``) than QGIS 4's (``MacOS/python``).
    ``abspath``, not ``realpath``: the QGIS 4 wrapper is a symlink into
    ``Resources/scripts`` and the bundle is defined by where it is invoked from.
    """
    path = os.path.dirname(os.path.abspath(launcher))
    for _ in range(3):
        parent = os.path.dirname(path)
        if os.path.basename(path) == "Contents" and parent.endswith(".app"):
            return path
        path = parent
    return None


def _map_error(command: str, message: str) -> Exception:
    """Heuristic: runner error strings → typed exceptions."""
    if RENDER_DEADLINE_MARKER in message:
        return RenderTimeoutError(command, message)
    lowered = message.lower()
    if "not found" in lowered and ("layer" in lowered or "path" in lowered or "file" in lowered):
        return LayerNotFoundError(message)
    return ExecutorError(command, message)


def deadline_from_env(call_seconds: float | None) -> float | None:
    """The deadline one headless call gets, after ``QGIS_MCP_WORKFLOWS_HEADLESS_TIMEOUT``.

    Unset or blank: the call's own value. ``0`` or ``off``: no deadline (None).
    A positive number N: at least N seconds, so the variable can only give a call
    more time. Anything else is refused rather than read as "no deadline".
    Read per call, like ``QGIS_MCP_WORKFLOWS_PROVENANCE``.
    """
    raw = os.environ.get(TIMEOUT_ENV_VAR, "").strip()
    if not raw:
        return call_seconds
    if raw.lower() in ("0", "off"):
        return None
    try:
        floor = float(raw)
    except ValueError:
        floor = -1.0
    if not 0 < floor < float("inf"):  # also refuses nan
        raise InvalidArgumentError(
            f"{TIMEOUT_ENV_VAR}={raw!r} is not a number of seconds.",
            "set it to a positive number of seconds, or 0 for no deadline, and restart the server",
        )
    if call_seconds is None:
        return floor
    return max(call_seconds, floor)

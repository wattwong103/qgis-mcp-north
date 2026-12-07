"""TASK-33: a headless call ends at its deadline.

These run a fake runner (stdlib only, the same length-prefixed JSON framing as
``headless_runner.py``) under this interpreter, so they need no QGIS and run on
Linux, macOS and Windows. The fake runner's behaviour is picked by
``FAKE_RUNNER_MODE``, which ``HeadlessExecutor`` passes through in the env.
"""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from qgis_mcp_workflows.errors import (
    HeadlessTimeoutError,
    HeadlessUnavailableError,
    InvalidArgumentError,
)
from qgis_mcp_workflows.executors import headless
from qgis_mcp_workflows.executors.headless import HeadlessExecutor, deadline_from_env

FAKE_RUNNER = r'''
import json, os, struct, subprocess, sys, time

H = struct.Struct(">I")
out, inp = sys.stdout.buffer, sys.stdin.buffer

def send(msg):
    body = json.dumps(msg).encode()
    out.write(H.pack(len(body)) + body)
    out.flush()

def recv():
    head = inp.read(4)
    if len(head) < 4:
        return None
    (n,) = H.unpack(head)
    return json.loads(inp.read(n))

mode = os.environ.get("FAKE_RUNNER_MODE", "normal")
if mode == "never_ready":
    time.sleep(120)
    sys.exit(0)
send({"status": "ready"})
if mode == "deaf":
    time.sleep(120)
    sys.exit(0)
while True:
    msg = recv()
    if msg is None:
        break
    kind, params = msg.get("type"), msg.get("params") or {}
    if kind == "shutdown":
        send({"status": "success", "result": {"shutdown": True}})
        break
    if kind == "sleep":
        time.sleep(float(params["seconds"]))
    elif kind == "grandchild":
        # A child that inherits stdout: the pipe stays open while it lives.
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        with open(params["pid_file"], "w") as fh:
            fh.write(str(child.pid))
        time.sleep(120)
    send({"status": "success", "result": {"pong": True, "pid": os.getpid()}})
'''

# Generous: the point is "seconds after the deadline", not "120 s later".
PROMPT = 15.0


@pytest.fixture
def runner(tmp_path, monkeypatch):
    path = tmp_path / "fake_runner.py"
    path.write_text(FAKE_RUNNER, encoding="utf-8")
    monkeypatch.delenv(headless.TIMEOUT_ENV_VAR, raising=False)
    monkeypatch.delenv("FAKE_RUNNER_MODE", raising=False)
    made: list[HeadlessExecutor] = []

    def make(mode: str = "normal") -> HeadlessExecutor:
        monkeypatch.setenv("FAKE_RUNNER_MODE", mode)
        ex = HeadlessExecutor(launcher=sys.executable, runner_path=str(path))
        made.append(ex)
        return ex

    yield make
    for ex in made:
        ex.shutdown()


def _gone(pid: int) -> bool:
    """True when ``pid`` is no longer running (a zombie counts as gone)."""
    stat = f"/proc/{pid}/stat"
    if os.path.exists("/proc"):
        try:
            with open(stat) as fh:
                return fh.read().rsplit(")", 1)[1].split()[0] in ("Z", "X")
        except FileNotFoundError:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def test_call_past_its_deadline_raises_a_typed_error(runner):
    ex = runner()
    ex.dispatch("ping", {}, timeout=5)
    proc = ex._proc
    started = time.monotonic()
    with pytest.raises(HeadlessTimeoutError) as info:
        ex.dispatch("sleep", {"seconds": 120}, timeout=1)
    assert time.monotonic() - started < PROMPT
    message = str(info.value)
    assert "'sleep'" in message and "1 s" in message
    assert "project" in message and "gone" in message
    assert message.count("Next:") == 1
    assert info.value.command == "sleep"
    # The hung runner is stopped and forgotten.
    assert proc.poll() is not None
    assert ex._proc is None


def test_next_call_starts_a_fresh_runner(runner):
    ex = runner()
    first = ex.dispatch("ping", {}, timeout=5)["pid"]
    with pytest.raises(HeadlessTimeoutError):
        ex.dispatch("sleep", {"seconds": 120}, timeout=1)
    second = ex.dispatch("ping", {}, timeout=5)["pid"]
    assert second != first


def test_a_waiting_call_is_not_blocked_past_the_deadline(runner):
    ex = runner()
    ex.dispatch("ping", {}, timeout=5)
    outcome: dict = {}

    def hang():
        try:
            ex.dispatch("sleep", {"seconds": 120}, timeout=1)
        except HeadlessTimeoutError as exc:
            outcome["hang"] = exc

    def wait_behind():
        time.sleep(0.3)  # queue up behind the hung call's lock
        outcome["ping"] = ex.dispatch("ping", {}, timeout=5)
        outcome["ping_done"] = time.monotonic()

    started = time.monotonic()
    threads = [threading.Thread(target=hang), threading.Thread(target=wait_behind)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert isinstance(outcome.get("hang"), HeadlessTimeoutError)
    assert outcome["ping"]["pong"] is True
    assert outcome["ping_done"] - started < PROMPT


def test_a_finished_call_is_not_killed_later(runner):
    ex = runner()
    pid = ex.dispatch("ping", {}, timeout=1)["pid"]
    time.sleep(1.5)  # past the first call's deadline: its watchdog must be off
    assert ex.dispatch("ping", {}, timeout=1)["pid"] == pid


def test_a_child_holding_the_pipe_is_stopped_too(runner, tmp_path):
    ex = runner()
    ex.dispatch("ping", {}, timeout=5)
    pid_file = tmp_path / "grandchild.pid"
    started = time.monotonic()
    with pytest.raises(HeadlessTimeoutError):
        ex.dispatch("grandchild", {"pid_file": str(pid_file)}, timeout=2)
    # If the grandchild still held stdout, the read would wait its 120 s out.
    assert time.monotonic() - started < PROMPT
    grandchild = int(pid_file.read_text())
    if os.name != "nt":
        deadline = time.monotonic() + 5
        while not _gone(grandchild) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _gone(grandchild)


def test_a_runner_that_stops_reading_cannot_block_the_write(runner):
    ex = runner("deaf")
    started = time.monotonic()
    with pytest.raises(HeadlessTimeoutError):
        # Far past any pipe buffer, so the write itself would block.
        ex.dispatch("ping", {"blob": "x" * 4_000_000}, timeout=1)
    assert time.monotonic() - started < PROMPT


def test_a_runner_that_never_says_ready_is_stopped(runner, monkeypatch):
    monkeypatch.setattr(headless, "SPAWN_TIMEOUT", 1)
    ex = runner("never_ready")
    started = time.monotonic()
    with pytest.raises(HeadlessUnavailableError, match="within 1 s"):
        ex.dispatch("ping", {}, timeout=5)
    assert time.monotonic() - started < PROMPT
    assert ex._proc is None


def test_zero_turns_the_deadline_off(runner, monkeypatch):
    ex = runner()
    monkeypatch.setenv(headless.TIMEOUT_ENV_VAR, "0")
    pid = ex.dispatch("sleep", {"seconds": 2}, timeout=1)["pid"]
    assert ex.dispatch("ping", {}, timeout=1)["pid"] == pid


def test_the_variable_gives_a_call_more_time(runner, monkeypatch):
    ex = runner()
    monkeypatch.setenv(headless.TIMEOUT_ENV_VAR, "10")
    pid = ex.dispatch("sleep", {"seconds": 2}, timeout=1)["pid"]
    assert ex.dispatch("ping", {}, timeout=1)["pid"] == pid


def test_shutdown_leaves_no_runner(runner):
    ex = runner()
    ex.dispatch("ping", {}, timeout=5)
    proc = ex._proc
    ex.shutdown()
    assert proc.poll() is not None
    assert ex._proc is None


@pytest.mark.parametrize(
    ("raw", "call", "expected"),
    [
        (None, 30, 30),
        ("", 30, 30),
        ("  ", 60, 60),
        ("0", 30, None),
        ("off", 30, None),
        ("OFF", 30, None),
        ("600", 30, 600),
        ("5", 30, 30),
        ("90.5", 60, 90.5),
        ("45", None, 45),
    ],
)
def test_deadline_from_env(monkeypatch, raw, call, expected):
    if raw is None:
        monkeypatch.delenv(headless.TIMEOUT_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(headless.TIMEOUT_ENV_VAR, raw)
    assert deadline_from_env(call) == expected


@pytest.mark.parametrize("raw", ["abc", "-1", "nan", "inf", "1e999", "30s"])
def test_a_bad_value_is_refused_not_read_as_no_deadline(monkeypatch, raw):
    monkeypatch.setenv(headless.TIMEOUT_ENV_VAR, raw)
    with pytest.raises(InvalidArgumentError, match=headless.TIMEOUT_ENV_VAR) as info:
        deadline_from_env(30)
    assert str(info.value).count("Next:") == 1


def test_the_error_names_the_command_and_the_lost_state():
    err = HeadlessTimeoutError("render_choropleth", 60)
    text = str(err)
    assert "'render_choropleth'" in text and "60 s" in text
    assert "qgis_project_load" in text
    assert headless.TIMEOUT_ENV_VAR in text
    assert text.count("Next:") == 1

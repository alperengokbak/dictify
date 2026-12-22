import json
import signal
import subprocess
import time as real_time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

import whisper_server

_REAL_LISTENER_CHECK = whisper_server._only_our_child_listens

CONFIG = {
    "whisper_server_binary": "/opt/homebrew/bin/whisper-server",
    "whisper_model_path": "/config/models/ggml-medium.bin",
}


@pytest.fixture(autouse=True)
def _reset_module_state(tmp_path, monkeypatch):
    """whisper_server.py holds process/timer state in module globals -
    reset before and after every test so tests can't leak state into
    each other."""
    monkeypatch.setattr(whisper_server, "STATE_PATH", tmp_path / "whisper-server.json")
    # The real check asks lsof about a real process; the tests that are about it undo this.
    monkeypatch.setattr(whisper_server, "_only_our_child_listens", lambda: True)

    def _reset():
        whisper_server._process = whisper_server._port = whisper_server._base_url = None
        if whisper_server._idle_timer is not None:
            whisper_server._idle_timer.cancel()
        whisper_server._idle_timer = None
        whisper_server._last_failure_time = None
        whisper_server._generation = 0
    _reset()
    yield
    _reset()


class _FakeProcess:
    pid = 4242

    def __init__(self, exit_code_after_start=None):
        self._exit_code = exit_code_after_start
        self.terminated = False
        self.killed = False

    def poll(self):
        return self._exit_code

    def terminate(self):
        self.terminated = True
        self._exit_code = 0

    def kill(self):
        self.killed = True
        self._exit_code = -9

    def wait(self, timeout=None):
        return self._exit_code


def _fake_response(status_code):
    resp = MagicMock()
    resp.status_code = status_code
    return resp


def test_ensure_running_short_circuits_when_already_healthy():
    fake_process = _FakeProcess()
    whisper_server._process = fake_process
    whisper_server._base_url = "http://127.0.0.1:1/secret"
    with patch("whisper_server.requests.get", return_value=_fake_response(200)), \
         patch("whisper_server.spawn.Process") as mock_popen:
        url = whisper_server.ensure_running(CONFIG)
    assert url == whisper_server._base_url and url.startswith("http://127.0.0.1:")
    mock_popen.assert_not_called()


def test_ensure_running_cold_starts_when_nothing_running():
    fake_process = _FakeProcess()
    with patch("whisper_server.spawn.Process", return_value=fake_process) as mock_popen, \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        url = whisper_server.ensure_running(CONFIG)
    assert url == whisper_server._base_url and url.startswith("http://127.0.0.1:")
    mock_popen.assert_called_once()
    args = mock_popen.call_args[0][0]
    program = str(Path(CONFIG["whisper_server_binary"]).resolve())
    assert args[0] == "/usr/bin/sandbox-exec" and f"PROGRAM={program}" in args
    assert f"MODEL={CONFIG['whisper_model_path']}" in args  # the only model it may read
    assert args[args.index(program):][:3] == [program, "-m", CONFIG["whisper_model_path"]]


def test_ensure_running_raises_when_server_never_becomes_healthy(monkeypatch):
    monkeypatch.setattr(whisper_server, "STARTUP_TIMEOUT_SECS", 0)
    fake_process = _FakeProcess()  # poll() keeps returning None ("still starting")
    with patch("whisper_server.spawn.Process", return_value=fake_process), \
         patch("whisper_server.requests.get", side_effect=requests.exceptions.ConnectionError("refused")):
        with pytest.raises(whisper_server.WhisperServerError):
            whisper_server.ensure_running(CONFIG)
    assert whisper_server._last_failure_time is not None


def test_ensure_running_raises_immediately_when_launch_itself_fails():
    with patch("whisper_server.requests.get", side_effect=requests.exceptions.ConnectionError("refused")), \
         patch("whisper_server.spawn.Process", side_effect=OSError("no such file")):
        with pytest.raises(whisper_server.WhisperServerError):
            whisper_server.ensure_running(CONFIG)
    assert whisper_server._last_failure_time is not None


def test_ensure_running_respects_failure_cooldown():
    whisper_server._last_failure_time = real_time.monotonic()
    with patch("whisper_server.spawn.Process") as mock_popen:
        with pytest.raises(whisper_server.WhisperServerError):
            whisper_server.ensure_running(CONFIG)
    mock_popen.assert_not_called()


def test_ensure_running_retries_after_cooldown_elapses():
    whisper_server._last_failure_time = (
        real_time.monotonic() - whisper_server.FAILURE_COOLDOWN_SECS - 1
    )
    fake_process = _FakeProcess()
    with patch("whisper_server.spawn.Process", return_value=fake_process) as mock_popen, \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        url = whisper_server.ensure_running(CONFIG)
    assert url == whisper_server._base_url and url.startswith("http://127.0.0.1:")
    mock_popen.assert_called_once()


def _start_and_get_command():
    with patch("whisper_server.spawn.Process", return_value=_FakeProcess()) as mock_spawn, \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        url = whisper_server.ensure_running(CONFIG)
    whisper_server.stop()
    return url, mock_spawn.call_args[0][0]


def test_every_start_gets_a_new_port_and_secret_path():
    # A fixed address without a secret let any web page load models, stop the
    # server and use it.
    urls = set()
    for _ in range(3):
        url, command = _start_and_get_command()
        port = command[command.index("--port") + 1]
        path = command[command.index("--request-path") + 1]
        assert command[command.index("--host") + 1] == "127.0.0.1"
        assert len(path) == 33
        assert url == f"http://127.0.0.1:{port}{path}"
        urls.add(path)
    assert len(urls) == 3


def test_another_program_on_the_port_never_counts_as_our_server(monkeypatch):
    # It answers healthily, but the process behind the port is not our child.
    monkeypatch.setattr(whisper_server, "_only_our_child_listens", lambda: False)
    monkeypatch.setattr(whisper_server, "STARTUP_TIMEOUT_SECS", 0.3)
    ours = _FakeProcess()
    with patch("whisper_server.spawn.Process", return_value=ours), \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        with pytest.raises(whisper_server.WhisperServerError):
            whisper_server.ensure_running(CONFIG)
    assert ours.terminated is True
    assert whisper_server._last_failure_time is not None


def test_a_running_server_is_replaced_when_another_program_joins_its_port(monkeypatch):
    old, new = _FakeProcess(), _FakeProcess()
    whisper_server._process = old
    answers = iter([False, True])
    monkeypatch.setattr(whisper_server, "_only_our_child_listens", lambda: next(answers))
    with patch("whisper_server.spawn.Process", return_value=new), \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        whisper_server.ensure_running(CONFIG)
    assert old.terminated is True
    assert whisper_server._process is new


@pytest.mark.parametrize("output, expected", [
    ("4242\n", True), ("99\n", False), ("4242\n99\n", False), ("", False),
])
def test_only_our_child_listens_compares_every_pid(output, expected):
    whisper_server._process, whisper_server._port = _FakeProcess(), 5000
    with patch("whisper_server.subprocess.run", return_value=MagicMock(stdout=output)):
        assert _REAL_LISTENER_CHECK() is expected


def test_a_child_that_dies_while_starting_arms_the_failure_cooldown():
    with patch("whisper_server.spawn.Process", return_value=_FakeProcess(exit_code_after_start=1)), \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        with pytest.raises(whisper_server.WhisperServerError):
            whisper_server.ensure_running(CONFIG)
    assert whisper_server._last_failure_time is not None


def test_the_running_server_is_remembered_until_it_is_stopped():
    with patch("whisper_server.spawn.Process", return_value=_FakeProcess()), \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        url = whisper_server.ensure_running(CONFIG)
    state = json.loads(whisper_server.STATE_PATH.read_text())
    assert state["pid"] == 4242 and url.endswith("/" + state["secret"])
    assert whisper_server.STATE_PATH.stat().st_mode & 0o777 == 0o600
    whisper_server.stop()
    assert not whisper_server.STATE_PATH.exists()


@pytest.mark.parametrize("command, stopped", [
    ("/opt/homebrew/bin/whisper-server --request-path /" + "a" * 32, True),
    ("/opt/homebrew/bin/whisper-server --request-path /" + "b" * 32, False),  # not the one we started
    ("/usr/bin/vim notes.txt", False),  # the pid was reused
    ("", False),
])
def test_stop_leftover_only_stops_the_server_we_started(command, stopped):
    whisper_server.STATE_PATH.write_text(json.dumps({"pid": 4242, "secret": "a" * 32}))
    with patch("whisper_server.subprocess.run", return_value=MagicMock(stdout=command)), \
         patch("whisper_server.os.kill") as mock_kill:
        whisper_server.stop_leftover()
    assert mock_kill.call_args_list == ([((4242, signal.SIGTERM),)] if stopped else [])
    assert not whisper_server.STATE_PATH.exists()


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"pid": "x", "secret": "y"}', '{"pid": -1, "secret": ""}'])
def test_stop_leftover_survives_a_missing_or_broken_file(content):
    if content is not None:
        whisper_server.STATE_PATH.write_text(content)
    with patch("whisper_server.os.kill") as mock_kill:
        whisper_server.stop_leftover()
    mock_kill.assert_not_called()


def test_ensure_running_stops_a_live_but_unhealthy_process_before_respawning():
    """Regression test: a managed process that's alive but fails one health
    check used to be silently overwritten by the new Popen handle. It kept
    running, kept the model resident, and kept holding the port."""
    stale_process = _FakeProcess()  # alive (poll() -> None) but unhealthy
    whisper_server._process = stale_process
    fresh_process = _FakeProcess()
    with patch("whisper_server.spawn.Process", return_value=fresh_process) as mock_popen, \
         patch("whisper_server._is_healthy", side_effect=[False, True]):
        url = whisper_server.ensure_running(CONFIG)

    assert url == whisper_server._base_url and url.startswith("http://127.0.0.1:")
    mock_popen.assert_called_once()
    assert stale_process.terminated is True  # not just dropped on the floor
    assert whisper_server._process is fresh_process


def test_stop_does_not_raise_when_the_process_refuses_to_die():
    """stop()'s contract is must-not-raise and idempotent. An unreapable
    process (both waits time out) must not break that, and must not leave a
    stale handle behind either - that stale handle is what feeds the
    live-but-unhealthy leak above."""
    class _UnreapableProcess(_FakeProcess):
        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="whisper-server", timeout=timeout)

    stubborn = _UnreapableProcess()
    whisper_server._process = stubborn

    whisper_server.stop()  # must not raise

    assert stubborn.terminated is True
    assert stubborn.killed is True
    assert whisper_server._process is None


def test_health_check_timeout_is_forgiving_of_a_transient_hiccup():
    # A false negative here costs a full process restart, so the timeout is a
    # named constant well above one second - and _is_healthy() actually uses it.
    assert whisper_server.HEALTH_CHECK_TIMEOUT_SECS >= 2
    with patch("whisper_server.requests.get", return_value=_fake_response(200)) as mock_get:
        whisper_server._is_healthy()
    assert mock_get.call_args.kwargs["timeout"] == whisper_server.HEALTH_CHECK_TIMEOUT_SECS


def test_stop_is_idempotent_with_nothing_running():
    whisper_server.stop()  # must not raise


def test_stop_terminates_running_process():
    fake_process = _FakeProcess()
    whisper_server._process = fake_process
    whisper_server.stop()
    assert fake_process.terminated is True
    assert whisper_server._process is None


def test_idle_timer_fires_stop_after_timeout(monkeypatch):
    monkeypatch.setattr(whisper_server, "IDLE_TIMEOUT_SECS", 0.05)
    fake_process = _FakeProcess()
    with patch("whisper_server.spawn.Process", return_value=fake_process), \
         patch("whisper_server.requests.get", return_value=_fake_response(200)):
        whisper_server.ensure_running(CONFIG)
    assert whisper_server._process is fake_process
    real_time.sleep(0.2)
    assert whisper_server._process is None
    assert fake_process.terminated is True


def test_stale_idle_timeout_does_not_kill_a_renewed_process():
    """Regression test for the race where a timer thread that already fired
    (Timer.cancel() is a documented no-op past that point) can still reach
    the stop() call after ensure_running() has since re-validated the
    process and issued a newer generation via _reset_idle_timer(). The fired
    thread must recognize it's stale and back off instead of stopping the
    process out from under the caller that was just handed the address."""
    fake_process = _FakeProcess()
    with patch("whisper_server.requests.get", return_value=_fake_response(200)), \
         patch("whisper_server.spawn.Process") as mock_popen:
        whisper_server._process = fake_process
        whisper_server.ensure_running(CONFIG)  # issues generation 1
        stale_gen = whisper_server._generation
        whisper_server.ensure_running(CONFIG)  # renews the timer -> generation 2
        mock_popen.assert_not_called()

    assert stale_gen != whisper_server._generation

    # Simulate the stale generation-1 timer thread finally acquiring the
    # lock and running its callback, after the renewal above.
    whisper_server._on_idle_timeout(stale_gen)

    assert whisper_server._process is fake_process
    assert fake_process.terminated is False

    # A callback carrying the current generation must still be able to stop it.
    whisper_server._on_idle_timeout(whisper_server._generation)
    assert whisper_server._process is None
    assert fake_process.terminated is True

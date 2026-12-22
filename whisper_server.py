"""Owns the whisper-server child process lifecycle: starting it lazily,
health-checking it, resetting/firing an idle timer, and stopping it.
Nothing outside this module manages the child process directly - callers
(transcribe.py) only ever call ensure_running()/stop()."""

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

import spawn
from config import CONFIG_DIR, private_opener

HOST = "127.0.0.1"
IDLE_TIMEOUT_SECS = 600  # 10 minutes
STARTUP_TIMEOUT_SECS = 10
FAILURE_COOLDOWN_SECS = 300  # 5 minutes
HEALTH_CHECK_TIMEOUT_SECS = 3  # generous on purpose: a false negative here
                               # costs a whole process restart (and a doomed
                               # double model load), a slow check costs nothing

# Which server we started last, so the next start of Dictify can stop it if
# Dictify crashed and left it running.
STATE_PATH = CONFIG_DIR / "whisper-server.json"


_CS_DARWIN_USER_CACHE_DIR = 65538  # unistd.h; Python has no name for it

# whisper-server can load another model on request, and "ps" shows its secret path
# to every account on this Mac. So the server may only read system files, its own
# program and the chosen model: a model file from someone else can't be opened.
_SANDBOX = """(version 1)
(allow default)
(deny file-read-data)
(allow file-read-data
    (literal "/") (subpath "/usr") (subpath "/System") (subpath "/bin") (subpath "/dev")
    (subpath "/Library/Apple") (subpath "/private/var/db") (subpath (param "CACHE"))
    (subpath "/opt/homebrew") (subpath (param "PROGRAM_FOLDER")) (literal (param "MODEL")))
(deny file-write*)
(allow file-write* (subpath "/dev") (subpath (param "CACHE")))
(deny process-exec*)
(allow process-exec* (literal (param "PROGRAM")))
(deny network-outbound)
"""


class WhisperServerError(Exception):
    pass


def _command(config: dict, port: int, secret: str) -> list[str]:
    """sandbox-exec becomes whisper-server, so the pid stays the one we started."""
    program = Path(config["whisper_server_binary"]).resolve()
    model = Path(config["whisper_model_path"]).resolve()
    # This account's own cache, where macOS keeps the compiled GPU code. Not all of
    # /var/folders: the other accounts have their folders there too.
    cache = Path(os.confstr(_CS_DARWIN_USER_CACHE_DIR)).resolve()
    return ["/usr/bin/sandbox-exec", "-D", f"PROGRAM={program}", "-D", f"PROGRAM_FOLDER={program.parent.parent}",
            "-D", f"MODEL={model}", "-D", f"CACHE={cache}", "-p", _SANDBOX,
            str(program), "-m", str(model), "--host", HOST, "--port", str(port), "--request-path", f"/{secret}"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def _only_our_child_listens() -> bool:
    """True when the process we started is the one, and the only one, behind the
    port. An answer on the port proves nothing: any program could be there,
    would get the recording and would choose the text that gets pasted."""
    try:
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{_port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return _process is not None and result.stdout.split() == [str(_process.pid)]


def _remember(pid: int, secret: str) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(STATE_PATH, "w", encoding="utf-8", opener=private_opener) as f:
            json.dump({"pid": pid, "secret": secret}, f)
    except OSError as exc:
        print(f"Dictify: can't save the whisper-server pid: {exc}", file=sys.stderr)


def stop_leftover() -> None:
    """Called once when Dictify starts. Stops the whisper-server a crashed
    Dictify left behind. Its command line must hold the secret we gave it, so a
    reused pid that now belongs to another program is never signalled."""
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
        pid, secret = int(state["pid"]), str(state["secret"])
        command = subprocess.run(
            ["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, timeout=5,
        ).stdout
        if pid > 1 and len(secret) == 32 and f"--request-path /{secret}" in command:
            os.kill(pid, signal.SIGTERM)
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f"Dictify: can't check for a leftover whisper-server: {exc!r}", file=sys.stderr)
    STATE_PATH.unlink(missing_ok=True)


_process = None            # spawn.Process | None
_port = None               # int | None - both are new for every start: a web page or
_base_url = None           # str | None - program can't guess the port and secret path
_idle_timer = None         # threading.Timer | None
_lock = threading.RLock()  # guards _process/_idle_timer/_generation; reentrant
                           # because ensure_running()'s failure path calls stop()
                           # while already holding the lock - a plain Lock would
                           # deadlock
_last_failure_time = None  # float | None - set on a start failure, cleared on success
_generation = 0            # int - bumped every time _reset_idle_timer() issues a new
                           # Timer. Timer.cancel() is a documented no-op once the
                           # timer's thread has already started running its target,
                           # so a stale timer that fired just before a renewal can
                           # still reach _on_idle_timeout() after the renewal
                           # happened; comparing generations there lets it detect
                           # it's stale and skip stopping the (renewed) process
                           # instead of killing it out from under a caller that was
                           # just handed the address.


def _is_healthy() -> bool:
    try:
        resp = requests.get(f"{_base_url}/", timeout=HEALTH_CHECK_TIMEOUT_SECS)
        return resp.status_code < 500
    except requests.RequestException:
        return False


def _on_idle_timeout(gen: int):
    """Timer callback - runs on the Timer's own thread. Only stop() if we're
    still the most recent generation once we actually hold the lock; see the
    _generation comment above for why this check exists."""
    with _lock:
        if gen == _generation:
            stop()


def _reset_idle_timer():
    global _idle_timer, _generation
    if _idle_timer is not None:
        _idle_timer.cancel()
    _generation += 1
    gen = _generation
    _idle_timer = threading.Timer(IDLE_TIMEOUT_SECS, _on_idle_timeout, args=(gen,))
    _idle_timer.daemon = True
    _idle_timer.start()


def ensure_running(config: dict) -> str:
    """Returns the server's base address once our own whisper-server is
    confirmed healthy. Raises WhisperServerError if it can't be started or
    reached - callers are expected to fall back to the whisper-cli path."""
    global _process, _port, _base_url, _last_failure_time
    with _lock:
        if _last_failure_time is not None:
            if time.monotonic() - _last_failure_time < FAILURE_COOLDOWN_SECS:
                raise WhisperServerError("whisper-server in failure cooldown")
            # cooldown elapsed - fall through and retry once

        if _process is not None:
            if _process.poll() is None and _is_healthy() and _only_our_child_listens():
                _reset_idle_timer()
                return _base_url
            # Guarantee a clean slate before spawning: a process that is alive
            # but failed its check would otherwise keep the model in memory.
            stop()

        secret = secrets.token_hex(16)
        try:
            _port = _free_port()
            _base_url = f"http://{HOST}:{_port}/{secret}"
            _process = spawn.Process(_command(config, _port, secret))
        except OSError as exc:
            _last_failure_time = time.monotonic()
            raise WhisperServerError(f"failed to launch whisper-server: {exc}") from exc
        _remember(_process.pid, secret)

        deadline = time.monotonic() + STARTUP_TIMEOUT_SECS
        while time.monotonic() < deadline:
            if _process.poll() is not None:
                break  # died during startup - stop polling, fall through to failure
            if _is_healthy() and _only_our_child_listens():
                _last_failure_time = None
                _reset_idle_timer()
                return _base_url
            time.sleep(0.2)

        _last_failure_time = time.monotonic()
        stop()
        raise WhisperServerError("whisper-server did not become healthy in time")


def stop():
    """Terminates the managed child, if any. Safe to call when nothing is
    running (idempotent) - used by the idle timer, the quit hook, and a
    model-change in Preferences."""
    global _process, _port, _base_url, _idle_timer
    with _lock:
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None
        if _process is not None:
            try:
                _process.terminate()
                try:
                    _process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    _process.kill()
                    try:
                        _process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass  # we did all we can; don't break the no-raise contract
            finally:
                # Always drop the handle: keeping a stale one is what makes
                # ensure_running() think it still manages something.
                _process = _port = _base_url = None
                STATE_PATH.unlink(missing_ok=True)

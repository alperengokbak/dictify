"""Starts helper programs (whisper-server, whisper-cli, ffmpeg) without lending
them Dictify's macOS permissions.

macOS normally makes the app that starts a program "responsible" for it, so a
child could use the microphone and Accessibility permissions given to Dictify.
The helpers' paths come from config.json and Homebrew folders that any program
on this account can change, and none of the helpers needs a permission. So each
one is started with responsibility disclaimed: macOS then treats it as a
program of its own. subprocess has no option for this, hence posix_spawn here.
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time

_POSIX_SPAWN_CLOEXEC_DEFAULT = 0x4000  # the child inherits only fds 0, 1 and 2

_libc = ctypes.CDLL(None)
_libc.posix_spawn.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p,
                              ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]


def _check(code: int, path: str = "") -> None:
    if code:
        raise OSError(code, os.strerror(code), path)  # becomes FileNotFoundError etc.


def _disclaim(attributes) -> None:
    try:
        function = _libc.responsibility_spawnattrs_setdisclaim
    except AttributeError:
        print("Dictify: this macOS can't start helpers without Dictify's permissions", file=sys.stderr)
        return
    _check(function(ctypes.byref(attributes), 1))


def _c_strings(values):
    return (ctypes.c_char_p * (len(values) + 1))(*[os.fsencode(v) for v in values], None)


class Process:
    """The part of subprocess.Popen that Dictify needs."""

    def __init__(self, cmd, stdin=None, stdout=None, stderr=None):
        """cmd[0] must be a full path. The streams are file descriptors; None means /dev/null."""
        self.args = cmd
        self.returncode = None
        self._lock = threading.Lock()
        attributes, actions, pid = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int()
        null = os.open(os.devnull, os.O_RDWR)
        try:
            _check(_libc.posix_spawnattr_init(ctypes.byref(attributes)))
            _check(_libc.posix_spawn_file_actions_init(ctypes.byref(actions)))
            _check(_libc.posix_spawnattr_setflags(
                ctypes.byref(attributes), ctypes.c_short(_POSIX_SPAWN_CLOEXEC_DEFAULT)))
            _disclaim(attributes)
            for target, fd in enumerate((stdin, stdout, stderr)):
                _check(_libc.posix_spawn_file_actions_adddup2(
                    ctypes.byref(actions), null if fd is None else fd, target))
            _check(_libc.posix_spawn(
                ctypes.byref(pid), os.fsencode(cmd[0]), ctypes.byref(actions), ctypes.byref(attributes),
                _c_strings(cmd), _c_strings([f"{k}={v}" for k, v in os.environ.items()])), cmd[0])
        finally:
            _libc.posix_spawn_file_actions_destroy(ctypes.byref(actions))
            _libc.posix_spawnattr_destroy(ctypes.byref(attributes))
            os.close(null)
        self.pid = pid.value

    def poll(self):
        with self._lock:
            if self.returncode is None:
                try:
                    pid, status = os.waitpid(self.pid, os.WNOHANG)
                except ChildProcessError:
                    self.returncode = -1  # already collected elsewhere: it is gone
                else:
                    if pid:
                        self.returncode = os.waitstatus_to_exitcode(status)
            return self.returncode

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.args, timeout)
            time.sleep(0.01)
        return self.returncode

    def _signal(self, action) -> None:
        if self.poll() is None:  # never signal a pid that may already belong to something else
            try:
                action(self.pid)
            except ProcessLookupError:
                pass

    def terminate(self) -> None:
        self._signal(lambda pid: os.kill(pid, 15))

    def kill(self) -> None:
        self._signal(lambda pid: os.kill(pid, 9))


def run(cmd, stdin=None) -> subprocess.CompletedProcess:
    """Runs a helper to its end. stderr comes back as text; its output is not needed."""
    with tempfile.TemporaryFile() as errors:
        code = Process(cmd, stdin=stdin, stderr=errors.fileno()).wait()
        errors.seek(0)
        return subprocess.CompletedProcess(cmd, code, "", errors.read().decode("utf-8", "replace"))

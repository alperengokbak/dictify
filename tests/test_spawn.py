import ctypes
import os
import subprocess

import pytest

import spawn


def test_run_returns_the_exit_code_and_stderr():
    result = spawn.run(["/bin/sh", "-c", "echo gürültü >&2; exit 3"])
    assert result.returncode == 3
    assert result.stderr == "gürültü\n"


def test_run_hands_over_an_open_file_as_stdin(tmp_path):
    (tmp_path / "in").write_text("hello")
    fd = os.open(tmp_path / "in", os.O_RDONLY)
    try:
        assert spawn.run(["/bin/sh", "-c", "cat >&2"], stdin=fd).stderr == "hello"
    finally:
        os.close(fd)


def test_a_missing_program_raises_file_not_found():
    with pytest.raises(FileNotFoundError):
        spawn.run(["/nonexistent/program"])


def test_terminate_wait_and_timeout():
    process = spawn.Process(["/bin/sleep", "30"])
    assert process.poll() is None
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(timeout=0.05)
    process.terminate()
    assert process.wait(timeout=5) == -15
    process.kill()  # already gone: must not signal a reused pid or raise


def test_the_child_does_not_inherit_other_open_files(tmp_path):
    with open(tmp_path / "secret", "w") as f:
        os.set_inheritable(f.fileno(), True)
        assert spawn.run(["/bin/sh", "-c", f"test ! -e /dev/fd/{f.fileno()}"]).returncode == 0


def test_the_child_is_responsible_for_itself():
    """macOS lends an app's permissions to the programs it is responsible for."""
    responsible_for = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
    process = spawn.Process(["/bin/sleep", "30"])
    try:
        assert responsible_for(process.pid) == process.pid
    finally:
        process.kill()
        process.wait(timeout=5)

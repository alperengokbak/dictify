import threading
import time

import pytest

import feedback


@pytest.fixture
def no_threads(monkeypatch):
    """Runs the background work at once, so its result can be checked."""
    class _Now:
        def __init__(self, target, args=(), daemon=None):
            self.start = lambda: target(*args)
    monkeypatch.setattr(feedback.threading, "Thread", _Now)


class _FakeSound:
    def __init__(self):
        self.played = False

    def play(self):
        self.played = True


class _FakeNSSound:
    """Stands in for AppKit.NSSound so tests never touch real audio playback."""

    last_requested_name = None
    _sound_to_return = None

    @classmethod
    def soundNamed_(cls, name):
        cls.last_requested_name = name
        return cls._sound_to_return


def test_play_sound_plays_the_named_sound(monkeypatch, no_threads):
    fake_sound = _FakeSound()
    _FakeNSSound._sound_to_return = fake_sound
    monkeypatch.setattr(feedback, "NSSound", _FakeNSSound)

    feedback.play_sound("Tink")

    assert _FakeNSSound.last_requested_name == "Tink"
    assert fake_sound.played is True


def test_play_sound_unknown_name_is_a_noop(monkeypatch, no_threads):
    _FakeNSSound._sound_to_return = None
    monkeypatch.setattr(feedback, "NSSound", _FakeNSSound)

    feedback.play_sound("NotARealSound")  # must not raise


def test_play_sound_swallows_exception_from_play(monkeypatch, no_threads):
    class _RaisingSound:
        def play(self):
            raise RuntimeError("boom")

    _FakeNSSound._sound_to_return = _RaisingSound()
    monkeypatch.setattr(feedback, "NSSound", _FakeNSSound)

    feedback.play_sound("Tink")  # must not raise


def test_start_and_stop_sound_constants():
    assert feedback.START_SOUND == "Tink"
    assert feedback.STOP_SOUND == "Pop"


def test_cancel_sound_constant():
    assert feedback.CANCEL_SOUND == "Basso"


def test_a_slow_sound_does_not_hold_up_the_click(monkeypatch):
    # Seen live 2026-12-22: the first sound after a launch blocked the app for 2 s.
    release = threading.Event()

    class _SlowSound:
        def play(self):
            release.wait(5)

    _FakeNSSound._sound_to_return = _SlowSound()
    monkeypatch.setattr(feedback, "NSSound", _FakeNSSound)
    started = time.monotonic()
    feedback.play_sound("Tink")
    elapsed = time.monotonic() - started
    release.set()
    assert elapsed < 1


def test_warm_up_makes_no_sound_and_leaves_the_real_sound_alone(monkeypatch, no_threads):
    calls = []

    class _Sound:
        def __init__(self, label):
            self.label = label

        def copy(self):
            return _Sound("copy")

        def setVolume_(self, volume):
            calls.append((self.label, "volume", volume))

        def play(self):
            calls.append((self.label, "play"))

    _FakeNSSound._sound_to_return = _Sound("shared")
    monkeypatch.setattr(feedback, "NSSound", _FakeNSSound)
    feedback.warm_up()
    assert calls == [("copy", "volume", 0), ("copy", "play")]


def test_warm_up_without_sounds_does_not_raise(monkeypatch, no_threads):
    _FakeNSSound._sound_to_return = None
    monkeypatch.setattr(feedback, "NSSound", _FakeNSSound)
    feedback.warm_up()

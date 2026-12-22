import threading

import numpy as np
import pytest

import audio
from audio import is_silent

SR = 16000


class _FakeRecorder:
    """Stands in for AVAudioRecorder: writes ten samples when it stops."""

    starts = True

    @classmethod
    def alloc(cls):
        return cls()

    def initWithURL_settings_error_(self, url, settings, _error):
        self.path, self.rate = url.path(), int(settings["AVSampleRateKey"])
        return self, None

    def setMeteringEnabled_(self, _on):
        pass

    def record(self):
        return self.starts

    def updateMeters(self):
        pass

    def peakPowerForChannel_(self, _channel):
        return -12.5

    def stop(self):
        audio.save_wav(np.full(10, 0.5, dtype=np.float32), self.rate, self.path)


def test_pure_silence_is_silent():
    samples = np.zeros(SR * 2, dtype=np.float32)
    assert is_silent(samples, SR) is True


def test_loud_burst_with_quiet_background_is_not_silent():
    samples = np.full(SR * 2, 0.01, dtype=np.float32)
    samples[SR:SR + int(SR * 0.1)] = 0.5
    assert is_silent(samples, SR) is False


def test_signal_below_peak_floor_is_silent_regardless_of_rise():
    samples = np.full(SR * 2, 0.001, dtype=np.float32)  # ~ -60 dBFS
    assert is_silent(samples, SR) is True


def test_burst_barely_above_noise_floor_is_silent():
    # background ~ -40 dBFS, burst ~ -34 dBFS: only a 6 dB rise, below
    # the 10 dB threshold, so this should still be dropped as noise.
    samples = np.full(SR * 2, 0.01, dtype=np.float32)
    samples[SR:SR + int(SR * 0.1)] = 0.02
    assert is_silent(samples, SR) is True


def test_record_returns_the_audio_and_reports_the_level(monkeypatch):
    monkeypatch.setattr(audio, "AVAudioRecorder", _FakeRecorder)
    levels, stop_event = [], threading.Event()

    def on_chunk(level):
        levels.append(level)
        stop_event.set()

    samples = audio.record(stop_event, sample_rate=SR, on_chunk=on_chunk)

    assert levels == [-12.5]
    assert samples.dtype == np.float32
    np.testing.assert_allclose(samples, np.full(10, 0.5), atol=1e-3)


def test_record_without_on_chunk_does_not_raise(monkeypatch):
    monkeypatch.setattr(audio, "AVAudioRecorder", _FakeRecorder)
    stop_event = threading.Event()
    stop_event.set()
    assert audio.record(stop_event, sample_rate=SR).size == 10


def test_a_microphone_that_does_not_start_is_an_error(monkeypatch):
    monkeypatch.setattr(audio, "AVAudioRecorder", type("_Dead", (_FakeRecorder,), {"starts": False}))
    with pytest.raises(RuntimeError):
        audio.record(threading.Event(), sample_rate=SR)

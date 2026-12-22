import tempfile
import threading
import wave
from pathlib import Path

import numpy as np
import objc
from Foundation import NSURL

# Apple's own recorder. It writes the file itself, so a busy Python can't lose
# audio. PortAudio called Python 1,000 times a second (macOS logged about 30
# dropouts a second), and it could hang forever while stopping.
_avfoundation: dict = {}
objc.loadBundle(
    "AVFoundation", _avfoundation, bundle_path="/System/Library/Frameworks/AVFoundation.framework"
)
objc.registerMetaDataForSelector(
    b"AVAudioRecorder", b"initWithURL:settings:error:",
    {"arguments": {4: {"type_modifier": objc._C_OUT}}},
)
AVAudioRecorder = _avfoundation["AVAudioRecorder"]

LEVEL_INTERVAL_SECS = 0.05


def peak_dbfs(samples: np.ndarray) -> float:
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    if peak <= 0:
        return -120.0
    return 20 * np.log10(peak)


def estimate_noise_floor_dbfs(
    samples: np.ndarray, sample_rate: int, floor_fraction: float = 0.2
) -> float:
    frame_len = max(1, int(sample_rate * 0.02))
    n_frames = len(samples) // frame_len
    if n_frames == 0:
        return peak_dbfs(samples)
    frames = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    frame_rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    frame_rms.sort()
    n_floor = max(1, int(n_frames * floor_fraction))
    mean_rms = float(np.mean(frame_rms[:n_floor]))
    if mean_rms <= 0:
        return -120.0
    return 20 * np.log10(mean_rms)


def is_silent(
    samples: np.ndarray,
    sample_rate: int,
    peak_floor_dbfs: float = -55.0,
    rise_db: float = 10.0,
) -> bool:
    peak = peak_dbfs(samples)
    if peak < peak_floor_dbfs:
        return True
    noise_floor = estimate_noise_floor_dbfs(samples, sample_rate)
    return bool((peak - noise_floor) < rise_db)


def record(
    stop_event: threading.Event, sample_rate: int = 16000, on_chunk=None
) -> np.ndarray:
    """Records until stop_event is set. on_chunk gets the level in dBFS, 20 times a second."""
    settings = {
        "AVFormatIDKey": int.from_bytes(b"lpcm", "big"),
        "AVSampleRateKey": float(sample_rate),
        "AVNumberOfChannelsKey": 1,
        "AVLinearPCMBitDepthKey": 16,
        "AVLinearPCMIsFloatKey": False,
        "AVLinearPCMIsBigEndianKey": False,
    }
    with tempfile.TemporaryDirectory() as folder, objc.autorelease_pool():
        path = str(Path(folder) / "recording.wav")
        recorder, error = AVAudioRecorder.alloc().initWithURL_settings_error_(
            NSURL.fileURLWithPath_(path), settings, None
        )
        if recorder is None:
            raise RuntimeError(f"can't use the microphone: {error}")
        recorder.setMeteringEnabled_(True)
        if not recorder.record():
            raise RuntimeError("the microphone did not start")
        try:
            while not stop_event.wait(LEVEL_INTERVAL_SECS):
                if on_chunk is not None:
                    recorder.updateMeters()
                    on_chunk(recorder.peakPowerForChannel_(0))
        finally:
            recorder.stop()
        with wave.open(path, "rb") as wav:
            data = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    return data.astype(np.float32) / 32768


def save_wav(samples: np.ndarray, sample_rate: int, path: str) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    int_samples = (clipped * 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(int_samples.tobytes())

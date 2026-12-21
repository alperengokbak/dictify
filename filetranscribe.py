import os
import tempfile
from pathlib import Path

import spawn
from transcribe import TranscribeError, transcribe


class FileTranscribeError(Exception):
    pass


def save_transcript(input_path: str, text: str) -> Path:
    """Saves the text next to the recording as "name.txt", or "name 2.txt" and
    so on when that is taken. Mode "x" creates a new file or fails, and it also
    fails on a link, so this never changes a file that is already there."""
    recording = Path(input_path)
    for number in range(1, 1000):
        path = recording.with_name(recording.stem + ("" if number == 1 else f" {number}") + ".txt")
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(text)
        except FileExistsError:
            continue
        return path
    raise FileTranscribeError(f"no free file name for the text of {recording.name}")


def transcribe_file(input_path: str, config: dict) -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = str(Path(tmpdir) / "converted.wav")
        cmd = [
            config.get("ffmpeg_binary", "ffmpeg"),
            "-y",
            # Dictify opens the recording and hands it over: ffmpeg runs without
            # Dictify's permissions and may not open files in Downloads itself.
            "-i", "/dev/fd/0",
            "-ar", "16000",
            "-ac", "1",
            "-f", "wav",
            wav_path,
        ]
        try:
            recording = os.open(input_path, os.O_RDONLY)
        except OSError as exc:
            raise FileTranscribeError(f"can't open the recording: {exc}") from exc
        try:
            result = spawn.run(cmd, stdin=recording)
        except FileNotFoundError as exc:
            raise FileTranscribeError(f"ffmpeg not found: {exc}") from exc
        finally:
            os.close(recording)

        if result.returncode != 0:
            raise FileTranscribeError(f"ffmpeg conversion failed: {result.stderr.strip()}")

        try:
            return transcribe(wav_path, config)
        except TranscribeError as exc:
            raise FileTranscribeError(f"transcription failed: {exc}") from exc

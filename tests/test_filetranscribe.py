import os
from unittest.mock import MagicMock, patch

import pytest

import filetranscribe
import transcribe

CONFIG = {
    "whisper_binary": "/opt/homebrew/bin/whisper-cli",
    "whisper_model_path": "/config/models/ggml-medium.bin",
    "ffmpeg_binary": "/opt/homebrew/bin/ffmpeg",
}


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "some.mp4"
    path.write_bytes(b"dummy recording")
    return str(path)


@patch("filetranscribe.spawn.run", side_effect=FileNotFoundError("no such file"))
def test_transcribe_file_raises_error_when_ffmpeg_missing(mock_run, recording):
    with pytest.raises(filetranscribe.FileTranscribeError):
        filetranscribe.transcribe_file(recording, CONFIG)


@patch("filetranscribe.spawn.run")
def test_transcribe_file_raises_error_when_ffmpeg_conversion_fails(mock_run, recording):
    mock_run.return_value = MagicMock(returncode=1, stderr="invalid data found")
    with pytest.raises(filetranscribe.FileTranscribeError):
        filetranscribe.transcribe_file(recording, CONFIG)


@patch("filetranscribe.transcribe")
@patch("filetranscribe.spawn.run")
def test_transcribe_file_calls_transcribe_on_converted_wav(mock_run, mock_transcribe, recording):
    mock_run.return_value = MagicMock(returncode=0, stderr="")
    mock_transcribe.return_value = ("hello world", "en")

    text, lang = filetranscribe.transcribe_file(recording, CONFIG)

    assert text == "hello world"
    assert lang == "en"
    # ffmpeg gets the open recording, not a path it may not be allowed to read
    ffmpeg_cmd = mock_run.call_args[0][0]
    assert ffmpeg_cmd[ffmpeg_cmd.index("-i") + 1] == "/dev/fd/0"
    assert isinstance(mock_run.call_args[1]["stdin"], int)
    # transcribe() must have been called with a wav path, not the original file
    called_wav_path = mock_transcribe.call_args[0][0]
    assert called_wav_path.endswith(".wav")


@patch("filetranscribe.transcribe", side_effect=transcribe.TranscribeError("boom"))
@patch("filetranscribe.spawn.run")
def test_transcribe_file_wraps_transcribe_error(mock_run, mock_transcribe, recording):
    mock_run.return_value = MagicMock(returncode=0, stderr="")
    with pytest.raises(filetranscribe.FileTranscribeError):
        filetranscribe.transcribe_file(recording, CONFIG)


def test_transcribe_file_reports_an_unreadable_recording(tmp_path):
    with pytest.raises(filetranscribe.FileTranscribeError):
        filetranscribe.transcribe_file(str(tmp_path / "missing.mp3"), CONFIG)


def test_save_transcript_uses_the_recording_name(tmp_path):
    path = filetranscribe.save_transcript(str(tmp_path / "v1.2 talk.mp3"), "Bugün")
    assert path == tmp_path / "v1.2 talk.txt"
    assert path.read_text(encoding="utf-8") == "Bugün"


def test_save_transcript_never_overwrites(tmp_path):
    (tmp_path / "notes.txt").write_text("my own notes")
    (tmp_path / "notes 2.txt").write_text("more notes")
    assert filetranscribe.save_transcript(str(tmp_path / "notes.mp3"), "text") == tmp_path / "notes 3.txt"
    assert (tmp_path / "notes.txt").read_text() == "my own notes"
    assert (tmp_path / "notes 2.txt").read_text() == "more notes"


@pytest.mark.parametrize("target_exists", [True, False])
def test_save_transcript_does_not_follow_a_planted_link(tmp_path, target_exists):
    # A zip from someone else can hold lecture.mp3 and a link lecture.txt -> ~/.zshrc.
    target = tmp_path / "home" / ".zshrc"
    target.parent.mkdir()
    if target_exists:
        target.write_text("export IMPORTANT=1")
    folder = tmp_path / "lecture"
    folder.mkdir()
    os.symlink(target, folder / "lecture.txt")

    path = filetranscribe.save_transcript(str(folder / "lecture.mp3"), "spoken words")

    assert path == folder / "lecture 2.txt"
    assert target.exists() == target_exists
    if target_exists:
        assert target.read_text() == "export IMPORTANT=1"

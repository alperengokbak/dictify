import json
import re
import sys
import tempfile
import wave
from pathlib import Path

import requests

import spawn
import whisper_server

_LANGUAGE_NAME_TO_CODE = {"english": "en", "turkish": "tr"}

# Whisper annotates non-speech audio with bracketed tags - "[BLANK_AUDIO]",
# "[inaudible]", "(banging)" - and emits them as their own segments. They are
# not speech and must never reach the paste buffer: observed live via
# history.jsonl, a silent recording came through as a literal "[BLANK_AUDIO]"
# pasted into whatever the user was typing in.
#
# Deliberately only matches a segment that is ENTIRELY one bracketed run.
# Stripping bracketed text anywhere would eat real speech - "I installed
# English (UK) and English (US)" is genuine content, not an annotation.
# Known limitation: an annotation Whisper packs into the same segment as
# real speech survives this. Every case seen so far has been its own
# segment, so this stays conservative rather than guessing at the rest.
#
# "Altyazı M.K." is a subtitle credit from Whisper's training data: what fixed
# Turkish writes when there is only noise.
_ARTIFACT_SEGMENT_RE = re.compile(r"^(?:[\[(][^\[\]()]*[\])]|Altyazı M\.(?: ?K\.?)?)$")


def _join_segment_text(segments) -> str:
    """Joins Whisper's segments into one line, dropping non-speech
    annotation segments. Returns "" if there was no actual speech, which
    dictate.py already treats as "nothing to paste".

    Whisper starts a segment that begins a new word with a space; one
    without it continues the previous word (Whisper can split mid-word).
    Space-joining every segment turned "dinleyelim" into "dinley elim"."""
    joined = ""
    for seg in segments:
        raw = seg["text"]
        stripped = raw.strip()
        if not stripped or _ARTIFACT_SEGMENT_RE.match(stripped):
            continue
        if joined and raw[:1].isspace():
            joined += " "
        joined += stripped
    return joined

# Server-side inference time scales with audio length, so a flat timeout would
# make "Transcribe File..." strictly worse for long files: it would burn the
# whole timeout and THEN pay the full whisper-cli cost on top.
INFERENCE_TIMEOUT_FLOOR_SECS = 30
INFERENCE_TIMEOUT_PER_AUDIO_SEC = 2

GLOSSARY_PROMPT_MIN_SECS = 2.0

# "auto" is narrowed to the two languages Dictify is for - see _pick_auto_language.
# Only the server path does this fully: whisper-cli's JSON carries no probabilities.
AUTO_LANGUAGE_MIN_PROBABILITY = 0.8
TURKISH_TO_ENGLISH_MIN_RATIO = 0.1

# The language probabilities only cover the first 30 s of audio, and a wrong first
# guess means transcribing twice. Fine for a dictation, not for a long file.
LANGUAGE_GUESS_MAX_SECS = 30.0
_last_language = "en"  # only decides which language is tried first, never the result


class TranscribeError(Exception):
    pass


def _parse_whisper_json(json_path: str) -> tuple[str, str]:
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    segments = data.get("transcription", [])
    text = _join_segment_text(segments)
    language = data.get("result", {}).get("language", "unknown")
    return text, language


def transcribe(wav_path: str, config: dict) -> tuple[str, str]:
    try:
        base_url = whisper_server.ensure_running(config)
        return _transcribe_via_server(wav_path, base_url, config)
    except (
        whisper_server.WhisperServerError,
        requests.RequestException,
        OSError,
        ValueError,
        KeyError,
        AttributeError,
    ) as exc:
        # Falls back on ANY server-path failure, not just connection-level
        # ones - a malformed/unexpected JSON response (ValueError/KeyError/
        # AttributeError) or an unreadable wav (OSError) should degrade to
        # the subprocess path exactly like a connection failure would, same
        # defensive stance cleanup.py already takes for its own Ollama
        # response parsing. Logged because a permanently-failing server path
        # is otherwise invisible - the app just silently stays slow.
        print(
            f"[dictify diag] whisper-server path failed ({exc!r}); falling back to subprocess",
            file=sys.stderr,
        )
        return _transcribe_via_subprocess(wav_path, config)


def _wav_duration_secs(wav_path: str) -> float | None:
    """Playing time of the wav, or None if it can't be read."""
    try:
        with wave.open(wav_path, "rb") as wav:
            frame_rate = wav.getframerate()
            return wav.getnframes() / frame_rate if frame_rate else 0
    except (OSError, wave.Error, EOFError):
        return None


def _inference_timeout_secs(wav_path: str) -> float:
    """Scales the server request timeout with the audio's own length - live
    dictation clips keep the 30s floor, a 20-minute file gets 40 minutes."""
    duration = _wav_duration_secs(wav_path)
    if duration is None:
        # Unreadable/truncated/not-a-wav: the timeout is a safety net, not a
        # reason to fail the transcription - fall back to the floor.
        return INFERENCE_TIMEOUT_FLOOR_SECS
    return max(INFERENCE_TIMEOUT_FLOOR_SECS, duration * INFERENCE_TIMEOUT_PER_AUDIO_SEC)


def _glossary_prompt(wav_path: str, config: dict) -> str | None:
    """The glossary as Whisper's prompt hint, or None. Skipped for clips
    shorter than GLOSSARY_PROMPT_MIN_SECS: with too little audio to anchor
    on, Whisper echoes the prompt instead of transcribing - a 1.7 s
    "Tamam, teşekkürler." came back as "Code, Xcode, SwiftUI, Jürgen
    Müller, DeepL, Arc". An unreadable wav keeps the prompt (old behavior)."""
    glossary = config.get("glossary") or []
    if not glossary:
        return None
    duration = _wav_duration_secs(wav_path)
    if duration is not None and duration < GLOSSARY_PROMPT_MIN_SECS:
        return None
    # Whisper copies the style of the prompt: without the full stop at the end it
    # left out full stops in the text too (20 of 24 written, with it all 24).
    return ", ".join(glossary) + "."


def _is_glossary_echo(text: str, glossary) -> bool:
    """True when the transcript is nothing but glossary words - the prompt
    leaking through rather than speech. Needs at least two words, so a
    deliberately dictated single term ("Xcode.") is kept."""
    glossary_words = {w.lower() for term in (glossary or []) for w in term.split()}
    words = [w.lower() for w in re.findall(r"[^\W_]+", text)]
    return len(words) >= 2 and all(w in glossary_words for w in words)


# The same words again and again without a pause, as Whisper writes them when it is stuck.
# People do say "I don't know, I don't know", so a short phrase needs four in a row and
# a long one three. Single words ("no no no no") are left alone.
_LOOP_RE = re.compile(
    r"(?<!\S)(?:"
    r"(?P<short>\S+(?:\s+\S+){1,4}?)(?:\s+(?P=short)){3,}"
    r"|(?P<long>\S+(?:\s+\S+){5,39}?)(?:\s+(?P=long)){2,}"
    r")(?!\S)"
)


def _collapse_loops(text: str) -> str:
    """Keeps one of each phrase that Whisper repeated in a loop."""
    return _LOOP_RE.sub(lambda m: m.group("short") or m.group("long"), text)


def _language_code(name: str | None) -> str:
    name = (name or "unknown").lower()
    return _LANGUAGE_NAME_TO_CODE.get(name, name)


def _pick_auto_language(payload: dict) -> str:
    """For language "auto": "en" or "tr", from the detector's probabilities.

    A confident detection is right. An unsure one leans to English: a short
    "Evet." gives en 0.20, tr 0.03, and in English it comes out as "Amen.". Real
    English gives Turkish almost nothing (en 0.60, tr 0.007), so the ratio tells
    them apart, not the larger number. The languages spoken before don't count:
    that turned a short Turkish answer after English dictations into English.
    Comparing the confidence of both transcripts does NOT work: forced English on
    Turkish speech is a confident translation."""
    detected = _language_code(payload.get("detected_language") or payload.get("language"))
    probability = payload.get("detected_language_probability")
    if detected in ("en", "tr") and (
        probability is None or probability >= AUTO_LANGUAGE_MIN_PROBABILITY
    ):
        return detected
    odds = payload.get("language_probabilities") or {}
    if odds.get("tr", 0) > TURKISH_TO_ENGLISH_MIN_RATIO * odds.get("en", 0):
        return "tr"
    return "en"


def _post_inference(
    wav_path: str, base_url: str, language: str, prompt: str | None, detect: bool = False
) -> dict:
    data = {"response_format": "verbose_json", "language": language}
    if not detect:
        # Without this the server works out the probabilities of all languages,
        # which costs as much time as the transcription itself.
        data["no_language_probabilities"] = "true"
    # Whisper reads 30 s at a time and passes its last words on to the next part. When it
    # repeats a sentence there, the repetition feeds itself: a pause in a long dictation
    # gave the same sentence 24 times. With the glossary in front of every part this
    # stopped, and names are right in all of them. Without a glossary nothing is passed on.
    if prompt:
        data["prompt"] = prompt
        data["carry_initial_prompt"] = "true"
    else:
        data["max_context"] = "0"
    with open(wav_path, "rb") as f:
        resp = requests.post(
            f"{base_url}/inference",
            files={"file": f},
            data=data,
            timeout=_inference_timeout_secs(wav_path),
        )
    resp.raise_for_status()
    return resp.json()


def _transcribe_via_server(wav_path: str, base_url: str, config: dict) -> tuple[str, str]:
    global _last_language
    language = config.get("language", "auto")
    prompt = _glossary_prompt(wav_path, config)
    if language == "auto":
        # Language "auto" makes the server read the audio three times. A guess with
        # the probabilities takes two, and one more only when the guess was wrong.
        duration = _wav_duration_secs(wav_path)
        guess = "auto" if duration and duration > LANGUAGE_GUESS_MAX_SECS else _last_language
        payload = _post_inference(wav_path, base_url, guess, prompt, detect=True)
        used = _language_code(payload.get("language")) if guess == "auto" else guess
        language = _last_language = _pick_auto_language(payload)
        odds = payload.get("language_probabilities") or {}
        print(
            f"Dictify: auto chose {language} for {duration or 0:.1f} s (detected "
            f"{payload.get('detected_language')} {payload.get('detected_language_probability')}, "
            f"tr {odds.get('tr', 0):.3f}, en {odds.get('en', 0):.3f})",
            file=sys.stderr, flush=True,
        )
        if language != used:
            payload = _post_inference(wav_path, base_url, language, prompt)
    else:
        payload = _post_inference(wav_path, base_url, language, prompt)

    # whisper-server's top-level "text" field is meant for human-readable
    # display and embeds literal newlines between (and sometimes mid-word
    # within) segments - e.g. "speech-to-\ntext transcription". Pasting that
    # verbatim splits the transcript across multiple lines/rows instead of
    # one continuous sentence. Reconstruct from "segments" instead, exactly
    # like _parse_whisper_json already does for the subprocess path.
    text = _join_segment_text(payload.get("segments", []))
    if prompt and _is_glossary_echo(text, config.get("glossary")):
        payload = _post_inference(wav_path, base_url, language, None)
        text = _join_segment_text(payload.get("segments", []))
    elif prompt and _LOOP_RE.search(text):
        # Still stuck. The words said during a loop are lost, so listen once more
        # without any text before it. Names can be wrong then, sentences are not.
        print("Dictify: the text repeats itself, transcribing again", file=sys.stderr, flush=True)
        payload = _post_inference(wav_path, base_url, language, None)
        text = _join_segment_text(payload.get("segments", [])) or text
    return _collapse_loops(text), language


def _transcribe_via_subprocess(wav_path: str, config: dict) -> tuple[str, str]:
    requested = config.get("language", "auto")
    text, language = _run_whisper_cli(wav_path, config, requested)
    if requested == "auto" and language not in ("en", "tr", "unknown"):
        # Short Turkish is often taken for another language, short English is not.
        text, language = _run_whisper_cli(wav_path, config, "tr")
    return text, language


def _run_whisper_cli(wav_path: str, config: dict, language: str) -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as tmpdir:
        out_prefix = str(Path(tmpdir) / "out")
        cmd = [
            config["whisper_binary"],
            "-m", config["whisper_model_path"],
            "-f", wav_path,
            "-l", language,
            "-np",
            "-oj",
            "-of", out_prefix,
        ]
        prompt = _glossary_prompt(wav_path, config)
        if prompt:
            cmd += ["--prompt", prompt, "--carry-initial-prompt"]
        else:
            cmd += ["--max-context", "0"]
        try:
            result = spawn.run(cmd)
        except FileNotFoundError as exc:
            raise TranscribeError(f"whisper-cli binary not found: {exc}") from exc

        if result.returncode != 0:
            raise TranscribeError(f"whisper-cli failed: {result.stderr.strip()}")

        json_path = out_prefix + ".json"
        if not Path(json_path).exists():
            raise TranscribeError("whisper-cli did not produce output JSON")

        try:
            text, language = _parse_whisper_json(json_path)
            return _collapse_loops(text), language
        except (KeyError, json.JSONDecodeError, OSError) as exc:
            raise TranscribeError(f"failed to parse whisper-cli output: {exc}") from exc

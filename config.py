import json
import os
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "dictify"
CONFIG_PATH = CONFIG_DIR / "config.json"


def _detect_homebrew_bin_dir() -> str:
    """Homebrew installs to /opt/homebrew on Apple Silicon and /usr/local on
    Intel Macs. Detect which one is actually present on this machine rather
    than hardcoding the Apple Silicon path, so whisper-cli/ffmpeg resolve
    correctly out of the box on both architectures. Falls back to the
    Apple Silicon path if neither is found (e.g. Homebrew isn't installed
    yet) - install.sh will have put a real brew prefix in place by the
    time this default actually gets used."""
    for candidate in ("/opt/homebrew/bin", "/usr/local/bin"):
        if Path(candidate).is_dir():
            return candidate
    return "/opt/homebrew/bin"


_HOMEBREW_BIN = _detect_homebrew_bin_dir()

DEFAULT_CONFIG = {
    "hotkey": "<ctrl>+<alt>+<cmd>+<d>",
    # A spare mouse button that also records: 0 = off, 4 = back, 5 = forward (same mode as the hotkey).
    "mouse_button": 0,
    "whisper_binary": f"{_HOMEBREW_BIN}/whisper-cli",
    "whisper_server_binary": f"{_HOMEBREW_BIN}/whisper-server",
    "whisper_model_path": str(CONFIG_DIR / "models" / "ggml-large-v3-turbo-q8_0.bin"),
    "ffmpeg_binary": f"{_HOMEBREW_BIN}/ffmpeg",
    "ollama_url": "http://localhost:11434",
    "ollama_model": "qwen2.5:3b",
    "cleanup_enabled": True,
    "silence_peak_floor_dbfs": -55.0,
    "silence_rise_db": 10.0,
    "language": "auto",
    "glossary": [],
    "style": "default",
    "recording_mode": "toggle",
    "history_enabled": True,
    "history_limit": 200,
    "sound_feedback_enabled": True,
    "app_profiles": [],
}


def private_opener(path, flags):
    """For open(..., opener=private_opener): a new file is readable by this account only."""
    return os.open(path, flags, 0o600)


def secure_config_dir() -> None:
    """Dictations, settings and backups are private: other accounts on this Mac
    can't enter the folder. Also repairs a folder made by an older version."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    CONFIG_DIR.chmod(0o700)


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        save_config(DEFAULT_CONFIG)
        return dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return dict(DEFAULT_CONFIG)
    merged = dict(DEFAULT_CONFIG)
    merged.update(data)
    return merged


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(CONFIG_PATH, "w", encoding="utf-8", opener=private_opener) as f:
        json.dump(cfg, f, indent=2)

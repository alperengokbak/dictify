import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from config import CONFIG_DIR, private_opener

HISTORY_PATH = CONFIG_DIR / "history.jsonl"
VIEW_NAME = "history-view.txt"  # what "Show History" opens; lives next to HISTORY_PATH
# Up to version 1.0 that copy was in the temporary folder and outlived "Clear History".
OLD_VIEW_PATH = Path(tempfile.gettempdir()) / "dictify-history.txt"


def append_entry(
    raw_text: str, final_text: str, language: str, style: str, limit: int = 200
) -> None:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "language": language,
        "style": style,
        "raw_text": raw_text,
        "final_text": final_text,
    }
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY_PATH, "a", encoding="utf-8", opener=private_opener) as f:
        f.write(json.dumps(entry) + "\n")
    _trim_to_limit(limit)


def _trim_to_limit(limit: int) -> None:
    entries = load_history()
    if len(entries) > limit:
        trimmed = entries[-limit:]
        with open(HISTORY_PATH, "w", encoding="utf-8", opener=private_opener) as f:
            for entry in trimmed:
                f.write(json.dumps(entry) + "\n")


def load_history() -> list[dict]:
    if not HISTORY_PATH.exists():
        return []
    entries = []
    with open(HISTORY_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def write_view(text: str) -> Path:
    path = HISTORY_PATH.with_name(VIEW_NAME)
    path.unlink(missing_ok=True)
    with open(path, "x", encoding="utf-8", opener=private_opener) as f:
        f.write(text)
    return path


def clear_history() -> None:
    """Removes the history and every readable copy "Show History" made of it."""
    for path in (HISTORY_PATH, HISTORY_PATH.with_name(VIEW_NAME), OLD_VIEW_PATH):
        path.unlink(missing_ok=True)

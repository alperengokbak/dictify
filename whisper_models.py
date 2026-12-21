import hashlib
from pathlib import Path
from typing import Callable, Optional

import uuid

import requests

MODEL_SIZE_ORDER = ["tiny", "base", "small", "medium", "large-v3-turbo-q8_0", "large-v3"]

MODEL_LABELS = {
    "tiny": "Tiny (75 MB)",
    "base": "Base (142 MB)",
    "small": "Small (466 MB)",
    "medium": "Medium (1.5 GB)",
    "large-v3-turbo-q8_0": "Large Turbo (874 MB, recommended)",
    "large-v3": "Large (2.9 GB)",
}

# A fixed revision with the SHA-256 Hugging Face lists for each file. A download
# that differs is thrown away. install.sh has the same two values for the
# default, "large-v3-turbo-q8_0". On 60 FLEURS clips (21 Dec 2026) it made 6.3% word errors
# in Turkish and 3.9% in English; medium made 9.7% and 4.0% with twice the memory.
_MODEL_URL_TEMPLATE = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/"
    "5359861c739e955e79d9a303bcbc70fb988958b1/ggml-{size}.bin"
)
MODEL_SHA256 = {
    "tiny": "be07e048e1e599ad46341c8d2a135645097a538221678b7acdd1b1919c6e1b21",
    "base": "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
    "small": "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
    "medium": "6c14d5adee5f86394037b4e4e8b59f1673b6cee10e3cf0b11bbdbee79c156208",
    "large-v3-turbo-q8_0": "317eb69c11673c9de1e1f0d459b253999804ec71ac4c23c17ecf5fbe24e259a1",
    "large-v3": "64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2",
}


def model_path_for_size(size: str, models_dir: Path) -> Path:
    return models_dir / f"ggml-{size}.bin"


def size_from_path(path: Path) -> Optional[str]:
    """Reverse lookup for pre-selecting the Preferences dropdown from the
    currently configured whisper_model_path. Returns None for anything
    that doesn't match a known size (e.g. a hand-configured custom path) -
    callers must handle that case rather than assume a match."""
    stem = path.stem
    if not stem.startswith("ggml-"):
        return None
    candidate = stem[len("ggml-"):]
    return candidate if candidate in MODEL_LABELS else None


def is_downloaded(size: str, models_dir: Path) -> bool:
    return model_path_for_size(size, models_dir).exists()


class ModelDownloadError(Exception):
    pass


def download_model(
    size: str,
    models_dir: Path,
    on_progress: Callable[[int, int], None],
    _get=None,
) -> Path:
    """Downloads ggml-<size>.bin into models_dir, atomically. Returns the
    final path on success. On any failure, the partial download is deleted
    and ModelDownloadError is raised - models_dir is left exactly as it was
    before the call started."""
    if size not in MODEL_LABELS:
        raise ValueError(f"unknown model size: {size!r}")

    get = _get or requests.get
    dest = model_path_for_size(size, models_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.with_suffix(dest.suffix + f".{uuid.uuid4().hex}.part")

    try:
        response = get(_MODEL_URL_TEMPLATE.format(size=size), stream=True, timeout=30)
        response.raise_for_status()
        total = int(response.headers.get("content-length", 0))
        downloaded = 0
        digest = hashlib.sha256()
        with open(part_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                f.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                on_progress(downloaded, total)
        if total and downloaded != total:
            raise OSError(f"truncated download: got {downloaded} of {total} bytes")
        if digest.hexdigest() != MODEL_SHA256[size]:
            raise OSError("the file is not the expected model (SHA-256 differs)")
        part_path.rename(dest)
        return dest
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        raise ModelDownloadError(f"failed to download {size} model: {exc}") from exc

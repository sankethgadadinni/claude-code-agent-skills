from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4


@dataclass(slots=True)
class SavedUploadFile:
    id: int | None
    batch_id: str
    original_name: str
    blob_name: str
    blob_url: str
    sas_url: str
    sas_expires_at: datetime | None
    size_bytes: int
    mime_type: str


@dataclass(slots=True)
class UploadBatch:
    session_id: str
    batch_id: str
    blob_prefix: str
    files: list[SavedUploadFile]


def build_batch_id() -> str:
    return uuid4().hex


def build_blob_name(*, blob_prefix: str, batch_id: str, original_name: str, used_names: set[str]) -> str:
    safe_name = _dedupe_name(_safe_name(original_name), used_names)
    return Path(blob_prefix, batch_id, safe_name).as_posix()


def _safe_name(filename: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-.")
    return clean or "uploaded-file"


def _dedupe_name(filename: str, used_names: set[str]) -> str:
    if filename not in used_names:
        used_names.add(filename)
        return filename

    candidate_path = Path(filename)
    stem = candidate_path.stem or "uploaded-file"
    suffix = candidate_path.suffix

    index = 2
    while True:
        candidate = f"{stem}-{index}{suffix}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
        index += 1

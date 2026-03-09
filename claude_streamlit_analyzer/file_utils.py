from __future__ import annotations

import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable
from uuid import uuid4


@dataclass(slots=True)
class SavedUploadFile:
    original_name: str
    saved_path: Path
    relative_path: str
    size_bytes: int
    mime_type: str


@dataclass(slots=True)
class UploadSession:
    session_id: str
    session_path: Path
    relative_session_path: str
    files: list[SavedUploadFile]


def save_uploaded_files(
    upload_root: Path,
    workspace_root: Path,
    uploaded_files: Iterable[BinaryIO],
    max_size_bytes: int | None = None,
) -> UploadSession:
    session_id = uuid4().hex
    session_path = upload_root / session_id
    session_path.mkdir(parents=True, exist_ok=True)

    files: list[SavedUploadFile] = []
    used_names: set[str] = set()

    for uploaded_file in uploaded_files:
        original_name = getattr(uploaded_file, "name", "") or "uploaded-file"
        safe_name = _dedupe_name(_safe_name(original_name), used_names)
        saved_path = session_path / safe_name

        if hasattr(uploaded_file, "seek"):
            uploaded_file.seek(0)
        file_bytes = uploaded_file.read()

        if max_size_bytes is not None and len(file_bytes) > max_size_bytes:
            max_size_mb = max_size_bytes / (1024 * 1024)
            raise ValueError(f"File '{original_name}' exceeds the configured {max_size_mb:.0f} MB limit.")

        saved_path.write_bytes(file_bytes)

        mime_type, _ = mimetypes.guess_type(saved_path.name)
        files.append(
            SavedUploadFile(
                original_name=original_name,
                saved_path=saved_path,
                relative_path=saved_path.relative_to(workspace_root).as_posix(),
                size_bytes=len(file_bytes),
                mime_type=mime_type or "application/octet-stream",
            )
        )

    return UploadSession(
        session_id=session_id,
        session_path=session_path,
        relative_session_path=session_path.relative_to(workspace_root).as_posix(),
        files=files,
    )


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

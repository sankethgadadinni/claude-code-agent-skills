from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Iterable
from uuid import uuid4

import psycopg

from claude_streamlit_analyzer.file_utils import SavedUploadFile, UploadBatch


class DatabaseError(RuntimeError):
    """Raised when conversation persistence cannot be initialized or used."""


@dataclass(slots=True)
class AppSessionRecord:
    app_session_id: str
    claude_session_id: str | None
    title: str | None
    created_at: datetime
    updated_at: datetime
    file_count: int
    turn_count: int


@dataclass(slots=True)
class ConversationTurnRecord:
    id: int
    app_session_id: str
    claude_session_id: str | None
    user_query: str
    final_response: str
    prompt: str
    transcript: str
    created_at: datetime


def get_database_url() -> str:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise DatabaseError("DATABASE_URL is required for Postgres-backed session and history storage.")
    return database_url


def init_database(database_url: str) -> None:
    statements = [
        """
        CREATE TABLE IF NOT EXISTS app_sessions (
            app_session_id TEXT PRIMARY KEY,
            claude_session_id TEXT UNIQUE,
            title TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS uploaded_files (
            id BIGSERIAL PRIMARY KEY,
            app_session_id TEXT NOT NULL REFERENCES app_sessions(app_session_id) ON DELETE CASCADE,
            batch_id TEXT NOT NULL,
            original_name TEXT NOT NULL,
            stored_path TEXT,
            file_url TEXT,
            blob_name TEXT,
            blob_url TEXT,
            sas_url TEXT,
            sas_expires_at TIMESTAMPTZ,
            mime_type TEXT NOT NULL,
            size_bytes BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS stored_path TEXT",
        "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS file_url TEXT",
        "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS blob_name TEXT",
        "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS blob_url TEXT",
        "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS sas_url TEXT",
        "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS sas_expires_at TIMESTAMPTZ",
        """
        CREATE TABLE IF NOT EXISTS conversation_turns (
            id BIGSERIAL PRIMARY KEY,
            app_session_id TEXT NOT NULL REFERENCES app_sessions(app_session_id) ON DELETE CASCADE,
            claude_session_id TEXT,
            user_query TEXT NOT NULL,
            final_response TEXT NOT NULL,
            prompt TEXT NOT NULL,
            transcript TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_uploaded_files_app_session_created_at
            ON uploaded_files (app_session_id, created_at DESC)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_conversation_turns_app_session_created_at
            ON conversation_turns (app_session_id, created_at DESC)
        """,
    ]

    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                for statement in statements:
                    cursor.execute(statement)
            connection.commit()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to initialize Postgres schema: {exc}") from exc


def create_app_session(database_url: str) -> AppSessionRecord:
    app_session_id = uuid4().hex
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO app_sessions (app_session_id)
                    VALUES (%s)
                    RETURNING app_session_id, claude_session_id, title, created_at, updated_at
                    """,
                    (app_session_id,),
                )
                row = cursor.fetchone()
            connection.commit()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to create app session: {exc}") from exc

    if row is None:
        raise DatabaseError("Postgres did not return the created session.")

    return AppSessionRecord(
        app_session_id=row[0],
        claude_session_id=row[1],
        title=row[2],
        created_at=_ensure_utc(row[3]),
        updated_at=_ensure_utc(row[4]),
        file_count=0,
        turn_count=0,
    )


def list_app_sessions(database_url: str, limit: int = 50) -> list[AppSessionRecord]:
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        s.app_session_id,
                        s.claude_session_id,
                        s.title,
                        s.created_at,
                        s.updated_at,
                        COALESCE(f.file_count, 0) AS file_count,
                        COALESCE(t.turn_count, 0) AS turn_count
                    FROM app_sessions AS s
                    LEFT JOIN (
                        SELECT app_session_id, COUNT(*) AS file_count
                        FROM uploaded_files
                        GROUP BY app_session_id
                    ) AS f ON f.app_session_id = s.app_session_id
                    LEFT JOIN (
                        SELECT app_session_id, COUNT(*) AS turn_count
                        FROM conversation_turns
                        GROUP BY app_session_id
                    ) AS t ON t.app_session_id = s.app_session_id
                    ORDER BY s.updated_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                rows = cursor.fetchall()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to list app sessions: {exc}") from exc

    return [
        AppSessionRecord(
            app_session_id=row[0],
            claude_session_id=row[1],
            title=row[2],
            created_at=_ensure_utc(row[3]),
            updated_at=_ensure_utc(row[4]),
            file_count=row[5],
            turn_count=row[6],
        )
        for row in rows
    ]


def get_app_session(database_url: str, app_session_id: str) -> AppSessionRecord | None:
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        s.app_session_id,
                        s.claude_session_id,
                        s.title,
                        s.created_at,
                        s.updated_at,
                        COALESCE(f.file_count, 0) AS file_count,
                        COALESCE(t.turn_count, 0) AS turn_count
                    FROM app_sessions AS s
                    LEFT JOIN (
                        SELECT app_session_id, COUNT(*) AS file_count
                        FROM uploaded_files
                        GROUP BY app_session_id
                    ) AS f ON f.app_session_id = s.app_session_id
                    LEFT JOIN (
                        SELECT app_session_id, COUNT(*) AS turn_count
                        FROM conversation_turns
                        GROUP BY app_session_id
                    ) AS t ON t.app_session_id = s.app_session_id
                    WHERE s.app_session_id = %s
                    """,
                    (app_session_id,),
                )
                row = cursor.fetchone()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to load app session '{app_session_id}': {exc}") from exc

    if row is None:
        return None

    return AppSessionRecord(
        app_session_id=row[0],
        claude_session_id=row[1],
        title=row[2],
        created_at=_ensure_utc(row[3]),
        updated_at=_ensure_utc(row[4]),
        file_count=row[5],
        turn_count=row[6],
    )


def add_uploaded_files(database_url: str, upload_batch: UploadBatch) -> None:
    records = [
        (
            upload_batch.session_id,
            saved_file.batch_id,
            saved_file.original_name,
            saved_file.blob_name,
            saved_file.sas_url,
            saved_file.blob_name,
            saved_file.blob_url,
            saved_file.sas_url,
            saved_file.sas_expires_at,
            saved_file.mime_type,
            saved_file.size_bytes,
        )
        for saved_file in upload_batch.files
    ]
    if not records:
        return

    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO uploaded_files (
                        app_session_id,
                        batch_id,
                        original_name,
                        stored_path,
                        file_url,
                        blob_name,
                        blob_url,
                        sas_url,
                        sas_expires_at,
                        mime_type,
                        size_bytes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    records,
                )
                cursor.execute(
                    """
                    UPDATE app_sessions
                    SET updated_at = NOW()
                    WHERE app_session_id = %s
                    """,
                    (upload_batch.session_id,),
                )
            connection.commit()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to store uploaded file metadata: {exc}") from exc


def list_uploaded_files(database_url: str, app_session_id: str) -> list[SavedUploadFile]:
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        id,
                        batch_id,
                        original_name,
                        COALESCE(blob_name, stored_path) AS blob_name,
                        COALESCE(blob_url, file_url) AS blob_url,
                        COALESCE(sas_url, file_url) AS sas_url,
                        sas_expires_at,
                        mime_type,
                        size_bytes
                    FROM uploaded_files
                    WHERE app_session_id = %s
                    ORDER BY created_at ASC, id ASC
                    """,
                    (app_session_id,),
                )
                rows = cursor.fetchall()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to list uploaded files: {exc}") from exc

    return [
        SavedUploadFile(
            id=row[0],
            batch_id=row[1],
            original_name=row[2],
            blob_name=row[3],
            blob_url=row[4],
            sas_url=row[5],
            sas_expires_at=_ensure_optional_utc(row[6]),
            size_bytes=row[8],
            mime_type=row[7],
        )
        for row in rows
    ]


def update_uploaded_file_access(database_url: str, saved_files: list[SavedUploadFile]) -> None:
    records = [
        (saved_file.sas_url, saved_file.sas_expires_at, saved_file.id)
        for saved_file in saved_files
        if saved_file.id is not None
    ]
    if not records:
        return

    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.executemany(
                    """
                    UPDATE uploaded_files
                    SET file_url = %s, sas_url = %s, sas_expires_at = %s
                    WHERE id = %s
                    """,
                    [(sas_url, sas_url, sas_expires_at, file_id) for sas_url, sas_expires_at, file_id in records],
                )
            connection.commit()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to refresh stored SAS URLs: {exc}") from exc


def update_claude_session_id(database_url: str, app_session_id: str, claude_session_id: str) -> None:
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE app_sessions
                    SET claude_session_id = %s, updated_at = NOW()
                    WHERE app_session_id = %s
                    """,
                    (claude_session_id, app_session_id),
                )
            connection.commit()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to store Claude session ID: {exc}") from exc


def add_conversation_turn(
    database_url: str,
    *,
    app_session_id: str,
    claude_session_id: str | None,
    user_query: str,
    final_response: str,
    prompt: str,
    transcript: Iterable[str],
) -> None:
    title = user_query.strip()[:120] or "Untitled session"
    transcript_text = "\n\n".join(transcript)

    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO conversation_turns (
                        app_session_id,
                        claude_session_id,
                        user_query,
                        final_response,
                        prompt,
                        transcript
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        app_session_id,
                        claude_session_id,
                        user_query,
                        final_response,
                        prompt,
                        transcript_text,
                    ),
                )
                cursor.execute(
                    """
                    UPDATE app_sessions
                    SET
                        title = COALESCE(title, %s),
                        updated_at = NOW()
                    WHERE app_session_id = %s
                    """,
                    (title, app_session_id),
                )
            connection.commit()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to store conversation turn: {exc}") from exc


def list_conversation_turns(database_url: str, app_session_id: str, limit: int = 50) -> list[ConversationTurnRecord]:
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, app_session_id, claude_session_id, user_query, final_response, prompt, transcript, created_at
                    FROM conversation_turns
                    WHERE app_session_id = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s
                    """,
                    (app_session_id, limit),
                )
                rows = cursor.fetchall()
    except psycopg.Error as exc:
        raise DatabaseError(f"Failed to load conversation history: {exc}") from exc

    return [
        ConversationTurnRecord(
            id=row[0],
            app_session_id=row[1],
            claude_session_id=row[2],
            user_query=row[3],
            final_response=row[4],
            prompt=row[5],
            transcript=row[6],
            created_at=_ensure_utc(row[7]),
        )
        for row in rows
    ]


def _ensure_optional_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return _ensure_utc(value)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)

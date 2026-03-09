from __future__ import annotations

import mimetypes
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import BinaryIO, Iterable

from azure.storage.blob import BlobSasPermissions, BlobServiceClient, ContentSettings, generate_blob_sas

from claude_streamlit_analyzer.file_utils import SavedUploadFile, UploadBatch, build_batch_id, build_blob_name


class BlobStorageError(RuntimeError):
    """Raised when Azure Blob Storage is not configured or an upload fails."""


@dataclass(slots=True)
class AzureBlobConfig:
    connection_string: str
    container_name: str
    account_name: str
    account_key: str
    account_url: str
    sas_ttl_hours: int
    session_prefix: str


def get_blob_config() -> AzureBlobConfig:
    connection_string = os.environ.get("AZURE_BLOB_CONNECTION_STRING", "").strip()
    container_name = os.environ.get("AZURE_BLOB_CONTAINER", "").strip()
    session_prefix = os.environ.get("AZURE_BLOB_SESSION_PREFIX", "sessions").strip().strip("/")
    sas_ttl_hours = _get_positive_int_env("AZURE_BLOB_SAS_TTL_HOURS", 168)

    if not connection_string:
        raise BlobStorageError("AZURE_BLOB_CONNECTION_STRING is required for Azure Blob uploads.")
    if not container_name:
        raise BlobStorageError("AZURE_BLOB_CONTAINER is required for Azure Blob uploads.")

    parsed = _parse_connection_string(connection_string)
    account_name = parsed.get("AccountName", "").strip()
    account_key = parsed.get("AccountKey", "").strip()
    blob_endpoint = parsed.get("BlobEndpoint", "").strip()
    protocol = parsed.get("DefaultEndpointsProtocol", "https").strip() or "https"
    endpoint_suffix = parsed.get("EndpointSuffix", "core.windows.net").strip() or "core.windows.net"

    if not account_name or not account_key:
        raise BlobStorageError(
            "AZURE_BLOB_CONNECTION_STRING must include both AccountName and AccountKey to generate SAS URLs."
        )

    account_url = blob_endpoint or f"{protocol}://{account_name}.blob.{endpoint_suffix}"
    return AzureBlobConfig(
        connection_string=connection_string,
        container_name=container_name,
        account_name=account_name,
        account_key=account_key,
        account_url=account_url.rstrip("/"),
        sas_ttl_hours=sas_ttl_hours,
        session_prefix=session_prefix or "sessions",
    )


def init_blob_container(config: AzureBlobConfig) -> None:
    try:
        container_client = BlobServiceClient.from_connection_string(config.connection_string).get_container_client(
            config.container_name
        )
        container_client.create_container()
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        if "ContainerAlreadyExists" in message:
            return
        raise BlobStorageError(f"Failed to initialize Azure Blob container '{config.container_name}': {exc}") from exc


def upload_uploaded_files(
    *,
    config: AzureBlobConfig,
    session_id: str,
    uploaded_files: Iterable[BinaryIO],
) -> UploadBatch:
    blob_service = BlobServiceClient.from_connection_string(config.connection_string)
    container_client = blob_service.get_container_client(config.container_name)
    batch_id = build_batch_id()
    blob_prefix = f"{config.session_prefix}/{session_id}"
    used_names: set[str] = set()
    files: list[SavedUploadFile] = []

    for uploaded_file in uploaded_files:
        original_name = getattr(uploaded_file, "name", "") or "uploaded-file"
        blob_name = build_blob_name(
            blob_prefix=blob_prefix,
            batch_id=batch_id,
            original_name=original_name,
            used_names=used_names,
        )
        if hasattr(uploaded_file, "seek"):
            uploaded_file.seek(0)
        file_bytes = uploaded_file.read()
        mime_type, _ = mimetypes.guess_type(original_name)
        content_type = mime_type or "application/octet-stream"

        try:
            blob_client = container_client.get_blob_client(blob_name)
            blob_client.upload_blob(
                file_bytes,
                overwrite=True,
                content_settings=ContentSettings(content_type=content_type),
            )
        except Exception as exc:  # noqa: BLE001
            raise BlobStorageError(f"Failed to upload '{original_name}' to Azure Blob Storage: {exc}") from exc

        sas_url, sas_expires_at = build_blob_sas_url(config=config, blob_name=blob_name)
        files.append(
            SavedUploadFile(
                id=None,
                batch_id=batch_id,
                original_name=original_name,
                blob_name=blob_name,
                blob_url=f"{config.account_url}/{config.container_name}/{blob_name}",
                sas_url=sas_url,
                sas_expires_at=sas_expires_at,
                size_bytes=len(file_bytes),
                mime_type=content_type,
            )
        )

    return UploadBatch(
        session_id=session_id,
        batch_id=batch_id,
        blob_prefix=blob_prefix,
        files=files,
    )


def refresh_sas_urls(config: AzureBlobConfig, saved_files: list[SavedUploadFile]) -> list[SavedUploadFile]:
    refreshed: list[SavedUploadFile] = []
    for saved_file in saved_files:
        if _sas_is_valid(saved_file.sas_expires_at):
            refreshed.append(saved_file)
            continue

        sas_url, sas_expires_at = build_blob_sas_url(config=config, blob_name=saved_file.blob_name)
        refreshed.append(
            SavedUploadFile(
                id=saved_file.id,
                batch_id=saved_file.batch_id,
                original_name=saved_file.original_name,
                blob_name=saved_file.blob_name,
                blob_url=saved_file.blob_url,
                sas_url=sas_url,
                sas_expires_at=sas_expires_at,
                size_bytes=saved_file.size_bytes,
                mime_type=saved_file.mime_type,
            )
        )
    return refreshed


def build_blob_sas_url(*, config: AzureBlobConfig, blob_name: str) -> tuple[str, datetime]:
    expires_at = datetime.now(UTC) + timedelta(hours=config.sas_ttl_hours)
    sas_token = generate_blob_sas(
        account_name=config.account_name,
        container_name=config.container_name,
        blob_name=blob_name,
        account_key=config.account_key,
        permission=BlobSasPermissions(read=True),
        expiry=expires_at,
    )
    blob_url = f"{config.account_url}/{config.container_name}/{blob_name}"
    return f"{blob_url}?{sas_token}", expires_at


def _parse_connection_string(connection_string: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    for chunk in connection_string.split(";"):
        if "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        parts[key] = value
    return parts


def _get_positive_int_env(name: str, default: int) -> int:
    raw_value = os.environ.get(name, "").strip()
    if not raw_value:
        return default
    try:
        parsed = int(raw_value)
    except ValueError:
        return default
    if parsed <= 0:
        return default
    return parsed


def _sas_is_valid(expires_at: datetime | None) -> bool:
    if expires_at is None:
        return False
    return expires_at > datetime.now(UTC) + timedelta(minutes=5)

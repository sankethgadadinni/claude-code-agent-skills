from __future__ import annotations

import logging
import os
from pathlib import Path

import streamlit as st

from claude_streamlit_analyzer.agent_runner import AnalysisError, analyze_file
from claude_streamlit_analyzer.blob_storage import (
    BlobStorageError,
    AzureBlobConfig,
    get_blob_config,
    init_blob_container,
    refresh_sas_urls,
    upload_uploaded_files,
)
from claude_streamlit_analyzer.db import (
    AppSessionRecord,
    ConversationTurnRecord,
    DatabaseError,
    add_conversation_turn,
    add_uploaded_files,
    create_app_session,
    get_app_session,
    get_database_url,
    init_database,
    list_app_sessions,
    list_conversation_turns,
    list_uploaded_files,
    update_uploaded_file_access,
    update_claude_session_id,
)
from claude_streamlit_analyzer.file_utils import SavedUploadFile


PROJECT_ROOT = Path(__file__).resolve().parent
MANAGED_ENV_KEYS = [
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "CLAUDE_CODE_USE_BEDROCK",
    "AWS_DEFAULT_REGION",
    "AWS_REGION",
    "AWS_PROFILE",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
]
DEFAULT_MAX_TURNS = 10
LOGGER = logging.getLogger(__name__)


st.set_page_config(page_title="Claude File Analyzer", page_icon="🧠", layout="wide")


def main() -> None:
    _remember_original_env()

    try:
        database_url = get_database_url()
        init_database(database_url)
        blob_config = get_blob_config()
        init_blob_container(blob_config)
    except (DatabaseError, BlobStorageError) as exc:
        st.error(str(exc))
        return

    try:
        current_session = _ensure_current_session(database_url)
        session_summaries = list_app_sessions(database_url)
    except DatabaseError as exc:
        st.error(str(exc))
        return

    st.title("🧠 Claude Code File Analyzer")
    st.caption("Streamlit UI + Claude Agent SDK + Postgres-backed session history, configured for Claude on Amazon Bedrock.")

    with st.sidebar:
        session_summaries = _render_session_controls(database_url, session_summaries, current_session)

        st.header("Bedrock Configuration")
        aws_region = st.text_input(
            "AWS Region",
            value=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", ""),
            help="Example: us-east-1. Claude Code on Bedrock needs an AWS region.",
        )
        bedrock_model = st.text_input(
            "Bedrock model ID",
            value=os.environ.get("ANTHROPIC_MODEL", ""),
            placeholder="Example: us.anthropic.claude-sonnet-4-20250514-v1:0",
            help="Optional, but recommended when you want to pin a specific Claude model in Bedrock.",
        )
        credential_source = st.selectbox(
            "AWS credentials",
            options=["Use current environment", "AWS profile", "Access key + secret"],
            index=0,
            help="Use your shell/role/SSO config, a named AWS profile, or explicit temporary credentials.",
        )

        aws_profile = ""
        aws_access_key_id = ""
        aws_secret_access_key = ""
        aws_session_token = ""
        if credential_source == "AWS profile":
            aws_profile = st.text_input(
                "AWS profile",
                value=os.environ.get("AWS_PROFILE", ""),
                help="Named profile from your local AWS config.",
            )
        elif credential_source == "Access key + secret":
            aws_access_key_id = st.text_input("AWS access key ID", type="password")
            aws_secret_access_key = st.text_input("AWS secret access key", type="password")
            aws_session_token = st.text_input("AWS session token", type="password")

        permission_mode = st.selectbox(
            "Permission mode",
            options=["acceptEdits", "bypassPermissions", "default"],
            index=0,
            help="Use acceptEdits for safer local file analysis. bypassPermissions needs extra trust.",
        )
        max_turns = st.slider("Max agent turns", min_value=3, max_value=20, value=DEFAULT_MAX_TURNS)
        st.caption(f"Azure Blob container: `{blob_config.container_name}`")

    try:
        current_session = _reload_current_session(database_url)
        saved_files = list_uploaded_files(database_url, current_session.app_session_id)
        saved_files = _refresh_saved_file_access(database_url, blob_config, saved_files)
        conversation_turns = list_conversation_turns(database_url, current_session.app_session_id)
    except (DatabaseError, BlobStorageError) as exc:
        st.error(str(exc))
        return

    upload_notice = st.session_state.pop("upload_notice", None)
    if upload_notice:
        st.success(upload_notice)

    _show_session_metadata(current_session, saved_files)

    uploaded_files = st.file_uploader(
        "Upload files into this session",
        accept_multiple_files=True,
        key=f"uploader-{current_session.app_session_id}",
    )
    if uploaded_files:
        _persist_uploaded_files(
            database_url=database_url,
            blob_config=blob_config,
            app_session_id=current_session.app_session_id,
            uploaded_files=uploaded_files,
        )

    user_prompt = st.text_area(
        "Message for Claude",
        placeholder="Example: analyze the uploaded files, then summarize the key risks and open questions.",
        height=140,
    )

    if st.button("Send to Claude", type="primary", use_container_width=True):
        normalized_user_query = _normalize_user_query(user_prompt)

        if not aws_region.strip():
            st.error("Set an AWS Region first.")
            return

        if credential_source == "AWS profile" and not aws_profile.strip():
            st.error("Set an AWS profile or switch credential source.")
            return

        if credential_source == "Access key + secret" and (
            not aws_access_key_id.strip() or not aws_secret_access_key.strip()
        ):
            st.error("Provide both AWS access key ID and AWS secret access key.")
            return

        configure_bedrock_environment(
            region=aws_region,
            model_id=bedrock_model,
            credential_source=credential_source,
            aws_profile=aws_profile,
            aws_access_key_id=aws_access_key_id,
            aws_secret_access_key=aws_secret_access_key,
            aws_session_token=aws_session_token,
        )

        transcript_placeholder = st.empty()
        with st.spinner("Running Claude Code agent on Amazon Bedrock..."):
            transcript_lines: list[str] = []

            def on_progress(chunk: str) -> None:
                transcript_lines.append(chunk)
                transcript_placeholder.code("\n\n".join(transcript_lines)[-9000:], language="markdown")

            try:
                result = analyze_file(
                    project_root=PROJECT_ROOT,
                    app_session_id=current_session.app_session_id,
                    claude_session_id=current_session.claude_session_id,
                    session_blob_prefix=_session_blob_prefix(blob_config, current_session.app_session_id),
                    saved_files=saved_files,
                    user_prompt=normalized_user_query,
                    permission_mode=permission_mode,
                    max_turns=max_turns,
                    progress_callback=on_progress,
                )
            except AnalysisError as exc:
                LOGGER.exception("Claude analysis failed")
                st.error(str(exc))
                return
            except Exception:
                LOGGER.exception("Unexpected analysis failure")
                st.error("Analysis failed because of an unexpected server error. Check application logs.")
                return

        final_markdown = result["final_markdown"] or "No final response returned."
        resolved_claude_session_id = result.get("claude_session_id")

        try:
            if resolved_claude_session_id and resolved_claude_session_id != current_session.claude_session_id:
                update_claude_session_id(database_url, current_session.app_session_id, resolved_claude_session_id)

            add_conversation_turn(
                database_url,
                app_session_id=current_session.app_session_id,
                claude_session_id=resolved_claude_session_id,
                user_query=normalized_user_query,
                final_response=final_markdown,
                prompt=result["prompt"],
                transcript=result["transcript"],
            )
        except DatabaseError as exc:
            st.error(f"Claude returned a response, but saving conversation history failed: {exc}")
            return

        try:
            current_session = _reload_current_session(database_url)
            conversation_turns = list_conversation_turns(database_url, current_session.app_session_id)
        except DatabaseError as exc:
            st.error(f"Conversation was saved, but reloading the updated session failed: {exc}")
            return

        st.success("Analysis complete")
        st.subheader("Latest response")
        st.markdown(final_markdown)

        with st.expander("Prompt sent to Claude"):
            st.code(result["prompt"])

        with st.expander("Agent transcript"):
            st.code("\n\n".join(result["transcript"]), language="markdown")

    _show_history(conversation_turns)


def _render_session_controls(
    database_url: str,
    session_summaries: list[AppSessionRecord],
    current_session: AppSessionRecord,
) -> list[AppSessionRecord]:
    st.header("App Session")

    if st.button("New session", use_container_width=True):
        try:
            new_session = create_app_session(database_url)
        except DatabaseError as exc:
            st.error(str(exc))
            return session_summaries
        st.session_state["current_app_session_id"] = new_session.app_session_id
        st.session_state.pop("saved_upload_key", None)
        st.rerun()

    session_ids = [session.app_session_id for session in session_summaries]
    if current_session.app_session_id not in session_ids:
        session_summaries = [current_session, *session_summaries]
        session_ids = [session.app_session_id for session in session_summaries]

    selected_session_id = st.selectbox(
        "Select session",
        options=session_ids,
        index=session_ids.index(current_session.app_session_id),
        format_func=lambda value: _format_session_label(session_summaries, value),
    )
    if selected_session_id != current_session.app_session_id:
        st.session_state["current_app_session_id"] = selected_session_id
        st.session_state.pop("saved_upload_key", None)
        st.rerun()

    st.caption(f"App session ID: `{current_session.app_session_id}`")
    st.caption(f"Claude session ID: `{current_session.claude_session_id or 'Not started yet'}`")
    return session_summaries


def _persist_uploaded_files(
    *,
    database_url: str,
    blob_config: AzureBlobConfig,
    app_session_id: str,
    uploaded_files: list[object],
) -> None:
    upload_key = f"{app_session_id}|{_build_upload_key(uploaded_files)}"
    if st.session_state.get("saved_upload_key") == upload_key:
        return

    try:
        upload_batch = upload_uploaded_files(config=blob_config, session_id=app_session_id, uploaded_files=uploaded_files)
        add_uploaded_files(database_url, upload_batch)
    except (DatabaseError, BlobStorageError) as exc:
        st.error(str(exc))
        return

    st.session_state["saved_upload_key"] = upload_key
    st.session_state["upload_notice"] = f"Saved {len(upload_batch.files)} file(s) into session {app_session_id}."
    st.rerun()


def _ensure_current_session(database_url: str) -> AppSessionRecord:
    app_session_id = st.session_state.get("current_app_session_id")
    if isinstance(app_session_id, str) and app_session_id:
        session = get_app_session(database_url, app_session_id)
        if session is not None:
            return session

    session = create_app_session(database_url)
    st.session_state["current_app_session_id"] = session.app_session_id
    return session


def _reload_current_session(database_url: str) -> AppSessionRecord:
    app_session_id = st.session_state["current_app_session_id"]
    session = get_app_session(database_url, app_session_id)
    if session is None:
        raise DatabaseError(f"App session '{app_session_id}' no longer exists.")
    return session


def _remember_original_env() -> None:
    if "original_env" not in st.session_state:
        st.session_state["original_env"] = {key: os.environ.get(key) for key in MANAGED_ENV_KEYS}


def _set_managed_env(updates: dict[str, str | None]) -> None:
    original_env = st.session_state["original_env"]
    for key in MANAGED_ENV_KEYS:
        if key in updates:
            value = updates[key]
            if value is None or value == "":
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
            continue

        original_value = original_env.get(key)
        if original_value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = original_value


def configure_bedrock_environment(
    *,
    region: str,
    model_id: str,
    credential_source: str,
    aws_profile: str,
    aws_access_key_id: str,
    aws_secret_access_key: str,
    aws_session_token: str,
) -> None:
    updates: dict[str, str | None] = {
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_REGION": region.strip(),
        "AWS_DEFAULT_REGION": region.strip(),
        "ANTHROPIC_API_KEY": None,
        "ANTHROPIC_MODEL": model_id.strip() or None,
    }

    if credential_source == "AWS profile":
        updates["AWS_PROFILE"] = aws_profile.strip()
        updates["AWS_ACCESS_KEY_ID"] = None
        updates["AWS_SECRET_ACCESS_KEY"] = None
        updates["AWS_SESSION_TOKEN"] = None
    elif credential_source == "Access key + secret":
        updates["AWS_PROFILE"] = None
        updates["AWS_ACCESS_KEY_ID"] = aws_access_key_id.strip()
        updates["AWS_SECRET_ACCESS_KEY"] = aws_secret_access_key.strip()
        updates["AWS_SESSION_TOKEN"] = aws_session_token.strip() or None

    _set_managed_env(updates)


def _show_session_metadata(current_session: AppSessionRecord, saved_files: list[SavedUploadFile]) -> None:
    st.subheader("Current session")
    st.write(
        {
            "app_session_id": current_session.app_session_id,
            "claude_session_id": current_session.claude_session_id,
            "blob_prefix": _session_blob_prefix_from_session_id(current_session.app_session_id),
            "file_count": len(saved_files),
            "turn_count": current_session.turn_count,
        }
    )

    st.subheader("Uploaded files")
    if not saved_files:
        st.info("No files uploaded for this session yet.")
        return

    st.json(
        [
            {
                "batch_id": saved_file.batch_id,
                "name": saved_file.original_name,
                "blob_name": saved_file.blob_name,
                "blob_url": saved_file.blob_url,
                "sas_url": saved_file.sas_url,
                "sas_expires_at": saved_file.sas_expires_at.isoformat() if saved_file.sas_expires_at else None,
                "mime_type": saved_file.mime_type,
                "size_bytes": saved_file.size_bytes,
            }
            for saved_file in saved_files
        ]
    )


def _show_history(conversation_turns: list[ConversationTurnRecord]) -> None:
    st.subheader("Conversation history")
    if not conversation_turns:
        st.info("No messages stored for this session yet.")
        return

    for turn in conversation_turns:
        with st.expander(f"{turn.created_at.isoformat()} | {turn.user_query[:80]}", expanded=False):
            st.markdown("**User query**")
            st.write(turn.user_query)
            st.markdown("**Final response**")
            st.markdown(turn.final_response)
            st.markdown("**Claude session ID**")
            st.code(turn.claude_session_id or "Not captured")
            st.markdown("**Prompt**")
            st.code(turn.prompt)
            st.markdown("**Transcript**")
            st.code(turn.transcript, language="markdown")


def _build_upload_key(uploaded_files: list[object]) -> str:
    return "|".join(
        f"{getattr(uploaded_file, 'name', '')}:{getattr(uploaded_file, 'size', 0)}"
        for uploaded_file in uploaded_files
    )


def _format_session_label(session_summaries: list[AppSessionRecord], app_session_id: str) -> str:
    session = next(summary for summary in session_summaries if summary.app_session_id == app_session_id)
    title = session.title or "Untitled"
    return f"{title} | {app_session_id[:8]} | {session.turn_count} turns | {session.file_count} files"


def _refresh_saved_file_access(
    database_url: str,
    blob_config: AzureBlobConfig,
    saved_files: list[SavedUploadFile],
) -> list[SavedUploadFile]:
    refreshed_files = refresh_sas_urls(blob_config, saved_files)
    if any(
        refreshed.sas_url != original.sas_url or refreshed.sas_expires_at != original.sas_expires_at
        for refreshed, original in zip(refreshed_files, saved_files, strict=False)
    ):
        update_uploaded_file_access(database_url, refreshed_files)
    return refreshed_files


def _session_blob_prefix(blob_config: AzureBlobConfig, app_session_id: str) -> str:
    return f"{blob_config.session_prefix}/{app_session_id}"


def _session_blob_prefix_from_session_id(app_session_id: str) -> str:
    session_prefix = os.environ.get("AZURE_BLOB_SESSION_PREFIX", "sessions").strip().strip("/") or "sessions"
    return f"{session_prefix}/{app_session_id}"


def _normalize_user_query(user_prompt: str) -> str:
    cleaned = user_prompt.strip()
    if cleaned:
        return cleaned
    return "Analyze the current session files and summarize the most important findings."
if __name__ == "__main__":
    main()

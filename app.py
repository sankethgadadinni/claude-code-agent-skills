from __future__ import annotations

import logging
import os
from pathlib import Path

import streamlit as st

from claude_streamlit_analyzer.agent_runner import AnalysisError, analyze_file
from claude_streamlit_analyzer.file_utils import UploadSession, save_uploaded_files


PROJECT_ROOT = Path(__file__).resolve().parent
UPLOAD_ROOT = PROJECT_ROOT / "data" / "uploads"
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
DEFAULT_MAX_UPLOAD_SIZE_MB = 25
DEFAULT_MAX_TURNS = 10
LOGGER = logging.getLogger(__name__)


st.set_page_config(page_title="Claude File Analyzer", page_icon="🧠", layout="wide")


def main() -> None:
    _remember_original_env()
    max_upload_size_mb = _get_positive_int_env("MAX_UPLOAD_SIZE_MB", DEFAULT_MAX_UPLOAD_SIZE_MB)
    max_upload_size_bytes = max_upload_size_mb * 1024 * 1024

    st.title("🧠 Claude Code File Analyzer")
    st.caption("Streamlit UI + Claude Agent SDK + project skills, configured for Claude on Amazon Bedrock.")

    with st.sidebar:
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
        st.caption(f"Maximum upload size: {max_upload_size_mb} MB")

    uploaded_files = st.file_uploader("Upload files", accept_multiple_files=True)
    user_prompt = st.text_area(
        "What should Claude focus on?",
        placeholder="Example: find contract risks, summarize key metrics, review this code for bugs.",
        height=110,
    )

    if uploaded_files:
        upload_key = _build_upload_key(uploaded_files)
        if st.session_state.get("saved_upload_key") != upload_key:
            try:
                st.session_state["saved_upload_session"] = save_uploaded_files(
                    upload_root=UPLOAD_ROOT,
                    workspace_root=PROJECT_ROOT,
                    uploaded_files=uploaded_files,
                    max_size_bytes=max_upload_size_bytes,
                )
            except ValueError as exc:
                st.error(str(exc))
                return
            st.session_state["saved_upload_key"] = upload_key

        upload_session = st.session_state["saved_upload_session"]
        show_upload_details(upload_session)

        if st.button("Analyze files", type="primary", use_container_width=True):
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
                        upload_session=upload_session,
                        user_prompt=user_prompt,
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

            st.success("Analysis complete")
            st.subheader("Analysis")
            st.markdown(result["final_markdown"] or "No final response returned.")

            with st.expander("Prompt sent to Claude"):
                st.code(result["prompt"])

            with st.expander("Agent transcript"):
                st.code("\n\n".join(result["transcript"]), language="markdown")
    else:
        st.info("Upload one or more files to start an analysis session.")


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


def show_upload_details(upload_session: UploadSession) -> None:
    st.subheader("Upload session")
    st.write(
        {
            "session_id": upload_session.session_id,
            "stored_directory": upload_session.relative_session_path,
            "file_count": len(upload_session.files),
        }
    )
    st.subheader("Uploaded files")
    st.json(
        [
            {
                "name": saved_file.original_name,
                "stored_path": saved_file.relative_path,
                "mime_type": saved_file.mime_type,
                "size_bytes": saved_file.size_bytes,
            }
            for saved_file in upload_session.files
        ]
    )


def _build_upload_key(uploaded_files: list[object]) -> str:
    return "|".join(
        f"{getattr(uploaded_file, 'name', '')}:{getattr(uploaded_file, 'size', 0)}"
        for uploaded_file in uploaded_files
    )


def _get_positive_int_env(name: str, default: int) -> int:
    raw_value = os.environ.get(name, "").strip()
    if not raw_value:
        return default

    try:
        parsed = int(raw_value)
    except ValueError:
        LOGGER.warning("Invalid integer for %s: %s. Falling back to %s.", name, raw_value, default)
        return default

    if parsed <= 0:
        LOGGER.warning("Non-positive value for %s: %s. Falling back to %s.", name, raw_value, default)
        return default

    return parsed


if __name__ == "__main__":
    main()

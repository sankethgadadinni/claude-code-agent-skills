from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from threading import Thread
from typing import Any

from claude_streamlit_analyzer.file_utils import SavedUploadFile


ProgressCallback = Callable[[str], None]
ALLOWED_PERMISSION_MODES = {"acceptEdits", "bypassPermissions", "default"}
ALLOWED_TOOLS = ["Skill", "Read", "Glob", "Grep", "Bash"]


class AnalysisError(RuntimeError):
    """Raised when the Claude agent cannot complete the analysis request."""


def analyze_file(
    project_root: Path,
    app_session_id: str,
    claude_session_id: str | None,
    session_blob_prefix: str,
    saved_files: list[SavedUploadFile],
    user_prompt: str,
    permission_mode: str,
    max_turns: int = 10,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    if permission_mode not in ALLOWED_PERMISSION_MODES:
        raise AnalysisError(
            f"Unsupported permission mode: {permission_mode}. Expected one of: {', '.join(sorted(ALLOWED_PERMISSION_MODES))}."
        )
    if max_turns < 1:
        raise AnalysisError("max_turns must be at least 1.")

    try:
        return _run_async(
            _analyze_file_async(
                project_root=project_root,
                app_session_id=app_session_id,
                claude_session_id=claude_session_id,
                session_blob_prefix=session_blob_prefix,
                saved_files=saved_files,
                user_prompt=user_prompt,
                permission_mode=permission_mode,
                max_turns=max_turns,
                progress_callback=progress_callback,
            )
        )
    except AnalysisError:
        raise
    except Exception as exc:
        raise AnalysisError(f"Claude analysis could not be completed: {exc}") from exc


async def _analyze_file_async(
    project_root: Path,
    app_session_id: str,
    claude_session_id: str | None,
    session_blob_prefix: str,
    saved_files: list[SavedUploadFile],
    user_prompt: str,
    permission_mode: str,
    max_turns: int,
    progress_callback: ProgressCallback | None,
) -> dict[str, Any]:
    transcript: list[str] = []
    assistant_text_parts: list[str] = []
    final_result: str | None = None
    resolved_claude_session_id = claude_session_id

    ClaudeAgentOptions = _load_claude_agent_options()
    prompt = _build_prompt(
        app_session_id=app_session_id,
        session_blob_prefix=session_blob_prefix,
        saved_files=saved_files,
        user_prompt=user_prompt,
    )
    option_kwargs: dict[str, Any] = {
        "cwd": str(project_root),
        "permission_mode": permission_mode,
        "max_turns": max_turns,
        "allowed_tools": ALLOWED_TOOLS,
        "setting_sources": ["project"],
        "append_system_prompt": (
            "Use project skills when helpful. Prefer the uploaded file analysis skill before direct inspection."
        ),
    }
    if claude_session_id:
        option_kwargs["resume"] = claude_session_id

    options = ClaudeAgentOptions(**option_kwargs)

    async for message in _stream_query(prompt=prompt, options=options):
        rendered = _render_event(message)
        if rendered:
            transcript.append(rendered)
            if progress_callback:
                progress_callback(rendered)

        message_session_id = _extract_session_id(message)
        if message_session_id:
            resolved_claude_session_id = message_session_id

        assistant_text = _extract_assistant_text(message)
        if assistant_text:
            assistant_text_parts.append(assistant_text)

        result_text = _extract_result_text(message)
        if result_text:
            final_result = result_text

    return {
        "final_markdown": final_result or "\n\n".join(assistant_text_parts).strip(),
        "transcript": transcript,
        "prompt": prompt,
        "claude_session_id": resolved_claude_session_id,
    }


async def _stream_query(prompt: str, options: Any) -> AsyncIterator[Any]:
    query = _load_claude_query()
    async for message in query(prompt=prompt, options=options):
        yield message


def _build_prompt(
    *,
    app_session_id: str,
    session_blob_prefix: str,
    saved_files: list[SavedUploadFile],
    user_prompt: str,
) -> str:
    lines = [
        "Analyze the uploaded files for this session and answer for a non-technical end user unless the files are code.",
        f"Application session ID: {app_session_id}",
        f"Blob storage prefix for this session: {session_blob_prefix}",
        f"Number of uploaded files: {len(saved_files)}",
        "Read .claude/skills/uploaded-file-analysis/SKILL.md first, then follow it during analysis.",
        "Use the SAS URLs below to access uploaded files directly when needed.",
        "You may use Bash with curl or another CLI HTTP client to inspect SAS URLs if direct reading is needed.",
        "If there are no uploaded files, say that explicitly before answering the user query.",
        "Start by confirming which uploaded files are available for this session.",
        "Return these sections: TL;DR, Detailed Findings, Risks or Issues, Suggested Next Steps.",
    ]

    for saved_file in saved_files:
        lines.append(
            f"Uploaded file: blob_name={saved_file.blob_name} | original_name={saved_file.original_name} | "
            f"mime_type={saved_file.mime_type} | size_bytes={saved_file.size_bytes} | "
            f"blob_url={saved_file.blob_url} | sas_url={saved_file.sas_url}"
        )

    lines.append("If any file content is partial, inaccessible, expired, or unreadable, say exactly what is missing.")

    if user_prompt.strip():
        lines.append(f"Extra user focus: {user_prompt.strip()}")

    return "\n".join(lines)


def _load_claude_agent_options() -> Any:
    try:
        from claude_agent_sdk import ClaudeAgentOptions
    except ImportError as exc:
        raise AnalysisError(
            "claude-agent-sdk is not installed in this environment. Install the app dependencies before running analysis."
        ) from exc

    return ClaudeAgentOptions


def _load_claude_query() -> Any:
    try:
        from claude_agent_sdk import query
    except ImportError as exc:
        raise AnalysisError(
            "claude-agent-sdk is not installed in this environment. Install the app dependencies before running analysis."
        ) from exc

    return query


def _run_async(coroutine: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    result_holder: dict[str, Any] = {}
    error_holder: dict[str, BaseException] = {}

    def runner() -> None:
        try:
            result_holder["value"] = asyncio.run(coroutine)
        except BaseException as exc:  # noqa: BLE001
            error_holder["error"] = exc

    thread = Thread(target=runner, daemon=True)
    thread.start()
    thread.join()

    error = error_holder.get("error")
    if error is not None:
        raise error

    return result_holder["value"]


def _extract_assistant_text(message: Any) -> str | None:
    text = _extract_text_field(message)
    if not text:
        return None
    message_type = getattr(message, "type", "") or message.__class__.__name__.lower()
    if "assistant" in str(message_type).lower() or message.__class__.__name__ == "AssistantMessage":
        return text
    return None


def _extract_result_text(message: Any) -> str | None:
    result = getattr(message, "result", None)
    if isinstance(result, str) and result.strip():
        return result.strip()
    if isinstance(result, dict):
        text = result.get("text") or result.get("result")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return None


def _extract_session_id(message: Any) -> str | None:
    for attr in ("session_id", "sessionId"):
        value = getattr(message, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()

    if hasattr(message, "model_dump"):
        payload = message.model_dump(exclude_none=True)
    elif isinstance(message, dict):
        payload = message
    else:
        return None

    for key in ("session_id", "sessionId"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _render_event(message: Any) -> str | None:
    class_name = message.__class__.__name__
    text = _extract_text_field(message)
    if text:
        return f"[{class_name}]\n{text.strip()}"

    if hasattr(message, "model_dump"):
        payload = message.model_dump(exclude_none=True)
    elif isinstance(message, dict):
        payload = message
    else:
        return None

    compact = json.dumps(payload, indent=2, ensure_ascii=False)
    return f"[{class_name}]\n{compact}"


def _extract_text_field(message: Any) -> str | None:
    content = getattr(message, "content", None)
    if content:
        text_parts = deque()
        for block in content:
            block_text = getattr(block, "text", None)
            if isinstance(block_text, str) and block_text.strip():
                text_parts.append(block_text.strip())
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                text_parts.append(block["text"].strip())
        if text_parts:
            return "\n\n".join(text_parts)

    for attr in ("text", "message"):
        value = getattr(message, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()

    if hasattr(message, "model_dump"):
        payload = message.model_dump(exclude_none=True)
        for key in ("text", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = value.get("text") or value.get("message")
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
    return None

"""Safe, read-only Claude Code transcript classification for Agent Fabric.

This module DOES NOT watch files, send HTTP requests, or write OpenBot messages.
An external watcher must explicitly opt a Bot in, resolve its native session,
and acknowledge successfully imported events before advancing its cursor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re
from typing import Any, Iterable, Iterator


MAX_MESSAGE_BYTES = 4096

# Deliberately conservative: exclude obvious credential shapes even when they
# appear inside otherwise allowed human/assistant text. This is NOT a DLP system.
_SECRET_PATTERNS = (
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+={0,2}", re.IGNORECASE),
    re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9_]{10,}|"
        r"github_pat_[A-Za-z0-9_]{10,}|xox[baprs]-[A-Za-z0-9-]{8,}|"
        r"AKIA[0-9A-Z]{16})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:[A-Za-z0-9_-]{8,}\.){2}[A-Za-z0-9_-]{8,}\b"
    ),  # JWT-like
    re.compile(
        r"\b[A-Z][A-Z0-9_]*(?:TOKEN|PASSWORD|SECRET|API_KEY|PRIVATE_KEY)"
        r"\s*=\s*(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\r\n]+)",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:[a-f0-9]{40,}|[A-Za-z0-9+/]{48,}={0,2})\b"),
)

_OPENBOT_MARKER = re.compile(r"OPENBOT_BEGIN_[A-Z0-9]{8,40}", re.IGNORECASE)
_SAFE_TOOL_LABELS = {
    "Bash": "Ran shell command",
    "Read": "Read file",
    "Write": "Wrote file",
    "Edit": "Edited file",
    "Grep": "Searched files",
    "Glob": "Listed files",
    "Task": "Started delegated task",
    "Agent": "Started delegated task",
    "WebFetch": "Retrieved web page",
    "WebSearch": "Searched web",
}


@dataclass(frozen=True)
class ImportEvent:
    id: str
    source_uuid: str
    session_id: str
    kind: str
    sender: str
    timestamp: str
    content: str


@dataclass
class TranscriptState:
    """State must be persisted along with the watcher cursor after an ACK.

    True means the current Claude turn was not started by a person typing in the
    terminal: it originated in OpenBot (its response is already visible there and
    must not be imported a second time), or it was started by another session, a
    background event or anything else that cannot be shown to be a person.
    """

    suppress_openbot_turn: bool = False
    parent_guard: dict[str, bool] = field(default_factory=dict)


def redact_content(text: str, *, max_bytes: int = MAX_MESSAGE_BYTES) -> str:
    """Remove common credentials and bound the content sent to hosted storage."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    sanitized = text.replace("\x00", "")
    for pattern in _SECRET_PATTERNS:
        sanitized = pattern.sub("[redacted]", sanitized)
    encoded = sanitized.encode("utf-8")
    if len(encoded) <= max_bytes:
        return sanitized
    suffix = "\n(truncated)"
    remaining = max_bytes - len(suffix.encode("utf-8"))
    if remaining <= 0:
        return ""
    return encoded[:remaining].decode("utf-8", errors="ignore") + suffix


def _message_id(session_id: str, source_uuid: str, part: str) -> str:
    key = f"claude|{session_id}|{source_uuid}|{part}".encode("utf-8")
    return "afx-" + hashlib.sha256(key).hexdigest()[:32]


def _user_text(record: dict[str, Any]) -> str | None:
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    return content if isinstance(content, str) else None


# What another session, a background task or the harness puts into an agent's prompt. A turn that opens
# with one of these was not started by a person, so neither it nor the agent's reply is mirrored.
_NOT_A_PERSON_PREFIXES = (
    "another claude session sent a message",
    "<cross-session-message",
    "<task-notification>",
    "[system notification",
    "this session is being continued from a previous conversation",
)
_NOT_A_PERSON_ORIGINS = ("peer", "task-notification")
_SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL | re.IGNORECASE)


# Claude Code wraps a multi-line paste as <pasted_content id="..."> ... </pasted_content> in the transcript.
# The tags are the terminal's bookkeeping, not what was said, so a mirrored turn shows only the text inside.
_PASTED = re.compile(r"<pasted_content(?:\s[^<>]{0,200})?>[ \t]*\n?(.*?)\n?[ \t]*</pasted_content\s*>",
                     re.IGNORECASE | re.DOTALL)


def unwrap_pasted(text: str) -> str:
    """The text of a terminal turn without Claude Code's paste wrapper (only a matched open/close pair is
    removed; the pasted text itself is kept, and a lone tag in prose is left alone)."""
    return _PASTED.sub(lambda match: match.group(1), text)


def _person_text(record: dict[str, Any], content: str) -> str | None:
    """The prompt as a person typed it, or None when the record cannot be shown to be one.

    Fails closed: only a record the CLI marks as typed (or queued) by a human, that is not
    harness metadata or a compaction summary, and whose text is not a peer message, background
    event or system reminder, counts as a person."""
    origin = record.get("origin")
    if not isinstance(origin, dict) or origin.get("kind") != "human":
        return None
    if record.get("isMeta") or record.get("isCompactSummary") or record.get("isVisibleInTranscriptOnly"):
        return None
    if record.get("promptSource") not in ("typed", "queued"):
        return None
    body = _SYSTEM_REMINDER.sub("", content).strip()
    if not body:
        return None
    head = body[:400].lower()
    if head.startswith(_NOT_A_PERSON_PREFIXES) or "<cross-session-message" in head:
        return None
    return content


def classify_claude_records(
    records: Iterable[dict[str, Any]],
    *,
    session_id: str,
    state: TranscriptState,
    include_tool_summaries: bool = True,
) -> Iterator[ImportEvent]:
    """Classify a consecutive JSONL slice without touching agent sessions.

    No backfill, file access, HTTP transmission or cursor advancement occurs
    here. The caller is responsible for the per-Bot opt-in and robust source
    session mapping. Records lacking stable IDs or timestamps fail closed.
    """
    if not session_id:
        raise ValueError("session_id is required")

    # Parent links identify interleaved replies within a read. The cursor also
    # carries the sequential guard for Claude records with no local parent.
    openbot_ancestors = state.parent_guard
    for record in records:
        if not isinstance(record, dict) or record.get("isSidechain"):
            continue
        kind = record.get("type")
        uuid = record.get("uuid")
        timestamp = record.get("timestamp")
        if not isinstance(uuid, str) or not uuid or not isinstance(timestamp, str) or not timestamp:
            continue
        native_id = record.get("sessionId")
        if native_id is not None and native_id != session_id:
            continue

        parent = record.get("parentUuid")
        suppressed = state.suppress_openbot_turn
        if isinstance(parent, str):
            suppressed = openbot_ancestors.get(parent, suppressed)
        openbot_ancestors[uuid] = suppressed
        if len(openbot_ancestors) > 512:
            del openbot_ancestors[next(iter(openbot_ancestors))]

        if kind == "user":
            content = _user_text(record)
            if content is None:
                continue  # tool_result and attachments are never mirrored

            if _person_text(record, content) is None:
                # Another session's message, a background event, a reminder, a compaction summary or
                # anything whose origin cannot be told: never mirrored, and neither is the agent's
                # reply to it, up to the next person's prompt.
                state.suppress_openbot_turn = True
                openbot_ancestors[uuid] = True
                continue

            if _OPENBOT_MARKER.search(content) or "[OpenBot pilot request " in content:
                state.suppress_openbot_turn = True
                openbot_ancestors[uuid] = True
                continue

            state.suppress_openbot_turn = False
            openbot_ancestors[uuid] = False
            cleaned = redact_content(unwrap_pasted(content)).strip()
            if cleaned:
                yield ImportEvent(
                    id=_message_id(session_id, uuid, "human"),
                    source_uuid=uuid,
                    session_id=session_id,
                    kind="human",
                    sender="Derek (terminal)",
                    timestamp=timestamp,
                    content=cleaned,
                )

        elif kind == "assistant" and not suppressed:
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            blocks = message.get("content")
            if not isinstance(blocks, list):
                continue
            for index, block in enumerate(blocks):
                if not isinstance(block, dict):
                    continue
                block_kind = block.get("type")
                if block_kind == "text" and isinstance(block.get("text"), str):
                    content = redact_content(block["text"]).strip()
                    event_kind = "assistant"
                elif block_kind == "tool_use" and include_tool_summaries:
                    tool_name = block.get("name")
                    content = _SAFE_TOOL_LABELS.get(tool_name, "Used tool")
                    if tool_name == "SendMessage":
                        content = "Sent a message to another agent"
                        event_kind = "peer"
                    else:
                        event_kind = "tool_summary"
                else:
                    continue  # thinking, raw tool input, other sensitive blocks
                if content:
                    yield ImportEvent(
                        id=_message_id(session_id, uuid, str(index)),
                        source_uuid=uuid,
                        session_id=session_id,
                        kind=event_kind,
                        sender="Agent",
                        timestamp=timestamp,
                        content=content,
                    )

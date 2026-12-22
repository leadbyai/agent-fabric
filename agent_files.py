"""Files a Herdr agent hands back to the person (audio first), through OpenBot's file route.

Images in the per-request outbox keep their existing path (`persist_reply_images`). Every other
regular file there is sent to OpenBot's `/api/agent-fabric/attachments`, with the signed run OpenBot
put on this request (`forwardedProps.openbotRun`) and the credential OpenBot presented to this
gateway — the same proof the OpenBot browser uses. OpenBot stores the file in the conversation and
checks access on every fetch; the reply carries only a short link line per file:

    [narration.mp3](/api/attachments/<uuid> "audio/mpeg")

Refused before anything is sent: links (O_NOFOLLOW), hard links (st_nlink > 1), anything that is not
a regular file, names that look like credentials, and files holding a private-key PEM header. One
journal line and one ledger row per file: name, size, type and sha256 — never the contents.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence
from urllib.parse import urlsplit, urlunsplit

MAX_FILES = 4
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
# Gateway-owned files that live in the outbox and are never deliverables.
RESERVED = {"browser.json"}
UUID = re.compile(r"[0-9a-fA-F-]{36}\Z")
TYPE = re.compile(r"[a-z0-9.+-]{1,60}/[a-z0-9.+-]{1,80}\Z")
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----|PuTTY-User-Key-File-")
CLAIMS = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/mp4", ".wav": "audio/wav",
    ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".weba": "audio/webm",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
    ".pdf": "application/pdf", ".zip": "application/zip", ".csv": "text/csv", ".md": "text/markdown",
    ".txt": "text/plain", ".json": "application/json",
}


@dataclass
class Delivered:
    name: str
    size: int
    mime_type: str
    sha256: str
    attachment_id: str


def files_url(browser_url: str | None) -> str | None:
    """OpenBot's file route, next to its browser route (`…/agent-fabric/browser` → `…/attachments`)."""
    if not browser_url:
        return None
    parts = urlsplit(browser_url)
    if not parts.path.endswith("/browser"):
        return None
    return urlunsplit(parts._replace(path=parts.path[: -len("/browser")] + "/attachments"))


def looks_like_credential(name: str) -> bool:
    base = name.lower().replace("\\", "/").rsplit("/", 1)[-1]
    return (
        base.startswith(".env") or base in ("auth.json", "credentials.json", ".netrc", ".pgpass")
        or base.endswith((".pem", ".key", ".p12", ".pfx"))
        or re.fullmatch(r"id_(rsa|dsa|ecdsa|ed25519)(\.pub)?", base) is not None
        or "keybox" in base or "bridge.token" in base
        # Cloud and service credentials by their usual names: AWS `credentials`, kube `config`, token
        # files, OAuth client secrets, PuTTY keys.
        or base in ("credentials", "config", "token.json", "kubeconfig")
        or base.endswith((".token", ".ppk"))
        or re.fullmatch(r"client_secret.*\.json", base) is not None
    )


def deliverable_names(outbox_fd: int, *, images: bool = False) -> list[str]:
    """Outbox entries this module handles: not gateway files, not hidden, and not images unless asked
    (the file route leaves images to `persist_reply_images`; `send_file` takes them too)."""
    with os.scandir(outbox_fd) as entries:
        names = sorted(entry.name for entry in entries)
    return [name for name in names
            if (images or Path(name).suffix.lower() not in IMAGE_EXTENSIONS)
            and name not in RESERVED and not name.startswith(".") and not name.endswith(".tmp")]


def read_safely(outbox_fd: int, name: str) -> bytes:
    if name in (".", "..") or "/" in name or "\n" in name or "\r" in name or len(name) > 255:
        raise ValueError("unsafe file name")
    if looks_like_credential(name):
        raise ValueError("looks like a credential")
    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=outbox_fd)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if info.st_nlink > 1:
            raise ValueError("hard links are not sent")
        if not 0 < info.st_size <= MAX_FILE_BYTES:
            raise ValueError("empty or larger than 25 MB")
        data = handle.read(MAX_FILE_BYTES + 1)
    if not 0 < len(data) <= MAX_FILE_BYTES:
        raise ValueError("empty or larger than 25 MB")
    if PRIVATE_KEY.search(data):
        raise ValueError("contains a private key")
    return data


def upload(url: str, credential: str, assertion: str, name: str, data: bytes,
           timeout: float = 120) -> dict:
    body = json.dumps({
        "run": assertion,
        "name": name,
        "mimeType": CLAIMS.get(Path(name).suffix.lower(), "application/octet-stream"),
        "data": base64.b64encode(data).decode("ascii"),
    }).encode("ascii")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"content-type": "application/json", "x-agent-fabric-credential": credential,
                 "user-agent": "agent-fabric-herdr-gateway"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            answer = json.loads(response.read(65536) or b"{}")
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read(65536) or b"{}").get("error")
        except ValueError:
            message = None
        raise ValueError(message if isinstance(message, str) else f"OpenBot refused it ({error.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ValueError("could not reach OpenBot") from error
    if not (isinstance(answer, dict) and isinstance(answer.get("id"), str) and UUID.match(answer["id"])
            and isinstance(answer.get("mimeType"), str) and TYPE.match(answer["mimeType"])):
        raise ValueError("OpenBot gave an unexpected answer")
    return answer


def link_name(name: str) -> str:
    cleaned = re.sub(r"[\[\]\r\n\"]", "_", name).strip() or "file"
    return cleaned[:160]


def deliver_files(reply: str, outbox: Path, *, url: str | None, credential: str | None,
                  assertion: str | None, log: Callable[[str], None],
                  record: Callable[[Delivered], None] | None = None,
                  send: Callable[..., dict] | None = None, extra: Sequence[str] = ()) -> str:
    """The reply with one link line per delivered file, and a plain note for any that was not.
    `extra` names outbox pictures too big to show inline; they are sent as files too."""
    send = send or upload
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    outbox_fd = os.open(outbox, flags)
    try:
        if outbox.is_symlink() or outbox.parent.is_symlink():
            raise RuntimeError("Reply file directory is unsafe")
        names = deliverable_names(outbox_fd)
        names += [name for name in extra if name not in names]
        if not names:
            return reply
        links: list[str] = []
        notes: list[str] = []
        total = 0
        for name in names:
            if len(links) >= MAX_FILES:
                notes.append(f"{name}: a reply can carry at most {MAX_FILES} files")
                continue
            try:
                data = read_safely(outbox_fd, name)
                if total + len(data) > MAX_TOTAL_BYTES:
                    raise ValueError("the reply's files would pass 50 MB")
                if not (url and credential and assertion):
                    raise ValueError("this conversation cannot receive files")
                answer = send(url, credential, assertion, name, data)
            except (OSError, ValueError) as error:
                notes.append(f"{name}: {error}")
                log(f"agent file refused name={json.dumps(name)} reason={error}")
                continue
            total += len(data)
            delivered = Delivered(name, len(data), answer["mimeType"], hashlib.sha256(data).hexdigest(),
                                  answer["id"])
            log(f"agent file sent name={json.dumps(name)} bytes={delivered.size} "
                f"type={delivered.mime_type} sha256={delivered.sha256} id={delivered.attachment_id}")
            if record:
                record(delivered)
            links.append(f'[{link_name(name)}](/api/attachments/{delivered.attachment_id} "{delivered.mime_type}")')
    finally:
        os.close(outbox_fd)
    parts = [reply.rstrip()] if reply.strip() else []
    if notes:
        parts.append("Not attached:\n" + "\n".join(f"- {note}" for note in notes))
    if links:
        parts.append("\n".join(links))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------------------------------
# OpenBot 1.2+: files go back through OpenBot's own `send_file` tool, not the file route above.
#
# A server that offers `send_file` lists it in the run's `tools`. The gateway then hands each file in
# the reply folder back as an AG-UI tool call (TOOL_CALL_START/ARGS/END, `{name, content, encoding}`)
# before RUN_FINISHED. OpenBot runs the tool itself (it checks the bytes as it checks an upload and
# stores the file in the conversation, groups included) and then starts a CONTINUATION RUN, under the
# same runId, whose messages end with the tool's results. That run is OpenBot's bookkeeping, not
# something the person said: the gateway answers it itself and never passes it to the agent or a
# terminal pane (`send_file_continuation`). A server that does not offer `send_file` (1.0.x) keeps the
# file route. Only `send_file` ever goes out as a real tool call; the agent's own steps stay CUSTOM.
#
# Observed on OpenBot 1.2.14 (fixtures in tests): the continuation's messages are the run's history plus
# one assistant message whose toolCalls are the send_file calls (their arguments still hold each file's
# base64) and one `tool` message per call. Every later turn carries those arguments too, so bodies grow
# with every file sent (see MAX_BODY).
# ---------------------------------------------------------------------------------------------------

SEND_FILE = "send_file"
# What one reply hands back with send_file: up to 4 pictures and 4 other files, 25 MB each, 32 MB in all
# (as before 1.2). OpenBot 1.3.x itself keeps only 8 MB (pictures, PDF, Office) and refuses zip, audio and
# video: in front of it, the LeadByAI companion keeps any such file and the reply carries a link instead
# (openbot-custom docs/BIG_FILES_1_3.md), so OpenBot never sees that call or replays its arguments.
SEND_FILE_MAX_IMAGES = 4
SEND_FILE_MAX_OTHER = 4
SEND_FILE_MAX_BYTES = 25 * 1024 * 1024
SEND_FILE_MAX_TOTAL = 32 * 1024 * 1024


def offers_send_file(body: dict) -> bool:
    """True when this run's server offers its `send_file` tool (OpenBot 1.2+)."""
    tools = body.get("tools") if isinstance(body, dict) else None
    return isinstance(tools, list) and any(
        isinstance(tool, dict) and tool.get("name") == SEND_FILE for tool in tools)


def _tool_calls(message: dict) -> list:
    calls = message.get("toolCalls")
    if calls is None:
        calls = message.get("tool_calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def _call_name(call: dict) -> str | None:
    function = call.get("function")
    if isinstance(function, dict) and isinstance(function.get("name"), str):
        return function["name"]
    name = call.get("name")
    return name if isinstance(name, str) else None


def _call_file_name(call: dict) -> str | None:
    """The file name a send_file call carried (its arguments hold the whole file; read only the name)."""
    function = call.get("function") if isinstance(call.get("function"), dict) else call
    arguments = function.get("arguments")
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
    except ValueError:
        return None
    name = parsed.get("name") if isinstance(parsed, dict) else None
    return name if isinstance(name, str) else None


def send_file_continuation(body: dict) -> list[dict] | None:
    """The send_file results when this run is OpenBot's continuation after our calls, else None.

    FAIL CLOSED: any `tool` result for a send_file call that comes after the latest person's message
    makes the run a continuation, wherever it sits and whatever else is around it (a system note,
    another tool, `tool_calls` spelled the snake_case way). Sending a continuation to the agent would
    repeat the person's old request; answering a real turn here is impossible, because a real turn
    always ends with the person's new message, after any result."""
    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list) or not messages:
        return None
    latest_user = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"),
                      default=-1)
    tail = [m for m in messages[latest_user + 1:] if isinstance(m, dict)]
    calls = {}
    for message in tail:
        if message.get("role") == "assistant":
            for call in _tool_calls(message):
                if _call_name(call) == SEND_FILE and isinstance(call.get("id"), str):
                    calls[call["id"]] = call
    results = []
    for message in tail:
        if message.get("role") != "tool" or message.get("toolCallId", message.get("tool_call_id")) not in calls:
            continue
        call = calls[message.get("toolCallId", message.get("tool_call_id"))]
        content = message.get("content")
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
        except ValueError:
            parsed = None
        result = dict(parsed) if isinstance(parsed, dict) else {"ok": False, "error": "unreadable result"}
        result.setdefault("name", _call_file_name(call))
        results.append(result)
    return results or None


def continuation_text(results: list[dict]) -> str:
    """What the gateway says in the continuation: nothing when every file arrived (OpenBot already
    draws each file's card), otherwise which files didn't and why."""
    notes = []
    for result in results:
        if result.get("ok") is True:
            continue
        file = result.get("file") if isinstance(result.get("file"), dict) else {}
        name = file.get("name") or result.get("name") or "a file"
        reason = result.get("error") or result.get("message") or "OpenBot refused it"
        notes.append(f"- {name}: {str(reason)[:200]}")
    return "Not attached:\n" + "\n".join(notes) if notes else ""


def replay_note(names: list[str]) -> str:
    """Stored with a send_file reply. A run replayed from the ledger (a dropped connection, a retry)
    carries the text only, so it says which files went with it."""
    if not names:
        return ""
    return ("\n\n(Files sent with this reply: " + ", ".join(names)
            + ". If they aren't shown above, ask for them again.)")


@dataclass
class Outgoing:
    name: str
    data: bytes


def collect_for_send_file(reply: str, outbox: Path, *, log: Callable[[str], None]) -> tuple[str, list[Outgoing]]:
    """The files to hand back with `send_file`, read with the file route's rules, and the reply with a
    note for any file refused here. Pictures and other files have their own limits, so screenshots never
    crowd out a document; other files go first. A folder that is missing or not readable is said in the
    reply ("Not attached: …"), never raised."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    files: list[Outgoing] = []
    notes: list[str] = []
    try:
        outbox_fd = os.open(outbox, flags)
    except OSError as error:
        log(f"agent files refused: reply folder unreadable ({type(error).__name__})")
        return (reply.rstrip() + "\n\n" if reply.strip() else "") + "Not attached: the files could not be read.", []
    try:
        if outbox.is_symlink() or outbox.parent.is_symlink():
            return (reply.rstrip() + "\n\n" if reply.strip() else "") + "Not attached: the reply folder is not safe.", []
        names = deliverable_names(outbox_fd, images=True)
        names.sort(key=lambda n: Path(n).suffix.lower() in IMAGE_EXTENSIONS)
        total, images, other = 0, 0, 0
        for name in names:
            is_image = Path(name).suffix.lower() in IMAGE_EXTENSIONS
            if is_image and images >= SEND_FILE_MAX_IMAGES:
                notes.append(f"{name}: a reply can carry at most {SEND_FILE_MAX_IMAGES} pictures")
                continue
            if not is_image and other >= SEND_FILE_MAX_OTHER:
                notes.append(f"{name}: a reply can carry at most {SEND_FILE_MAX_OTHER} files besides pictures")
                continue
            try:
                data = read_safely(outbox_fd, name)
                if len(data) > SEND_FILE_MAX_BYTES:
                    raise ValueError("larger than 25 MB")
                if total + len(data) > SEND_FILE_MAX_TOTAL:
                    raise ValueError("the reply's files would pass 32 MB")
            except (OSError, ValueError) as error:
                notes.append(f"{name}: {error}")
                log(f"agent file refused name={json.dumps(name)} reason={error}")
                continue
            total += len(data)
            images += is_image
            other += not is_image
            files.append(Outgoing(name, data))
            log(f"agent file to send_file name={json.dumps(name)} bytes={len(data)} "
                f"sha256={hashlib.sha256(data).hexdigest()}")
    except OSError as error:
        log(f"agent files refused: reply folder unreadable ({type(error).__name__})")
        return (reply.rstrip() + "\n\n" if reply.strip() else "") + "Not attached: the files could not be read.", []
    finally:
        os.close(outbox_fd)
    if notes:
        reply = (reply.rstrip() + "\n\n" if reply.strip() else "") + "Not attached:\n" + "\n".join(
            f"- {note}" for note in notes)
    return reply, files


def send_file_events(files: list[Outgoing], new_id: Callable[[], str]) -> list[dict]:
    """One AG-UI tool call per file, for OpenBot's `send_file` (contents base64, any type)."""
    events: list[dict] = []
    parent = new_id()
    for item in files:
        call = "call_" + new_id().replace("-", "")[:24]
        events.append({"type": "TOOL_CALL_START", "toolCallId": call, "toolCallName": SEND_FILE,
                       "parentMessageId": parent})
        events.append({"type": "TOOL_CALL_ARGS", "toolCallId": call, "delta": json.dumps({
            "name": item.name, "content": base64.b64encode(item.data).decode("ascii"), "encoding": "base64"})})
        events.append({"type": "TOOL_CALL_END", "toolCallId": call})
    return events


def blank_tool_call_arguments(body: dict) -> int:
    """Free the send_file arguments (each file's base64) a body carries in its history, once detection
    has read what it needs. A gateway never forwards them: only the person's text reaches the agent.
    Returns how many characters were let go, for the log."""
    freed = 0
    for message in body.get("messages") or [] if isinstance(body, dict) else []:
        if not isinstance(message, dict):
            continue
        for call in _tool_calls(message):
            function = call.get("function") if isinstance(call.get("function"), dict) else call
            arguments = function.get("arguments")
            if isinstance(arguments, str) and len(arguments) > 1024:
                freed += len(arguments)
                function["arguments"] = ""
    return freed

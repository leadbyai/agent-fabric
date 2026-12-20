#!/usr/bin/env python3
"""Authenticated AG-UI gateway to existing Herdr-managed coding agents.

Version 0.7.0 supports long instructions and bidirectional image handoff,
preserving FIFO queueing, correlation, recovery, and idempotency.
Python standard library only. It does not launch, stop, or resume Herdr agents.
"""

from __future__ import annotations

import base64
import binascii
from collections import deque
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import activity_line
import herdr_browser
import model_control
from request_ledger import RequestLedger
try:
    import client_keys  # named keys for apps other than OpenBot (docs/client-keys.md)
except ImportError:  # an install without it: the feature stays off
    client_keys = None


TARGET = os.environ.get("HERDR_AGENT_TARGET", "").strip()
MACHINE = os.environ.get("HERDR_MACHINE", "").strip()
SESSION = os.environ.get("HERDR_SESSION", "").strip()
SESSIONS = tuple(dict.fromkeys(s.strip() for s in
    os.environ.get("HERDR_SESSIONS", SESSION).split(",") if s.strip()))
SOCKET_PATH = os.environ.get("HERDR_SOCKET_PATH", "").strip()
HERDR_BIN = os.environ.get("HERDR_BIN", "herdr")
TOKEN_FILE = os.environ.get("OPENBOT_BRIDGE_TOKEN_FILE", "").strip()
TOKEN = os.environ.get("OPENBOT_BRIDGE_TOKEN", "")
if TOKEN_FILE and not TOKEN:
    # systemd LoadCredential provides this path without leaking the bearer
    # token into process arguments or unit files.
    TOKEN = Path(TOKEN_FILE).read_text(encoding="utf-8").strip()
TOKEN_SHA256 = os.environ.get("OPENBOT_BRIDGE_TOKEN_SHA256", "").strip().lower()
_TOKEN_SHA256_FILE = os.environ.get("OPENBOT_BRIDGE_TOKEN_SHA256_FILE", "").strip()
if _TOKEN_SHA256_FILE and not TOKEN_SHA256:
    TOKEN_SHA256 = Path(_TOKEN_SHA256_FILE).read_text(encoding="utf-8").strip().lower()
# Per-agent tokens: "<session>/<pane> <sha256>" per line. Only hashes are stored.
ROUTE_TOKENS_FILE = os.environ.get("OPENBOT_BRIDGE_ROUTE_TOKENS_FILE", "").strip()
HOST = os.environ.get("OPENBOT_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("OPENBOT_BRIDGE_PORT", "8765"))
TIMEOUT_MS = int(os.environ.get("OPENBOT_BRIDGE_TIMEOUT_MS", "120000"))
BUSY_WAIT_SECONDS = int(os.environ.get("OPENBOT_BRIDGE_BUSY_WAIT_SECONDS", "0"))
RECOVERY_SECONDS = int(os.environ.get("OPENBOT_BRIDGE_RECOVERY_SECONDS", "0"))
ACTIVE_WAIT_SECONDS = int(os.environ.get("OPENBOT_BRIDGE_ACTIVE_WAIT_SECONDS", "7200"))
LEDGER_PATH = os.environ.get("OPENBOT_BRIDGE_LEDGER_PATH", "").strip()
LEDGER: RequestLedger | None = None
HEARTBEAT_SECONDS = 15.0
STATE_POLL_SECONDS = 2.0
# OpenBot's Bot activity line (activity_line.py): read the pane every ACTIVITY_SECONDS while a request
# runs and send what it is doing when that changes. OPENBOT_ACTIVITY_LINE=0 keeps the bare heartbeat.
ACTIVITY_LINE = os.environ.get("OPENBOT_ACTIVITY_LINE", "1").strip() != "0"
ACTIVITY_SECONDS = 2.0
BROWSER_ROUTE = re.compile(r"/openbot-browser/([A-Za-z0-9_-]{40,64})")
BROWSER_CLI = Path(__file__).resolve().parent / "openbot_browser_cli.py"
WORKDIR = os.environ.get("OPENBOT_BRIDGE_WORKDIR", "").strip()
ALLOWED_ROOTS = tuple(s.strip() for s in
    os.environ.get("OPENBOT_BRIDGE_ALLOWED_ROOTS", "").split(":") if s.strip())
AGENT_LOCKS: dict[tuple[str, str], threading.Lock] = {}
LOCKS_GUARD = threading.Lock()
WAIT_QUEUES: dict[tuple[str, str], deque[object]] = {}
WAIT_QUEUES_GUARD = threading.Lock()
GLOBAL_SLOTS = threading.BoundedSemaphore(8)
WAITING_SLOTS = threading.BoundedSemaphore(64)
# OpenBot may inline up to 32 MiB of recent attachments; base64 plus history
# makes a full AG-UI request larger than those original bytes.
# OpenBot 1.2+ replays each send_file call's arguments (the picture's base64) in every later turn of a
# conversation, so a turn's body grows with the pictures sent before it.
MAX_BODY = 192 * 1024 * 1024
# The Herdr CLI prompt is an OS argument. Longer text is saved as a private
# file for the agent to read, rather than being rejected or truncated.
MAX_PROMPT_BYTES = 64 * 1024
MAX_FILE_SIZE = 8 * 1024 * 1024
MAX_TOTAL_FILES = 24 * 1024 * 1024
MAX_FILES = 4
ARTIFACT_DIR = os.environ.get("OPENBOT_BRIDGE_ARTIFACT_DIR", "").strip()
PUBLIC_ORIGIN = os.environ.get("OPENBOT_BRIDGE_PUBLIC_ORIGIN", "").strip().rstrip("/")
ARTIFACT_MODE = os.environ.get("OPENBOT_BRIDGE_ARTIFACT_MODE", "inline").strip()
ARTIFACT_TTL_SECONDS = int(os.environ.get("OPENBOT_BRIDGE_ARTIFACT_TTL_SECONDS", "2592000"))
ARTIFACT_STORAGE_BYTES = int(os.environ.get("OPENBOT_BRIDGE_ARTIFACT_STORAGE_BYTES", str(2 * 1024 ** 3)))
MAX_OUTBOUND_IMAGES = 4
MAX_INLINE_IMAGE_BYTES = 2 * 1024 * 1024
MAX_INLINE_IMAGES_TOTAL = 4 * 1024 * 1024
# Image delivery is determined by validated files in the private per-request
# outbox, never by the model's whitespace or Markdown formatting. Strip any
# legacy declaration after finding actual images in the outbox.
OUTBOUND_IMAGE_RE = re.compile(r"(?m)^[ \t]*OPENBOT_IMAGE:[^\r\n]*$")
OUTBOUND_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
ARTIFACT_RE = re.compile(r"/artifacts/([A-Za-z0-9_-]{32,64})\.(png|jpg|webp)\Z")


# An under-limit body must arrive within BODY_READ_SECONDS, or within its size at BODY_MIN_RATE bytes a second when
# that is longer: a body near the limit on a slow relay still arrives (body_read_seconds).
BODY_READ_SECONDS = 300.0
BODY_MIN_RATE = 256 * 1024
# The over-limit drain stops when nothing arrives for this long (a stalled sender), well before DRAIN_SECONDS.
STALL_SECONDS = 5.0
# The drain after an over-limit body: at most this long, and at most this many bytes, then the connection closes.
DRAIN_SECONDS = 30.0
DRAIN_MAX_BYTES = 1024 * 1024 * 1024

def body_read_seconds(size: int) -> float:
    """How long a body of `size` bytes may take to arrive: BODY_READ_SECONDS, or its size at the minimum rate if longer."""
    return max(BODY_READ_SECONDS, max(0, size) / BODY_MIN_RATE)


def top_level_id(head: bytes, tail: bytes, key: str) -> str | None:
    """`"key": "value"` at the top level of a JSON body seen only in part: the first one in the head before
    the messages array starts, or else the last one in the tail after it ends. Never a nested copy."""
    pattern = re.compile(rb'"' + key.encode() + rb'"\s*:\s*"([^"\\]{1,200})"')
    messages_at = head.find(b'"messages"')
    for match in pattern.finditer(head):
        if messages_at < 0 or match.start() < messages_at:
            return match.group(1).decode("utf-8", "replace")
    last_bracket = tail.rfind(b"]")
    found = None
    for match in pattern.finditer(tail):
        if match.start() > last_bracket:
            found = match.group(1).decode("utf-8", "replace")
    return found


class PayloadTooLarge(ValueError):
    """A safely bounded but too-large request, reported as HTTP 413."""
OPENBOT_TEXT_FILE = re.compile(r'\AAttached file "([^"\r\n]{1,160})":\r?\n\r?\n([\s\S]*)\Z')
TEXT_MIMES = {
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".log": "text/plain",
}
PANE_RE = re.compile(r"w[0-9A-Za-z]+:p[0-9A-Za-z]+\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
AGENT_ROUTE = re.compile(r"/sessions/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/agents/(w[0-9A-Za-z]+:p[0-9A-Za-z]+)/ag-ui\Z")
MODEL_ROUTE = re.compile(r"/sessions/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/agents/(w[0-9A-Za-z]+:p[0-9A-Za-z]+)/model\Z")
# Session-only model/effort switching (model_control.py). "off" keeps reading but refuses switches.
MODEL_SWITCH = os.environ.get("OPENBOT_BRIDGE_MODEL_SWITCH", "on").strip().lower() != "off"
MODEL_CACHE_SECONDS = 600.0
MAX_MODEL_BODY = 4096
PROC_ROOT = Path("/proc")  # where each agent's own CLI profile is read from (model_control.agent_profile)
ALL_ROUTES = "*"  # scope of a bridge-wide credential


def parse_route_hashes(text: str) -> dict[tuple[str, str], str]:
    """Per-agent token hashes, one "<session>/<pane> <sha256-hex>" per line (# comments).
    A hash may scope exactly one agent route."""
    hashes: dict[tuple[str, str], str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        route = parts[0].split("/") if len(parts) == 2 else []
        if (len(route) != 2 or not SESSION_RE.fullmatch(route[0]) or not PANE_RE.fullmatch(route[1])
                or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[1])):
            raise ValueError(f"route token file line {number}: expected '<session>/<pane> <64-hex sha256>'")
        key, digest = (route[0], route[1]), parts[1].lower()
        if key in hashes:
            raise ValueError(f"route token file line {number}: route listed twice")
        if digest in hashes.values():
            raise ValueError(f"route token file line {number}: the same token hash is used for two routes")
        hashes[key] = digest
    return hashes


ROUTE_HASHES: dict[tuple[str, str], str] = (
    parse_route_hashes(Path(ROUTE_TOKENS_FILE).read_text(encoding="utf-8")) if ROUTE_TOKENS_FILE else {})
# Named keys for other apps, loaded by main(); None = the feature is off.
CLIENT_KEYS = None
# A client key's run ends after this long (client_keys.run_seconds(), set by main()); OpenBot's don't.
CLIENT_RUN_SECONDS = 1800
# Which client started which request, and the client-key slot caps (client_keys.ClientRequests).
CLIENT_REQUESTS = client_keys.ClientRequests() if client_keys is not None else None


def credential_scope(header: str, token: str = "", token_sha256: str = "",
                     route_hashes: dict | None = None):
    """ALL_ROUTES for a bridge-wide credential, a frozenset of (session, pane) for a per-agent
    token, or None when unauthorized. Constant-time comparisons; no early exit across entries."""
    if not header.startswith("Bearer ") or len(header) > 4096:
        return None
    presented = header[len("Bearer "):]
    if route_hashes:
        digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
        matched = None
        for route, expected in route_hashes.items():
            if hmac.compare_digest(digest, expected):
                matched = frozenset({route})
        return matched
    if token_sha256:
        digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
        return ALL_ROUTES if hmac.compare_digest(digest, token_sha256) else None
    return ALL_ROUTES if token and hmac.compare_digest(header, "Bearer " + token) else None


REQUEST_ROUTE = re.compile(r"/requests/[a-f0-9]{64}\Z")


def client_route_allowed(method: str, path: str) -> bool:
    """The allowlist for client keys (docs/client-keys.md); every other route answers 401 to them.
    Within these, the usual scope checks apply, /requests and /attention show only the client's own
    requests, and PUT .../model needs the key's model-switch flag."""
    path = path.rstrip("/") or "/"
    if method == "GET":
        return (path in ("/agents", "/attention") or bool(REQUEST_ROUTE.fullmatch(path))
                or bool(MODEL_ROUTE.fullmatch(path)))
    if method == "POST":
        return bool(AGENT_ROUTE.fullmatch(path))
    if method == "PUT":
        return bool(MODEL_ROUTE.fullmatch(path))
    return False


def in_scope(scope, session: str, pane: str) -> bool:
    # A per-agent scope may also hold (session, "*"): a client key for a whole session.
    return scope == ALL_ROUTES or (isinstance(scope, frozenset) and
                                   ((session, pane) in scope or (session, "*") in scope))


def check_bind_host(host: str) -> None:
    """Loopback, or a Tailscale (CGNAT 100.64.0.0/10) address. Never a wildcard or public address."""
    address = ipaddress.ip_address(host)
    if not (address.is_loopback or address in ipaddress.ip_network("100.64.0.0/10")):
        raise ValueError("Bridge must bind to 127.0.0.1 or this host's Tailscale 100.64.0.0/10 address")


def command(*args: str, session: str | None = None, wait_seconds: float = 15) -> str:
    cmd = [HERDR_BIN]
    if MACHINE:
        cmd += ["--machine", MACHINE]
    elif session and not SOCKET_PATH:
        cmd += ["--session", session]
    cmd += list(args)
    env = os.environ.copy()
    if session and not MACHINE:
        env["HERDR_SESSION"] = session
    result = subprocess.run(
        cmd, capture_output=True, text=True, check=False, timeout=wait_seconds,
        env=env
    )
    if result.returncode != 0:
        # CLI stderr may contain user data; do not put it in HTTP responses.
        reason = (result.stderr or "").strip().splitlines()
        brief = reason[0][:160] if reason else "no details"
        raise RuntimeError(f"Herdr command failed (exit={result.returncode}): {brief}")
    return result.stdout


def agent_record(session: str, target: str) -> dict:
    output = command("agent", "get", target, session=session)
    data = json.loads(output)
    agent = data.get("result", {}).get("agent", {})
    if not isinstance(agent, dict) or not agent:
        raise RuntimeError("Herdr did not return an agent record")
    return agent


# Claude Code lines that mean the pane's CLI is signed out; a prompt then ends at once without a reply.
SIGNED_OUT = re.compile(
    r"Please run /login|Login reached its time limit|OAuth token (?:has )?expired|"
    r"OAuth token unavailable|Invalid API key|Not logged in", re.IGNORECASE)
SIGNED_OUT_MESSAGE = ("This agent is signed out of Claude, so it could not answer. Someone with the "
                      "agent's Claude login must sign it in again (/login) on its host; then resend.")


def signed_out_screen(screen: str, lines: int = 12) -> bool:
    """True when the last lines of the pane show Claude asking for /login (Remote Control-only notes excluded)."""
    tail = [line.strip() for line in screen.splitlines() if line.strip()][-lines:]
    # Only Claude's own status lines (● or ⎿), so text the person or the agent typed cannot match.
    return any(line[:1] in ("●", "⎿") and SIGNED_OUT.search(line) and "Remote Control" not in line
               for line in tail)


def normalized_state(agent: dict) -> str:
    status = agent.get("agent_status") or agent.get("status")
    if isinstance(status, dict):
        status = status.get("state") or status.get("status")
    if not isinstance(status, str):
        raise RuntimeError("Herdr returned no recognizable agent status; inspect agent get")
    return status.lower()


def target_state() -> str:
    """Backward-compatible single-target status used by /agent."""
    return normalized_state(agent_record(SESSION, TARGET))


def list_agents(session: str) -> list[dict]:
    payload = json.loads(command("agent", "list", session=session))
    agents = payload.get("result", {}).get("agents", [])
    if not isinstance(agents, list):
        raise RuntimeError("Invalid Herdr agent list")
    return [a for a in agents if isinstance(a, dict) and
            PANE_RE.fullmatch(str(a.get("pane_id", "")))]


def public_agent_info(session: str, agent: dict) -> dict:
    pane = agent["pane_id"]
    return {"session": session, "pane_id": pane,
            "name": agent.get("name") or "",
            "title": agent.get("terminal_title_stripped") or agent.get("name") or pane,
            "status": normalized_state(agent),
            "cwd": agent.get("foreground_cwd") or agent.get("cwd") or "",
            "ag_ui_path": f"/sessions/{session}/agents/{pane}/ag-ui"}


def live_target(session: str, pane_id: str) -> dict:
    """Allow only currently recognized agents in an explicitly allowed session."""
    if session not in SESSIONS or not PANE_RE.fullmatch(pane_id):
        raise LookupError("Unknown agent route")
    for agent in list_agents(session):
        if agent["pane_id"] == pane_id:
            return agent
    raise LookupError("No live Herdr agent in this pane")


def target_lock(session: str, pane_id: str) -> threading.Lock:
    key = (session, pane_id)
    with LOCKS_GUARD:
        if key not in AGENT_LOCKS:
            AGENT_LOCKS[key] = threading.Lock()
        return AGENT_LOCKS[key]


def waiting_queue(session: str, pane_id: str) -> deque[object]:
    key = (session, pane_id)
    with WAIT_QUEUES_GUARD:
        if key not in WAIT_QUEUES:
            WAIT_QUEUES[key] = deque()
        return WAIT_QUEUES[key]


class HerdrPane:
    """model_control.Pane over Herdr's agent commands for one live agent pane."""

    def __init__(self, session: str, pane_id: str):
        self.session, self.pane_id = session, pane_id

    def screen(self) -> str:
        # The visible screen, read at once ("recent" waits ~0.4 s to settle; the drivers poll anyway).
        return command("agent", "read", self.pane_id, "--source", "visible", session=self.session)

    def styled(self) -> str:
        # The same screen with ANSI styling, so a dim placeholder hint is not mistaken for a typed draft.
        return command("agent", "read", self.pane_id, "--source", "visible", "--format", "ansi", session=self.session)

    def keys(self, *names: str) -> None:
        command("agent", "send-keys", self.pane_id, *names, session=self.session)

    def submit(self, text: str) -> None:
        command("agent", "prompt", self.pane_id, text, session=self.session)


def agent_catalogue(session: str, pane_id: str, kind: str) -> list:
    """The models THIS agent's CLI offers, from its own profile: agents on one host may run under
    different CLAUDE_CONFIG_DIR/CODEX_HOME. The gateway's own environment is never used for this."""
    if kind not in model_control.PROFILE_KEYS:
        raise model_control.Unsupported(f"Model switching is not available for {kind or 'this'} agent")
    try:
        info = json.loads(command("pane", "process-info", "--pane", pane_id, session=session))
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise model_control.ProfileUnknown("Couldn't read this agent's process; nothing was changed") from exc
    profile = model_control.agent_profile(kind, info, pane_id=pane_id, uid=os.getuid(), proc=PROC_ROOT)
    return model_control.catalogue_for(kind, profile)


MODEL_STATE_GUARD = threading.Lock()
MODEL_STATES: dict[tuple[str, str], tuple[float, str, object]] = {}  # route -> (at, agent session id, state)


def agent_identity(agent: dict) -> str:
    """The CLI session in the pane, so a cached model never outlives the agent it was read from."""
    identity = agent.get("agent_session")
    if isinstance(identity, dict):
        return str(identity.get("value") or "")
    return str(agent.get("terminal_id") or "")


def cached_model_state(session: str, pane_id: str, agent: dict):
    with MODEL_STATE_GUARD:
        entry = MODEL_STATES.get((session, pane_id))
    if entry and entry[1] == agent_identity(agent) and time.monotonic() - entry[0] < MODEL_CACHE_SECONDS:
        return entry[2], entry[0]
    return None, None


def remember_model_state(session: str, pane_id: str, agent: dict, state) -> None:
    with MODEL_STATE_GUARD:
        MODEL_STATES[(session, pane_id)] = (time.monotonic(), agent_identity(agent), state)


def observed_iso(at: float | None) -> str | None:
    if at is None:
        return None
    wall = time.time() - (time.monotonic() - at)
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(wall))


def model_view(session: str, pane_id: str, agent: dict, *, refresh: bool) -> dict:
    """What the agent offers and runs on. Reading Claude Code's model means opening and closing its
    menu, which holds the pane for a second or two, so it happens only on `?refresh=1` (OpenBot asks
    when someone opens the picker), and only while the agent is idle and no request holds its pane.
    Otherwise the model is the last one read or set here, with the effort shown beside the prompt."""
    kind = str(agent.get("agent") or "")
    try:
        models = agent_catalogue(session, pane_id, kind)
    except model_control.Unsupported as exc:
        return model_control.describe(kind, None, None, switchable=False, reason=str(exc), observed_at=None)
    except (OSError, ValueError) as exc:
        return model_control.describe(kind, None, None, switchable=False,
                                      reason=f"Model list unreadable ({type(exc).__name__})", observed_at=None)
    state, at = cached_model_state(session, pane_id, agent)
    reason = None if MODEL_SWITCH else "Model switching is turned off on this gateway"
    idle = normalized_state(agent) in ("idle", "done")
    if kind == "codex":
        try:
            state, at = model_control.CodexDriver().read(HerdrPane(session, pane_id), models), time.monotonic()
            remember_model_state(session, pane_id, agent, state)
        except (model_control.Unverified, RuntimeError, subprocess.TimeoutExpired):
            pass
    elif not refresh:
        # Passive: the effort beside the prompt; the model as last read or set here.
        try:
            effort = model_control.claude_footer_effort(HerdrPane(session, pane_id).screen())
        except (RuntimeError, subprocess.TimeoutExpired):
            effort = None
        if state is not None and effort and effort != state.effort:
            state = model_control.ModelState(state.model, state.label, effort)
    elif idle:
        lock = target_lock(session, pane_id)
        if lock.acquire(blocking=False):
            try:
                state, at = model_control.ClaudeDriver().read(HerdrPane(session, pane_id), models), time.monotonic()
                remember_model_state(session, pane_id, agent, state)
            except (model_control.NotIdle, model_control.Unverified, RuntimeError, subprocess.TimeoutExpired):
                pass
            finally:
                lock.release()
    return model_control.describe(kind, models, state, switchable=MODEL_SWITCH, reason=reason,
                                  observed_at=observed_iso(at))


# OpenBot 1.3.x wraps a conversation's FIRST message in its own instructions: <system-reminder> blocks
# before the person's text (its working rules, conversation instructions and tool list, written for its
# built-in Bots) and a <date_and_time> note after it. Our agents get only the person's words, plus the
# date as a short hint. Only whole blocks at the very start or end whose first tag is on this list are
# removed; anything else (a block in the middle, an unknown tag, an unclosed block) is left as sent.
OPENBOT_INJECTED_TAGS = frozenset({"openbot_working_rules", "conversation_instructions", "your_tools"})
_REMINDER_OPEN = "<system-reminder>"
_REMINDER_CLOSE = "</system-reminder>"
_FIRST_TAG = re.compile(r"\s*<([A-Za-z_][\w-]*)[\s/>]")
_DATE_NOTE = re.compile(r"\s*<date_and_time>([^<>\n]{1,200})</date_and_time>\s*\Z")


def _openbot_block(inner: str) -> bool:
    match = _FIRST_TAG.match(inner)
    return bool(match) and match.group(1) in OPENBOT_INJECTED_TAGS and _REMINDER_OPEN not in inner


def strip_openbot_injections(text: str) -> tuple[str, str | None]:
    """Remove OpenBot's own first-turn blocks; return (the person's text, the date hint or None)."""
    if not isinstance(text, str) or ("<system-reminder>" not in text and "<date_and_time>" not in text):
        return text, None
    rest, date_hint, blocks = text, None, 0
    note = _DATE_NOTE.search(rest)
    if note:
        date_hint, rest, blocks = note.group(1).strip(), rest[:note.start()], blocks + 1
    while True:  # trailing blocks
        tail = rest.rstrip()
        start = tail.rfind(_REMINDER_OPEN)
        if not tail.endswith(_REMINDER_CLOSE) or start < 0 or \
                not _openbot_block(tail[start + len(_REMINDER_OPEN):-len(_REMINDER_CLOSE)]):
            break
        rest, blocks = tail[:start], blocks + 1
    while True:  # leading blocks
        head = rest.lstrip()
        end = head.find(_REMINDER_CLOSE)
        if not head.startswith(_REMINDER_OPEN) or end < 0 or \
                not _openbot_block(head[len(_REMINDER_OPEN):end]):
            break
        rest, blocks = head[end + len(_REMINDER_CLOSE):], blocks + 1
    if not blocks:
        return text, None
    print(f"OpenBot injections stripped={blocks} bytes={len(text) - len(rest)}", file=sys.stderr, flush=True)
    return rest.strip(), date_hint


def with_date_hint(text: str, date_hint: str | None) -> str:
    return f"{text}\n(Sent {date_hint})" if text and date_hint else text


def last_user_text(body: dict) -> str:
    for msg in reversed(body.get("messages", [])):
        if msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            )
        else:
            text = ""
        text, date_hint = strip_openbot_injections(text)
        if text.strip():
            return with_date_hint(text.strip(), date_hint)
    raise ValueError("No text user message was provided")


def safe_filename(name: str) -> str:
    name = Path(name.replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:96].strip(".")
    return name or "attachment.bin"


def openbot_text_attachment(text: str) -> tuple[str, str, bytes] | None:
    """Rebuild a *derived UTF-8 copy* of OpenBot's textual file rendering.

    OpenBot 1.0.2 was observed to send a second text part of exactly this form:
    `Attached file "test.csv":\n\nname,amount\nSample,42f\n` (50 chars).
    This is NOT an original binary upload or a byte-for-byte representation.
    """
    if not text.startswith('Attached file "'):
        return None
    match = OPENBOT_TEXT_FILE.fullmatch(text)
    if match is None:
        raise ValueError("Unsupported OpenBot text attachment wrapper")
    name = safe_filename(match.group(1))
    mime = TEXT_MIMES.get(Path(name).suffix.lower())
    if mime is None:
        raise ValueError("OpenBot rendered an unsupported file type as text; use a binary attachment handoff")
    content = match.group(2)
    if "\x00" in content:
        raise ValueError("OpenBot text attachment contains a null character")
    data = content.encode("utf-8")
    if not data or len(data) > MAX_FILE_SIZE:
        raise ValueError("OpenBot text attachment is empty or exceeds the 8 MiB pilot limit")
    return name, mime + "; source=openbot-derived-text", data


def parse_user_message(body: dict) -> tuple[str, list[tuple[str, str, bytes]]]:
    """Parse only the latest user turn, preserving media and rejecting unknown sources.

    Inline AG-UI 1.0 DataSource media is the only supported attachment transport.
    Never silently omit a file or request the bridge to fetch arbitrary URLs.
    """
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise ValueError("AG-UI messages must be an array")
    user = next((msg for msg in reversed(body["messages"])
                 if isinstance(msg, dict) and msg.get("role") == "user"), None)
    if user is None:
        raise ValueError("No user message was provided")
    content = user.get("content", "")
    if isinstance(content, str):
        text, date_hint = strip_openbot_injections(content)
        text = with_date_hint(text.strip(), date_hint)
        if not text:
            raise ValueError("No text user message was provided")
        return text, []
    if not isinstance(content, list):
        raise ValueError("Unsupported AG-UI message content")

    texts: list[str] = []
    attachments: list[tuple[str, str, bytes]] = []
    size_total = 0
    for part_index, part in enumerate(content):
        if not isinstance(part, dict):
            raise ValueError("Malformed AG-UI content part")
        kind = part.get("type")
        if kind == "text":
            if not isinstance(part.get("text"), str):
                raise ValueError("Malformed text content part")
            derived = openbot_text_attachment(part["text"]) if part_index > 0 else None
            if derived is not None:
                if len(attachments) >= MAX_FILES:
                    raise ValueError(f"At most {MAX_FILES} files per message are supported")
                size_total += len(derived[2])
                if size_total > MAX_TOTAL_FILES:
                    raise ValueError("Total attachment bytes exceed the 24 MiB limit")
                attachments.append(derived)
            else:
                texts.append(part["text"])
            continue
        if kind not in ("image", "audio", "video", "document"):
            raise ValueError(f"Unsupported AG-UI content part: {str(kind)[:40]}")
        if len(attachments) >= MAX_FILES:
            raise ValueError(f"At most {MAX_FILES} files per message are supported")
        source = part.get("source")
        if not isinstance(source, dict) or source.get("type") != "data":
            raise ValueError("File references/URLs are not supported yet; send inline AG-UI data")
        encoded = source.get("value")
        if not isinstance(encoded, str) or len(encoded) > 4 * MAX_FILE_SIZE // 3 + 8:
            raise ValueError("Attachment exceeds the 8 MiB pilot limit")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Invalid attachment base64") from exc
        if not data or len(data) > MAX_FILE_SIZE:
            raise ValueError("Attachment exceeds the 8 MiB pilot limit or is empty")
        size_total += len(data)
        if size_total > MAX_TOTAL_FILES:
            raise ValueError("Total attachment bytes exceed the 24 MiB limit")
        mime = source.get("mimeType", "application/octet-stream")
        if not isinstance(mime, str) or len(mime) > 120 or "\n" in mime:
            raise ValueError("Invalid attachment MIME type")
        metadata = part.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        name = metadata.get("filename") or metadata.get("fileName") or "attachment.bin"
        if not isinstance(name, str):
            name = "attachment.bin"
        name = safe_filename(name)
        attachments.append((name, mime, data))
    text, date_hint = strip_openbot_injections("\n".join(texts))
    text = with_date_hint(text.strip(), date_hint)
    if not text and not attachments:
        raise ValueError("No text or attachment was provided")
    return text or "Please examine the attached files.", attachments


def redacted_request_shape(body: object) -> dict:
    """Report field *structure* for troubleshooting, never content or secrets.

    OpenBot may store composer files in its own backend rather than placing
    inline AG-UI parts in the request. This lets us identify the handoff path
    without writing raw messages, data URLs, bearer tokens, or filenames to logs.
    """
    if not isinstance(body, dict):
        return {"body": "non-object"}

    def keys(obj: object) -> list[str]:
        if not isinstance(obj, dict):
            return []
        return sorted(str(key)[:40] for key in obj)[:24]

    def field_kind(obj: object) -> dict:
        if isinstance(obj, dict):
            return {"kind": "object", "keys": keys(obj)}
        if isinstance(obj, list):
            return {"kind": "array", "items": len(obj)}
        if isinstance(obj, str):
            return {"kind": "string", "characters": len(obj)}
        return {"kind": type(obj).__name__}

    messages = body.get("messages")
    user = next((msg for msg in reversed(messages)
                 if isinstance(msg, dict) and msg.get("role") == "user"), None) \
        if isinstance(messages, list) else None
    result = {"body_keys": keys(body),
              "message_count": len(messages) if isinstance(messages, list) else 0,
              "latest_user_keys": keys(user)}
    if not isinstance(user, dict):
        return result

    content = user.get("content")
    result["content"] = field_kind(content)
    if isinstance(content, list):
        parts = []
        for part in content[:12]:
            if not isinstance(part, dict):
                parts.append({"kind": "non-object"})
                continue
            kind = part.get("type")
            source = part.get("source")
            info = {"part_keys": keys(part),
                    "part_type": kind if kind in ("text", "image", "audio", "video", "document") else "other",
                    "source": field_kind(source),
                    "metadata": field_kind(part.get("metadata"))}
            if isinstance(source, dict):
                source_kind = source.get("type")
                info["source_type"] = source_kind if source_kind in ("data", "url", "file") else "other"
                info["source_value"] = field_kind(source.get("value"))
            if isinstance(part.get("text"), str):
                info["text_characters"] = len(part["text"])
            parts.append(info)
        result["parts"] = parts
    for key in ("attachments", "files", "forwardedProps", "metadata", "context", "state"):
        if key in body:
            result["body_" + key] = field_kind(body[key])
        if key in user:
            result["user_" + key] = field_kind(user[key])
    return result


def agent_workdir(workdir: str, *, dynamic: bool = False) -> Path:
    """Resolve the agent's trusted root, never a path from a model or HTTP body."""
    if not workdir:
        raise ValueError("Agent has no known working directory for attachments")
    root = Path(workdir).expanduser()
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise ValueError("The configured agent working directory is unavailable")
    if dynamic:
        if not ALLOWED_ROOTS:
            raise ValueError("Set OPENBOT_BRIDGE_ALLOWED_ROOTS to enable per-agent uploads")
        canonical = root.resolve(strict=True)
        if not any(canonical.is_relative_to(Path(path).resolve(strict=True))
                   for path in ALLOWED_ROOTS):
            raise ValueError("Agent working directory is outside allowed upload roots")
    return root


def private_marker_directory(root: Path, name: str, marker_id: str) -> Path:
    parent = root / name
    if parent.is_symlink():
        raise ValueError(f"{name} cannot be a symlink")
    parent.mkdir(mode=0o700, exist_ok=True)
    os.chmod(parent, 0o700)
    marker_dir = parent / marker_id
    marker_dir.mkdir(mode=0o700)
    return marker_dir


def stage_attachments(attachments: list[tuple[str, str, bytes]],
                      marker_id: str, workdir: str, *, dynamic: bool = False) -> list[str]:
    """Write into the selected agent's workdir, never a supplied HTTP path."""
    if not attachments:
        return []
    root = agent_workdir(workdir, dynamic=dynamic)
    target = private_marker_directory(root, ".openbot-inbox", marker_id)
    written: list[Path] = []
    try:
        for i, (name, mime, data) in enumerate(attachments, 1):
            filename = f"{i}-{safe_filename(name)}"
            path = target / filename
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(path, flags, 0o600)
            written.append(path)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            # Only paths and metadata go to the agent prompt, never file contents.
        return [f".openbot-inbox/{marker_id}/{i}-{safe_filename(name)} ({mime}; {len(data)} bytes)"
                for i, (name, mime, data) in enumerate(attachments, 1)]
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        target.rmdir()
        raise


def prepare_outbox(marker_id: str, workdir: str, *, dynamic: bool = False) -> Path:
    root = agent_workdir(workdir, dynamic=dynamic)
    return private_marker_directory(root, ".openbot-outbox", marker_id)


def image_file_type(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        return "jpg", "image/jpeg"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


# ---------------------------------------------------------------------------------------------------
# OpenBot 1.2+: pictures go back through OpenBot's own `send_file` tool (this line has no file route).
# A server that offers it lists `send_file` in the run's `tools`. The pictures in the turn's outbox (the
# only files this line's prompt asks the agent for) then go back as AG-UI tool calls before
# RUN_FINISHED, instead of inline data-URI screenshots. OpenBot runs the tool and starts a CONTINUATION
# RUN (same runId) carrying the results; the gateway answers it right after the auth and scope checks,
# before the pane is looked up, and never types it into the pane. Without `send_file` in the tools
# (OpenBot 1.0.x) the inline screenshot path is unchanged.
# ---------------------------------------------------------------------------------------------------
SEND_FILE_MAX_FILES = 4
SEND_FILE_MAX_BYTES = 8 * 1024 * 1024
_SEND_FILE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_PRIVATE_KEY_RE = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----|PuTTY-User-Key-File-")

SEND_FILE = "send_file"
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


def send_file_continuation_text(results: list[dict]) -> str:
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


def _looks_like_credential(name: str) -> bool:
    base = name.lower().rsplit("/", 1)[-1]
    return (base.startswith(".env") or base in ("auth.json", "credentials.json", ".netrc", ".pgpass",
                                                "credentials", "config", "token.json", "kubeconfig")
            or base.endswith((".pem", ".key", ".p12", ".pfx", ".token", ".ppk"))
            or re.fullmatch(r"id_(rsa|dsa|ecdsa|ed25519)(\.pub)?", base) is not None
            or re.fullmatch(r"client_secret.*\.json", base) is not None
            or "keybox" in base or "bridge.token" in base)


def collect_for_send_file(reply: str, outbox: Path) -> tuple[str, list[tuple[str, bytes]]]:
    """The pictures to hand back with `send_file`: regular PNG, JPEG or WebP files only (no links, no hard
    links), no credential-like names or private keys, at most 4 of 8 MB each. Legacy OPENBOT_IMAGE lines
    are removed. The reply gets a note for any file refused here; a folder that is missing or unreadable
    is said in the reply, never raised."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    files: list[tuple[str, bytes]] = []
    notes: list[str] = []
    reply = OUTBOUND_IMAGE_RE.sub("", reply).strip()
    try:
        outbox_fd = os.open(outbox, flags)
    except OSError:
        return (reply + "\n\n" if reply else "") + "Not attached: the files could not be read.", []
    try:
        if outbox.is_symlink() or outbox.parent.is_symlink():
            return (reply + "\n\n" if reply else "") + "Not attached: the reply folder is not safe.", []
        with os.scandir(outbox_fd) as entries:
            names = sorted(entry.name for entry in entries
                           if not entry.name.startswith(".") and not entry.name.endswith(".tmp")
                           and Path(entry.name).suffix.lower() in _SEND_FILE_IMAGE_SUFFIXES)
        for name in names:
            if len(files) >= SEND_FILE_MAX_FILES:
                notes.append(f"{name}: a reply can carry at most {SEND_FILE_MAX_FILES} pictures")
                continue
            try:
                if "/" in name or "\n" in name or "\r" in name or len(name) > 255:
                    raise ValueError("unsafe file name")
                if _looks_like_credential(name):
                    raise ValueError("looks like a credential")
                fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=outbox_fd)
                with os.fdopen(fd, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("not a regular file")
                    if info.st_nlink > 1:
                        raise ValueError("hard links are not sent")
                    if not 0 < info.st_size <= SEND_FILE_MAX_BYTES:
                        raise ValueError("empty or larger than 8 MB")
                    data = handle.read(SEND_FILE_MAX_BYTES + 1)
                if not 0 < len(data) <= SEND_FILE_MAX_BYTES:
                    raise ValueError("empty or larger than 8 MB")
                if _PRIVATE_KEY_RE.search(data):
                    raise ValueError("contains a private key")
                if image_file_type(data) is None:
                    raise ValueError("not a PNG, JPEG or WebP picture")
            except (OSError, ValueError) as error:
                notes.append(f"{name}: {error}")
                continue
            files.append((name, data))
    except OSError:
        return (reply + "\n\n" if reply else "") + "Not attached: the files could not be read.", []
    finally:
        os.close(outbox_fd)
    if notes:
        reply = (reply + "\n\n" if reply else "") + "Not attached:\n" + "\n".join(f"- {note}" for note in notes)
    return reply, files


def blank_tool_call_arguments(body: dict) -> int:
    """Free the send_file arguments (each picture's base64) a body carries in its history, once detection
    has read what it needs. The gateway never forwards them: only the person's text reaches the pane."""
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


def send_file_events(files: list[tuple[str, bytes]]) -> list[dict]:
    """One AG-UI tool call per file, for OpenBot's `send_file` (contents base64)."""
    events: list[dict] = []
    parent = str(uuid.uuid4())
    for name, data in files:
        call = "call_" + uuid.uuid4().hex[:24]
        events.append({"type": "TOOL_CALL_START", "toolCallId": call, "toolCallName": SEND_FILE,
                       "parentMessageId": parent})
        events.append({"type": "TOOL_CALL_ARGS", "toolCallId": call, "delta": json.dumps(
            {"name": name, "content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})})
        events.append({"type": "TOOL_CALL_END", "toolCallId": call})
    return events

def persist_reply_images(reply: str, outbox: Path) -> str:
    """Automatically attach images placed in this request's private outbox.

    Default inline mode places image bytes within OpenBot's already-authenticated
    conversation (AG-UI AssistantMessage.content remains a string). Opt-in
    signed_url mode is available for deployments approving capability links.
    Legacy OPENBOT_IMAGE lines are removed when an actual image is available;
    arbitrary model-generated indentation cannot suppress delivery.
    """
    published: list[Path] = []
    previews: list[str] = []
    total_inline = 0
    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        if hasattr(os, "O_NOFOLLOW"):
            directory_flags |= os.O_NOFOLLOW
        outbox_fd = os.open(outbox, directory_flags)
        if outbox.is_symlink() or outbox.parent.is_symlink():
            os.close(outbox_fd)
            raise RuntimeError("Screenshot directory is unsafe")
        # Both the directory enumeration and file opens use the same dir_fd,
        # preventing a swapped ancestor from redirecting the file reads.
        try:
            with os.scandir(outbox_fd) as entries:
                names = sorted(entry.name for entry in entries
                               if Path(entry.name).suffix.lower() in OUTBOUND_IMAGE_EXTENSIONS)
            if not names:
                return reply
            if len(names) > MAX_OUTBOUND_IMAGES:
                raise RuntimeError(f"Outbox contains more than {MAX_OUTBOUND_IMAGES} screenshots")
            if ARTIFACT_MODE == "signed_url" and (not ARTIFACT_DIR or not PUBLIC_ORIGIN):
                raise RuntimeError("Screenshot delivery is not configured on the Agent Fabric gateway")
            artifact_root: Path | None = None
            if ARTIFACT_MODE == "signed_url":
                artifact_root = Path(ARTIFACT_DIR)
                if not artifact_root.is_absolute() or artifact_root.is_symlink():
                    raise RuntimeError("Artifact directory is unsafe")
                artifact_root.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(artifact_root, 0o700)
            for name in names:
                if (name in (".", "..") or ".." in name or name.startswith(".") or
                        len(name) > 255 or "\n" in name or "\r" in name):
                    raise RuntimeError("Unsafe screenshot filename")
                flags = os.O_RDONLY
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(name, flags, dir_fd=outbox_fd)
                with os.fdopen(fd, "rb") as handle:
                    metadata = os.fstat(handle.fileno())
                    if not stat.S_ISREG(metadata.st_mode) or not (0 < metadata.st_size <= MAX_FILE_SIZE):
                        raise RuntimeError("Screenshot must be a regular file of at most 8 MiB")
                    data = handle.read(MAX_FILE_SIZE + 1)
                kind = image_file_type(data)
                if kind is None or len(data) > MAX_FILE_SIZE:
                    raise RuntimeError("Screenshot is not a supported PNG, JPEG, or WebP image")
                extension, mime = kind
                if ARTIFACT_MODE == "inline":
                    total_inline += len(data)
                    if (len(data) > MAX_INLINE_IMAGE_BYTES or
                            total_inline > MAX_INLINE_IMAGES_TOTAL):
                        raise RuntimeError(
                            "Screenshot is too large for private chat storage. "
                            "Compress it to at most 2 MiB per image, 4 MiB total."
                        )
                    url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
                    previews.append(f"![Screenshot]({url})")
                    continue
                assert artifact_root is not None
                # Remove only bridge-generated images that have passed their
                # configured retention; never evict an unexpired screenshot.
                used = 0
                for existing in artifact_root.iterdir():
                    if not ARTIFACT_RE.fullmatch("/artifacts/" + existing.name) or existing.is_symlink():
                        continue
                    info = existing.stat()
                    if time.time() - info.st_mtime > ARTIFACT_TTL_SECONDS:
                        existing.unlink(missing_ok=True)
                    elif stat.S_ISREG(info.st_mode):
                        used += info.st_size
                if used + len(data) > ARTIFACT_STORAGE_BYTES:
                    raise RuntimeError("Screenshot storage is full; no unexpired images were removed")
                secret = secrets.token_urlsafe(32)
                destination = artifact_root / f"{secret}.{extension}"
                write_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    write_flags |= os.O_NOFOLLOW
                fd = os.open(destination, write_flags, 0o600)
                published.append(destination)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                url = f"{PUBLIC_ORIGIN}/artifacts/{destination.name}"
                previews.append(f"![Screenshot]({url})\n\n[Open screenshot]({url})")
        finally:
            os.close(outbox_fd)
        prose = OUTBOUND_IMAGE_RE.sub("", reply).strip()
        return (prose + "\n\n" if prose else "") + "\n\n".join(previews)
    except (OSError, ValueError) as exc:
        for path in published:
            path.unlink(missing_ok=True)
        raise RuntimeError("Could not safely deliver the agent screenshot") from exc
    except Exception:
        for path in published:
            path.unlink(missing_ok=True)
        raise


def extract_reply(transcript: str, marker_id: str) -> str:
    # The prompt itself contains the sentinels. Take the LAST complete pair.
    begin = f"OPENBOT_BEGIN_{marker_id}"
    end = f"OPENBOT_END_{marker_id}"
    parts = list(re.finditer(re.escape(begin) + r"\s*(.*?)\s*" + re.escape(end),
                             transcript, flags=re.DOTALL))
    if not parts:
        raise RuntimeError(
            "Could not correlate the agent's answer with the request. "
            "Check the Herdr pane; the prompt may already have been submitted. "
            "Do not retry automatically."
        )
    text = parts[-1].group(1).strip()
    if (not text or text == "<your response>" or
            "OPENBOT_BEGIN_" in text or "OPENBOT_END_" in text):
        raise RuntimeError("Agent reply could not be safely extracted; inspect Herdr")
    return text


def normalize_prose_wrapping(text: str) -> str:
    """Undo apparent terminal-style wrapping in ordinary prose only.

    Herdr may return literal newlines in what is visually one paragraph. OpenBot
    then wraps those already-broken lines again. Only reflow sufficiently long,
    clearly prose-like runs; keep Markdown layout and ambiguous text verbatim.
    """
    if "\n" not in text:
        return text

    structural = re.compile(
        r"^(?:\s{0,3}(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s?|(?:-{3,}|\*{3,}|_{3,})\s*$)"
        r"|\s{0,3}(?:\|.*\||<[/!A-Za-z]|::\s*$|\d{4}-\d{2}-\d{2}\s)"
        r"|\s{0,3}(?:sudo |\$ |>>> |curl |git |python\d? |systemctl )|\s{4,}|\t)"
    )
    speaker = re.compile(r'^\s{0,3}[A-Z][\w .-]{0,24}:\s')
    fence = re.compile(r'^\s{0,3}(`{3,}|~{3,})')
    output: list[str] = []
    pending: list[str] = []
    fence_char = ""
    fence_length = 0
    in_structured_block = False

    def flush() -> None:
        if (len(pending) > 1 and len(pending[0]) >= 60 and
                all(len(re.findall(r"[A-Za-z]+", line)) >= 4 for line in pending)):
            output.append(" ".join(line.strip() for line in pending))
        else:
            output.extend(pending)
        pending.clear()

    for line in text.split("\n"):
        trimmed = line.strip()
        marker = fence.match(line)
        if fence_char:
            output.append(line)
            if marker and marker.group(1)[0] == fence_char and len(marker.group(1)) >= fence_length:
                fence_char = ""
            continue
        if marker:
            flush()
            fence_char, fence_length = marker.group(1)[0], len(marker.group(1))
            output.append(line)
            continue
        if not trimmed:
            flush()
            output.append(line)
            in_structured_block = False
            continue
        if (in_structured_block or structural.match(line) or speaker.match(line) or
                trimmed.endswith(":") or line.endswith(("  ", "\\")) or
                any(c in line for c in "{}") or
                len(re.findall(r"[A-Za-z]+", line)) < 4):
            flush()
            output.append(line)
            if structural.match(line) and re.match(r'^\s{0,3}(?:[-*+]\s|\d+[.)]\s)', line):
                in_structured_block = True
            continue
        if pending and re.search(r'[.!?]["\']?$', pending[-1].strip()) and trimmed[:1].isupper():
            # A standalone sentence followed by another capitalized line may
            # be an intentional paragraph break without an empty line.
            flush()
        pending.append(line)
    flush()
    return "\n".join(output)


class Handler(BaseHTTPRequestHandler):
    server_version = "OpenBotHerdrBridge/0.7.0"

    def log_message(self, format_string: str, *args: object) -> None:
        # Deliberately never logs request bodies, authorization, or agent output.
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(),
                                          format_string % args))

    # Set by scope(): the client key's name for this request (None for the gateway's own keys), and
    # whether that key may switch models (the gateway's own keys always may, as before).
    client: str | None = None
    client_model_switch = False
    client_slot: str | None = None  # the client whose slot this request holds
    client_deadline: float | None = None  # monotonic end of a client key's run

    def client_capped(self, deadline: float) -> float:
        return deadline if self.client_deadline is None else min(deadline, self.client_deadline)

    def check_client_run_limit(self) -> None:
        if self.client_deadline is not None and time.monotonic() >= self.client_deadline:
            raise RuntimeError(f"This client's run limit ({CLIENT_RUN_SECONDS} s) was reached. "
                               "The run was ended for this client; nothing was resubmitted.")

    def scope(self):
        header = self.headers.get("Authorization", "")
        scope = credential_scope(header, TOKEN, TOKEN_SHA256, ROUTE_HASHES)
        self.client, self.client_model_switch = None, False
        if scope is None and CLIENT_KEYS is not None:
            client, scope, switch = CLIENT_KEYS.herdr_grant(header, ALL_ROUTES, globals().get("DISCOVERY"))
            if client:
                path = urlsplit(self.path).path
                if not client_route_allowed(self.command, path):
                    # Deny by default: a client key reaches only the routes listed in CLIENT_ROUTES.
                    self.log_message("client=%s refused %s %s", client, self.command, path)
                    return None
                self.client, self.client_model_switch = client, switch
                self.log_message("client=%s %s %s", client, self.command, path)
        return scope

    def client_still_allowed(self, session: str, pane: str) -> bool:
        """Re-check a client key just before its prompt is sent: a key revoked while the request
        waited in the queue sends nothing."""
        if self.client is None:
            return True
        client, scope, _ = CLIENT_KEYS.herdr_grant(self.headers.get("Authorization", ""), ALL_ROUTES, None)
        return client == self.client and in_scope(scope, session, pane)

    def authorized(self) -> bool:
        return self.scope() is not None

    def json_response(self, status: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            self.json_response(200, {"ok": True, "version": "0.7.0", "mode": "multi-agent",
                                     "busy_wait_enabled": BUSY_WAIT_SECONDS > 0,
                                     "model_control": {"read": True, "switch": MODEL_SWITCH}})
            return
        # Public capability links do not carry the gateway's broad bearer
        # credential. Possession of a 256-bit random path is the only grant.
        artifact = ARTIFACT_RE.fullmatch(path)
        if artifact:
            if ARTIFACT_MODE != "signed_url" or not ARTIFACT_DIR:
                self.json_response(404, {"error": "not_found"})
                return
            location = Path(ARTIFACT_DIR) / f"{artifact.group(1)}.{artifact.group(2)}"
            try:
                flags = os.O_RDONLY
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(location, flags)
                with os.fdopen(fd, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_SIZE or
                            time.time() - info.st_mtime > ARTIFACT_TTL_SECONDS):
                        self.json_response(404, {"error": "not_found"})
                        return
                    data = handle.read(MAX_FILE_SIZE + 1)
                kind = image_file_type(data)
                if not kind or kind[0] != artifact.group(2):
                    self.json_response(404, {"error": "not_found"})
                    return
            except OSError:
                self.json_response(404, {"error": "not_found"})
                return
            self.send_response(200)
            self.send_header("Content-Type", kind[1])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", "inline")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return
        scope = self.scope()
        if scope is None:
            self.json_response(401, {"error": "unauthorized"})
            return
        model_route = MODEL_ROUTE.fullmatch(path.rstrip("/"))
        if model_route:
            agent = self.model_target(scope, model_route)
            if agent is not None:
                refresh = "refresh=1" in (urlsplit(self.path).query or "").split("&")
                self.json_response(200, model_view(*model_route.groups(), agent, refresh=refresh))
            return
        if path.startswith("/requests/") and LEDGER is not None:
            key = path.removeprefix("/requests/")
            if not re.fullmatch(r"[a-f0-9]{64}", key):
                self.json_response(404, {"error": "not_found"})
                return
            record = LEDGER.get(key)
            if record is not None and not in_scope(scope, record["session"], record["pane"]):
                record = None  # another agent's request: indistinguishable from unknown
            if record is not None and not (self.client is None or CLIENT_REQUESTS.visible(key, self.client)):
                record = None  # a client key reads only the requests it started itself
            if record is None:
                self.json_response(404, {"error": "not_found"})
            else:
                self.json_response(200, {"id": key, "state": record["state"],
                                         "reply": record["reply"] if record["state"] == "finished" else None})
            return
        if path in ("/agents", "/attention"):
            sessions = []
            visible = SESSIONS if scope == ALL_ROUTES else tuple(s for s in SESSIONS
                                                                   if any(r[0] == s for r in scope))
            for session in visible:
                try:
                    agents = [public_agent_info(session, a) for a in list_agents(session)
                              if in_scope(scope, session, a["pane_id"])]
                    sessions.append({"name": session, "online": True, "agents": agents})
                except (RuntimeError, OSError, subprocess.TimeoutExpired,
                        ValueError, json.JSONDecodeError):
                    # A stopped session remains visible without being started.
                    sessions.append({"name": session, "online": False, "agents": []})
            if path == "/attention":
                self.json_response(200, {"blocked": [a for s in sessions for a in s["agents"]
                                                    if a["status"] == "blocked"],
                                         "offline_sessions": [s["name"] for s in sessions
                                                              if not s["online"]],
                                         "unresolved_requests": [r for r in (LEDGER.unresolved() if LEDGER else [])
                                                                 if in_scope(scope, r["session"], r["pane"])
                                                                 and (self.client is None or CLIENT_REQUESTS.visible(r["id"], self.client))]})
            else:
                self.json_response(200, {"version": "0.7.0", "sessions": sessions})
            return
        if path == "/agent" and TARGET and scope == ALL_ROUTES and self.client is None:
            try:
                self.json_response(200, {"target": TARGET, "machine": MACHINE or "local",
                                         "state": target_state()})
            except Exception as exc:
                self.json_response(503, {"error": str(exc)})
            return
        self.json_response(404, {"error": "not_found"})

    def model_target(self, scope, route) -> dict | None:
        """The live agent behind a model route, or None once an error response has been sent."""
        session, pane_id = route.groups()
        if not in_scope(scope, session, pane_id):
            self.json_response(404, {"error": "agent_not_found"})
            return None
        try:
            return live_target(session, pane_id)
        except LookupError:
            self.json_response(404, {"error": "agent_not_found"})
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError):
            self.json_response(503, {"error": "Herdr session unavailable"})
        return None

    def do_PUT(self) -> None:
        """Switch an agent's model and effort for its current session only (model_control.py)."""
        path = urlsplit(self.path).path.rstrip("/")
        route = MODEL_ROUTE.fullmatch(path)
        if not route:
            self.json_response(404, {"error": "not_found"})
            return
        scope = self.scope()
        if scope is None:
            self.json_response(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_MODEL_BODY:
            self.json_response(400, {"error": "Expected a small JSON body: {\"model\": ..., \"effort\": ...}"})
            return
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            self.json_response(400, {"error": "Invalid JSON"})
            return
        if not isinstance(body, dict):
            self.json_response(400, {"error": "Invalid JSON"})
            return
        agent = self.model_target(scope, route)
        if agent is None:
            return
        session, pane_id = route.groups()
        kind = str(agent.get("agent") or "")
        if not MODEL_SWITCH:
            self.json_response(403, {"error": "model_switch_disabled"})
            return
        if self.client is not None and not self.client_model_switch:
            self.json_response(403, {"error": "model_switch_not_allowed",
                                     "message": "This client key may read the model but not switch it"})
            return
        try:
            models = agent_catalogue(session, pane_id, kind)
            option, effort = model_control.validate(models, body.get("model"), body.get("effort"))
        except model_control.Unsupported as exc:
            self.json_response(501, {"error": "unsupported", "message": str(exc)})
            return
        except model_control.InvalidChoice as exc:
            self.json_response(422, {"error": "invalid_choice", "message": str(exc)})
            return
        except (OSError, ValueError):
            self.json_response(501, {"error": "unsupported", "message": "Model list unreadable on this host"})
            return
        lock = target_lock(session, pane_id)
        if not lock.acquire(blocking=False):
            self.json_response(409, {"error": "agent_busy", "message": "A request is running on this agent"})
            return
        try:
            try:
                current = agent_record(session, pane_id)
                if agent_identity(current) != agent_identity(agent) or normalized_state(current) not in ("idle", "done"):
                    self.json_response(409, {"error": "agent_busy",
                                             "message": "Models switch only while the agent is idle"})
                    return
                state = model_control.driver_for(kind).switch(HerdrPane(session, pane_id), option, effort)
            except model_control.NotIdle as exc:
                self.json_response(409, {"error": "agent_not_ready", "message": str(exc)})
                return
            except model_control.Unverified as exc:
                self.log_message("Model switch unverified on %s/%s (%s)", session, pane_id, kind)
                self.json_response(502, {"error": "switch_unverified", "message": str(exc)})
                return
            except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError):
                self.json_response(503, {"error": "Herdr session unavailable"})
                return
            remember_model_state(session, pane_id, agent, state)
            self.log_message("Model switched on %s/%s (%s) for this session", session, pane_id, kind)
            self.json_response(200, model_control.describe(kind, models, state, switchable=True, reason=None,
                                                           observed_at=observed_iso(time.monotonic())))
        finally:
            lock.release()

    def offers_send_file(self, body: dict) -> bool:
        """send_file hand-back is OpenBot's; a client key's reply carries its pictures inline."""
        return self.client is None and offers_send_file(body)

    def send_event(self, payload: dict) -> None:
        message = "data: " + json.dumps(payload, separators=(",", ":")) + "\n\n"
        self.wfile.write(message.encode("utf-8"))
        self.wfile.flush()

    def start_stream(self, thread_id: str, run_id: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.end_headers()
        self.send_event({"type": "RUN_STARTED", "threadId": thread_id,
                         "runId": run_id})

    def send_progress(self, state: str) -> None:
        # AG-UI CUSTOM is a valid event but does not become assistant prose.
        # The upstream OpenBot stream watchdog observes bytes, not just text.
        self.send_event({"type": "CUSTOM", "name": "agent-fabric.progress",
                         "value": {"state": state}})

    def send_submitted_event(self, payload: dict) -> None:
        """Continue tracking a submitted run if its browser stream closes.

        Once Herdr has been invoked, dropping the stream must not abandon the
        work or release this pane's lock before the result is reconciled.
        Waiting (not yet submitted) requests still stop on a broken stream.
        """
        if getattr(self, "_stream_detached", False):
            return
        try:
            self.send_event(payload)
        except (BrokenPipeError, ConnectionResetError):
            self._stream_detached = True

    def send_submitted_progress(self, state: str) -> None:
        self.send_submitted_event({"type": "CUSTOM", "name": "agent-fabric.progress",
                                   "value": {"state": state}})

    def send_reply(self, msg_id: str, thread_id: str, run_id: str,
                   response: str, files: list | None = None) -> None:
        self.send_event({"type": "TEXT_MESSAGE_START", "messageId": msg_id,
                         "role": "assistant"})
        self.send_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": msg_id,
                         "delta": response})
        self.send_event({"type": "TEXT_MESSAGE_END", "messageId": msg_id})
        # OpenBot 1.2+: the reply's files as its send_file calls, before the run ends.
        for event in send_file_events(files or []):
            self.send_event(event)
        self.send_event({"type": "RUN_FINISHED", "threadId": thread_id,
                         "runId": run_id})

    def answer_send_file_continuation(self, body: dict, results: list[dict]) -> None:
        """OpenBot's run after our send_file calls carries only their results. Answered here: no ledger
        row, no prompt, nothing typed into the pane. Text only when a file was refused."""
        thread_id = str(body.get("threadId") or uuid.uuid4())
        run_id = str(body.get("runId") or uuid.uuid4())
        self.log_message("send_file continuation answered here: files=%d refused=%d", len(results),
                         sum(1 for result in results if result.get("ok") is not True))
        self.start_stream(thread_id, run_id)
        text = send_file_continuation_text(results)
        if text:
            self.send_reply(str(uuid.uuid4()), thread_id, run_id, text)
        else:
            self.send_event({"type": "RUN_FINISHED", "threadId": thread_id, "runId": run_id})

    @staticmethod
    def read_activity(session: str, pane_id: str) -> tuple[str, int] | None:
        """What the agent is doing, from its visible screen; None when that cannot be read."""
        try:
            screen = command("agent", "read", pane_id, "--source", "visible",
                             session=session, wait_seconds=5)
            return activity_line.summary(screen)
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired):
            return None

    def gateway_address(self) -> str:
        """This gateway as an agent on the same machine reaches it."""
        host = HOST if HOST not in ("", "0.0.0.0", "::") else "127.0.0.1"
        return f"http://[{host}]:{PORT}" if ":" in host else f"http://{host}:{PORT}"

    def browser_call(self, key: str) -> None:
        """POST /openbot-browser/<key>: one browser action for the agent's current turn."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 8192:
                raise ValueError("bad length")
            body = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError):
            self.json_response(400, {"error": "Invalid browser request."})
            return
        status, result = herdr_browser.call(key, body)
        self.json_response(status, result)

    def prompt_with_liveness(self, session: str, pane_id: str, prompt: str,
                             marker_id: str) -> str:
        """Submit once. Give a working turn time to finish before timing reply correlation."""
        extend_working = RECOVERY_SECONDS > 0 and ACTIVE_WAIT_SECONDS > 0
        active_deadline = self.client_capped(time.monotonic() + ACTIVE_WAIT_SECONDS)
        initial_agent = agent_record(session, pane_id) if extend_working else {}
        terminal_id = initial_agent.get("terminal_id")

        def native_session(agent: dict):
            identity = agent.get("agent_session")
            return identity.get("value") if isinstance(identity, dict) else None

        session_id = native_session(initial_agent)
        args = ("agent", "prompt", pane_id, prompt, "--wait", "--until", "idle",
                "--until", "done", "--until", "blocked", "--timeout", str(TIMEOUT_MS))
        timeout_error: Exception | None = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            submitted = pool.submit(command, *args, session=session,
                                    wait_seconds=TIMEOUT_MS / 1000 + 15)
            last_beat, last_line = time.monotonic(), None
            while True:
                try:
                    submitted.result(timeout=ACTIVITY_SECONDS if ACTIVITY_LINE else HEARTBEAT_SECONDS)
                    break
                except FutureTimeout:
                    activity = self.read_activity(session, pane_id) if ACTIVITY_LINE else None
                    now = time.monotonic()
                    if activity is not None and activity[0] != last_line:
                        last_line, last_beat = activity[0], now
                        self.send_submitted_event({"type": "CUSTOM", "name": "agent-fabric.progress",
                                                   "value": {"state": "working", "line": activity[0],
                                                             "elapsedSeconds": activity[1]}})
                    elif now - last_beat >= HEARTBEAT_SECONDS:
                        last_beat = now
                        self.send_submitted_progress("working")
                except (RuntimeError, subprocess.TimeoutExpired) as exc:
                    timeout_error = exc
                    break

        if timeout_error is not None and "agent_prompt_stalled" in str(timeout_error):
            # Herdr saw no working state: most often Claude refused the prompt because it is signed out.
            try:
                screen = command("agent", "read", pane_id, "--source", "visible",
                                 session=session, wait_seconds=15)
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired):
                screen = ""
            if signed_out_screen(screen):
                raise RuntimeError(SIGNED_OUT_MESSAGE) from timeout_error

        if timeout_error is not None:
            message = str(timeout_error).lower()
            if (RECOVERY_SECONDS <= 0 or
                    not ("timed out waiting for agent status" in message or
                         isinstance(timeout_error, subprocess.TimeoutExpired))):
                raise timeout_error

        # Herdr cannot read recent history from an active Claude pane. A CLI
        # wait timeout does not mean the turn stopped. Only start the shorter
        # marker-correlation window when the pane is available to read.
        correlation_deadline = None
        while True:
            agent = agent_record(session, pane_id)
            state = normalized_state(agent)
            current_session = native_session(agent)
            if ((terminal_id and agent.get("terminal_id") != terminal_id)
                    or (session_id and current_session and current_session != session_id)):
                raise RuntimeError("Agent session changed after submission. Inspect Herdr before retrying.")
            session_id = session_id or current_session
            if state == "blocked":
                raise RuntimeError(f"Agent {pane_id} needs an approval or answer in Herdr")

            now = time.monotonic()
            self.check_client_run_limit()
            if extend_working and state == "working":
                if now >= active_deadline:
                    raise RuntimeError(
                        "Agent is still working after the gateway's active wait limit. "
                        "The request was submitted once. Inspect Herdr before retrying."
                    )
                correlation_deadline = None
                self.send_submitted_progress("working")
                time.sleep(min(STATE_POLL_SECONDS, max(0.0, active_deadline - time.monotonic())))
                continue

            if correlation_deadline is None:
                correlation_deadline = self.client_capped(now + RECOVERY_SECONDS)
            try:
                transcript = command("agent", "read", pane_id,
                                     "--source", "recent-unwrapped", "--lines", "200",
                                     session=session, wait_seconds=30)
                return normalize_prose_wrapping(extract_reply(transcript, marker_id))
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                if time.monotonic() >= correlation_deadline:
                    self.check_client_run_limit()
                    raise RuntimeError(
                        "Submitted agent reply could not be correlated "
                        "within the recovery window. Inspect Herdr before retrying; "
                        "automatic resubmission is disabled."
                    ) from exc
            self.send_submitted_progress("recovering")
            time.sleep(min(STATE_POLL_SECONDS, max(0.0, correlation_deadline - time.monotonic())))

    def take_buffered(self, limit: int) -> bytes:
        """The body bytes the header read already buffered, up to `limit`, without waiting for more: a
        non-blocking read1 returns only what is buffered. Later reads use the socket itself."""
        out = b""
        try:
            self.connection.settimeout(0.0)
            while len(out) < limit:
                chunk = self.rfile.read1(limit - len(out))
                if not chunk:
                    break
                out += chunk
        except (BlockingIOError, OSError):
            pass
        finally:
            self.connection.settimeout(30)
        return out

    def too_many_files_reply(self, error: "PayloadTooLarge") -> None:
        """A body over the limit is answered in the chat, not with a 413. On OpenBot 1.2+ every file a Bot
        sent stays in the conversation's history (base64, upstream ask 16), so a chat that has carried many
        files eventually sends more than a gateway takes, on every turn. The person is told to start a
        new chat; nothing reaches the agent.

        The run's ids come from the companion's x-openbot-thread-id / x-openbot-run-id headers, or else the
        body's top-level keys (its head, then its tail). The rest of the body is drained first (bounded,
        30 s), so the client reads this answer instead of a connection reset (EPIPE in Node clients)."""
        head = getattr(error, "head", b"") or b""
        tail = head[-65536:]
        declared = self.headers.get("Content-Length")
        drained = len(head)
        if declared and declared.isdigit():
            # Bounded in time AND bytes. Socket reads only (a timed-out rfile would refuse every later read and
            # skip the linger below); each wait follows the time left, so a trickle can't hold the thread.
            left = min(int(declared) - len(head), DRAIN_MAX_BYTES)
            deadline = time.monotonic() + DRAIN_SECONDS
            while left > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                # What rfile still holds (non-blocking, never a timed-out file object), else the socket.
                chunk = self.take_buffered(min(left, 1 << 20))
                if not chunk:
                    try:
                        self.connection.settimeout(min(STALL_SECONDS, remaining))
                        chunk = self.connection.recv(min(left, 1 << 20))
                    except socket.timeout:
                        break      # stalled: nothing for STALL_SECONDS; answer now (the linger below follows)
                    except OSError:
                        break
                if not chunk:
                    break
                left -= len(chunk)
                drained += len(chunk)
                if len(head) < 65536:
                    head += chunk[: 65536 - len(head)]
                tail = (tail + chunk)[-65536:]
        # The x-openbot-* headers come from any holder of this gateway's bearer, not only the companion. They
        # only LABEL this answer on this same connection (cut to 200 characters, JSON-escaped by send_event).
        # They must never drive routing, the ledger or anything else, unless trust is limited to
        # companion-only route tokens.
        ids = {}
        for key, header in (("threadId", "X-OpenBot-Thread-Id"), ("runId", "X-OpenBot-Run-Id")):
            value = (self.headers.get(header) or "").strip()
            ids[key] = value[:200] if value else (top_level_id(head, tail, key) or str(uuid.uuid4()))
        self.log_message("request over the body limit: Content-Length=%s drained=%d limit=%d; answered 'too many files'",
                         declared, drained, MAX_BODY)
        self.close_connection = True
        self.start_stream(ids["threadId"], ids["runId"])
        self.send_reply(str(uuid.uuid4()), ids["threadId"], ids["runId"],
                        "This chat has too many files in it for me to continue here. "
                        "Please start a new chat with me, and I'll pick up from there.")
        # A lingering close, as web servers do: finish writing, half-close, and read on briefly, so a client
        # still sending (a trickle past the drain deadline) gets this answer and a FIN, not a reset that
        # would throw the answer away.
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            linger_until = time.monotonic() + 2.0
            while (remaining := linger_until - time.monotonic()) > 0:
                self.connection.settimeout(min(0.5, remaining))
                try:
                    if not self.connection.recv(65536):
                        break
                except socket.timeout:
                    continue
        except OSError:
            pass

    def read_request_body(self) -> bytes:
        """Read bounded JSON bodies using Content-Length or HTTP chunked framing."""
        encoding = self.headers.get("Transfer-Encoding", "").strip().lower()
        content_length = self.headers.get("Content-Length")
        self.log_message("AGUI request framing: Content-Length=%r Transfer-Encoding=%r Limit=%d",
                         content_length, encoding, MAX_BODY)
        self.connection.settimeout(30)
        if encoding:
            if encoding != "chunked" or content_length is not None:
                raise ValueError("Unsupported or ambiguous request framing")
            chunks: list[bytes] = []
            total = 0
            # Off rfile (a timed-out file object refuses every later read): what the header read buffered, then
            # the socket, under one deadline that grows with the bytes received (the Content-Length rule).
            pending = bytearray()
            started = time.monotonic()

            def fill(want: int) -> bool:
                while len(pending) < want:
                    remaining = started + body_read_seconds(total + len(pending)) - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("The request body did not arrive in time")
                    chunk = self.take_buffered(1 << 20)
                    if not chunk:
                        self.connection.settimeout(min(30.0, remaining))
                        try:
                            chunk = self.connection.recv(1 << 20)
                        except socket.timeout:
                            continue
                        if not chunk:
                            return False
                    pending.extend(chunk)
                return True

            def readline(limit: int) -> bytes:
                while True:
                    at = pending.find(b"\n")
                    if at >= 0:
                        line = bytes(pending[: at + 1])
                        del pending[: at + 1]
                        return line
                    if len(pending) > limit or not fill(len(pending) + 1):
                        line = bytes(pending[: limit + 1])
                        del pending[: limit + 1]
                        return line

            def read_exact(n: int) -> bytes:
                fill(n)
                out = bytes(pending[:n])
                del pending[:n]
                return out

            while True:
                length_line = readline(1024)
                if not length_line or len(length_line) > 1024:
                    raise ValueError("Invalid chunk header")
                try:
                    size = int(length_line.split(b";", 1)[0].strip(), 16)
                except ValueError:
                    raise ValueError("Invalid chunk size") from None
                if size < 0 or total + size > MAX_BODY:
                    error = PayloadTooLarge(f"Request exceeds the {MAX_BODY // (1024 * 1024)} MiB AG-UI limit")
                    error.head = b"".join(chunks)[:65536]
                    raise error
                if size == 0:
                    # Consume permitted trailers so the framing stays well-formed.
                    trailer_bytes = 0
                    while True:
                        trailer = readline(1024)
                        trailer_bytes += len(trailer)
                        if not trailer or len(trailer) > 1024 or trailer_bytes > 8192:
                            raise ValueError("Invalid request trailers")
                        if trailer in (b"\r\n", b"\n"):
                            if pending:
                                # Bytes past the body (a pipelined request) were read off the socket: this
                                # connection can't serve them, so it closes after this answer.
                                self.close_connection = True
                            return b"".join(chunks)
                chunk = read_exact(size)
                if len(chunk) != size or read_exact(2) != b"\r\n":
                    raise ValueError("Truncated or malformed request chunk")
                total += size
                chunks.append(chunk)

        try:
            size = int(content_length or "0")
        except ValueError:
            raise ValueError("Invalid Content-Length") from None
        if size > MAX_BODY:
            error = PayloadTooLarge(f"Request exceeds the {MAX_BODY // (1024 * 1024)} MiB AG-UI limit")
            # The head of the body names the run (OpenBot sends threadId and runId first); the rest is never read.
            # What the header read already buffered; the drain fills the head to 64 KB with the rest.
            error.head = self.take_buffered(min(size, 65536))
            raise error
        if size <= 0:
            raise ValueError("Invalid request size")
        # One deadline for the whole body (a sender trickling data can't hold a thread for 30 s per read), and
        # socket reads after what the header read buffered, so a timeout never poisons the file object.
        parts = [self.take_buffered(size)]
        got = len(parts[0])
        deadline = time.monotonic() + body_read_seconds(size)
        while got < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("The request body did not arrive in time")
            chunk = self.take_buffered(min(size - got, 1 << 20))
            if not chunk:
                self.connection.settimeout(min(30.0, remaining))
                try:
                    chunk = self.connection.recv(min(size - got, 1 << 20))
                except socket.timeout:
                    continue
            if not chunk:
                break
            parts.append(chunk)
            got += len(chunk)
        data = b"".join(parts)
        if len(data) != size:
            raise ValueError("Incomplete request body")
        return data

    def do_POST(self) -> None:
        try:
            self.post()
        finally:
            if self.client_slot:
                CLIENT_REQUESTS.release_slot(self.client_slot)
                self.client_slot = None

    def post(self) -> None:
        path = urlsplit(self.path).path.rstrip("/")
        browser = BROWSER_ROUTE.fullmatch(path)
        if browser:
            # Authorised by the turn's own random key (herdr_browser.py), held only by that turn's agent.
            self.browser_call(browser.group(1))
            return
        match = AGENT_ROUTE.fullmatch(path)
        legacy = path == "/ag-ui" and bool(TARGET)
        if not match and not legacy:
            self.json_response(404, {"error": "not_found"})
            return
        scope = self.scope()
        if scope is None:
            self.json_response(401, {"error": "unauthorized"})
            return
        if (match and not in_scope(scope, *match.groups())) or (legacy and (scope != ALL_ROUTES or self.client)):
            self.json_response(404, {"error": "agent_not_found"})
            return
        if self.client is not None:
            # Client keys share a few slots between them, so they can never fill OpenBot's queue.
            if not CLIENT_REQUESTS.take_slot(self.client):
                self.json_response(503, {"error": "This client key is at its in-flight request limit",
                                         "code": "client_capacity"})
                return
            self.client_slot = self.client
            self.client_deadline = time.monotonic() + CLIENT_RUN_SECONDS
        # OpenBot's bookkeeping after our send_file calls is answered right here, before the pane is even
        # looked up: the pictures are already stored, so a closed pane or a Herdr blip must not fail it.
        # The body is read and parsed once, here; the raw bytes are let go and the run below uses this
        # parse (or raises the same error where it used to read the body).
        prepared: dict | None = None
        body_error: Exception | None = None
        try:
            parsed = json.loads(self.read_request_body())
            if isinstance(parsed, dict):
                prepared = parsed
            else:
                body_error = ValueError("Request body must be a JSON object")
        except PayloadTooLarge as exc:
            # A chat whose history (every picture a Bot sent, upstream ask 16) has outgrown the limit.
            self.too_many_files_reply(exc)
            return
        except Exception as error:  # noqa: BLE001 - raised below, where the run reads its body
            body_error = error
        if prepared is not None:
            continuation = send_file_continuation(prepared) if self.client is None else None
            if continuation is not None:
                self.answer_send_file_continuation(prepared, continuation)
                return
            freed = blank_tool_call_arguments(prepared)
            if freed:
                self.log_message("history tool-call arguments let go: %d characters", freed)
        if match:
            session, requested_pane = match.groups()
            try:
                agent = live_target(session, requested_pane)
            except LookupError:
                self.json_response(404, {"error": "agent_not_found"})
                return
            except (RuntimeError, OSError, subprocess.TimeoutExpired,
                    ValueError, json.JSONDecodeError):
                self.json_response(503, {"error": "Herdr session unavailable"})
                return
            target = requested_pane
            workdir = str(agent.get("foreground_cwd") or agent.get("cwd") or "")
            dynamic = True
        else:
            session = SESSION
            target = TARGET
            try:
                agent = agent_record(session, target)
            except (RuntimeError, OSError, subprocess.TimeoutExpired,
                    ValueError, json.JSONDecodeError):
                self.json_response(503, {"error": "Legacy agent unavailable"})
                return
            workdir = WORKDIR
            dynamic = False
        pane_id = str(agent.get("pane_id") or target)
        if not PANE_RE.fullmatch(pane_id):
            self.json_response(503, {"error": "Herdr did not identify the target pane"})
            return
        try:
            if body_error is not None:
                raise body_error
            body = prepared
            # Key names, field types and lengths only; no user content or tokens.
            self.log_message("AGUI request shape: %s",
                             json.dumps(redacted_request_shape(body), separators=(",", ":")))
            user_text, attachments = parse_user_message(body)
            if "\x00" in user_text:
                self.json_response(400, {
                    "error": "User message contains an invalid NUL character",
                    "code": "invalid_nul_character",
                })
                return
            prompt_bytes = len(user_text.encode("utf-8"))
        except PayloadTooLarge as exc:
            self.json_response(413, {"error": str(exc), "code": "request_too_large",
                                     "max_bytes": MAX_BODY})
            return
        except (ValueError, json.JSONDecodeError, TypeError, TimeoutError) as exc:
            self.json_response(400, {"error": str(exc)})
            return

        thread_id = str(body.get("threadId") or uuid.uuid4())
        run_id = str(body.get("runId") or uuid.uuid4())
        msg_id = str(uuid.uuid4())
        # A client's thread ids get their own namespace in the ledger: it can never name OpenBot's runs.
        ledger_thread = client_keys.client_thread_id(self.client, thread_id) if self.client else thread_id
        if self.client is None and CLIENT_KEYS is not None and client_keys.is_client_thread(thread_id):
            # The client namespace is the clients' own: OpenBot's keys never name a thread in it.
            self.json_response(400, {"error": "invalid thread id"})
            return
        request_key = LEDGER.key(session, pane_id, ledger_thread, run_id) if LEDGER else ""
        input_digest = LEDGER.fingerprint(user_text, attachments) if LEDGER else ""
        if LEDGER:
            previous = LEDGER.get(request_key)
            if previous:
                if previous["fingerprint"] != input_digest:
                    self.json_response(409, {"error": "Run identifier reused with different content"})
                    return
                self.start_stream(thread_id, run_id)
                if previous["state"] == "finished":
                    self.send_reply(msg_id, thread_id, run_id, previous["reply"] or "")
                else:
                    self.send_event({"type": "RUN_ERROR", "message":
                                     f"Request {request_key} was already submitted or is uncertain. "
                                     "No duplicate prompt sent. Inspect Herdr or check /requests/ID."})
                return

        wait_enabled = BUSY_WAIT_SECONDS > 0
        if wait_enabled:
            if not WAITING_SLOTS.acquire(blocking=False):
                self.json_response(503, {"error": "Bridge is at queued-request capacity"})
                return
        elif not GLOBAL_SLOTS.acquire(blocking=False):
            self.json_response(503, {"error": "Bridge is at concurrent run capacity"})
            return
        lock = target_lock(session, pane_id)
        if not wait_enabled and not lock.acquire(blocking=False):
            GLOBAL_SLOTS.release()
            self.json_response(409, {"error": "Agent is already handling an OpenBot request"})
            return

        marker_id = secrets.token_hex(8).upper()
        begin = f"OPENBOT_BEGIN_{marker_id}"
        end = f"OPENBOT_END_{marker_id}"
        have_lock = not wait_enabled
        have_slot = not wait_enabled
        stream_started = False
        ledger_reserved = False
        browser_turn: Path | None = None
        queue_ticket: object | None = None
        pane_queue = waiting_queue(session, pane_id) if wait_enabled else None
        last_progress = 0.0

        def progress_if_due(state: str) -> None:
            nonlocal last_progress
            now = time.monotonic()
            if now - last_progress >= HEARTBEAT_SECONDS:
                self.send_progress(state)
                last_progress = now

        try:
            if wait_enabled:
                self.start_stream(thread_id, run_id)
                stream_started = True
                deadline = self.client_capped(time.monotonic() + BUSY_WAIT_SECONDS)
                # Explicit FIFO: lock acquisition alone is not guaranteed fair.
                queue_ticket = object()
                with WAIT_QUEUES_GUARD:
                    assert pane_queue is not None
                    pane_queue.append(queue_ticket)
                while True:
                    with WAIT_QUEUES_GUARD:
                        if pane_queue[0] is queue_ticket and lock.acquire(blocking=False):
                            pane_queue.popleft()
                            have_lock = True
                            queue_ticket = None
                            break
                    if time.monotonic() >= deadline:
                        self.check_client_run_limit()
                        raise RuntimeError("Agent is still busy; waiting expired. No prompt submitted.")
                    progress_if_due("queued")
                    time.sleep(min(STATE_POLL_SECONDS, max(0.0, deadline - time.monotonic())))

            current_agent = agent_record(session, pane_id)
            state = normalized_state(current_agent)
            # Don't route to a process that replaced the pane occupant after
            # discovery. Herdr's native session ref exists for most Claude panes.
            original_ref = agent.get("agent_session", {}).get("value") if isinstance(
                agent.get("agent_session"), dict) else None
            current_ref = current_agent.get("agent_session", {}).get("value") if isinstance(
                current_agent.get("agent_session"), dict) else None
            if original_ref and current_ref and original_ref != current_ref:
                if wait_enabled:
                    raise RuntimeError("Agent changed while request was waiting. No prompt submitted.")
                self.json_response(409, {"error": "Agent changed while request was preparing"})
                return
            while wait_enabled and state == "working":
                if time.monotonic() >= deadline:
                    raise RuntimeError("Agent is still working; waiting expired. No prompt submitted.")
                progress_if_due("queued")
                time.sleep(min(STATE_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
                current_agent = agent_record(session, pane_id)
                updated_ref = current_agent.get("agent_session", {}).get("value") if isinstance(
                    current_agent.get("agent_session"), dict) else None
                if original_ref and updated_ref and original_ref != updated_ref:
                    raise RuntimeError("Agent session changed while queued. No prompt submitted.")
                state = normalized_state(current_agent)
            if state not in ("idle", "done") and not wait_enabled:
                self.json_response(409, {"error": f"Agent is {state}, no prompt submitted"})
                return
            if state not in ("idle", "done"):
                raise RuntimeError(f"Agent is {state}. No prompt submitted; inspect Herdr.")
            if wait_enabled:
                while not GLOBAL_SLOTS.acquire(blocking=False):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Bridge is still at capacity; waiting expired. No prompt submitted.")
                    progress_if_due("waiting_for_capacity")
                    time.sleep(min(STATE_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
                have_slot = True
                # A native Herdr operator could have started the pane while we
                # waited for capacity; revalidate before prompt submission.
                latest_agent = agent_record(session, pane_id)
                latest_ref = latest_agent.get("agent_session", {}).get("value") if isinstance(
                    latest_agent.get("agent_session"), dict) else None
                if original_ref and latest_ref and original_ref != latest_ref:
                    raise RuntimeError("Agent session changed while queued. No prompt submitted.")
                state = normalized_state(latest_agent)
                if state not in ("idle", "done"):
                    raise RuntimeError(f"Agent became {state} while queued. No prompt submitted.")
            if not self.client_still_allowed(session, pane_id):
                # Before anything is written into the agent's folder.
                if not stream_started:
                    self.json_response(401, {"error": "unauthorized"})
                    return
                raise RuntimeError("This client key was revoked while the request waited. No prompt submitted.")
            try:
                long_text = prompt_bytes > MAX_PROMPT_BYTES
                staged_items = list(attachments)
                if long_text:
                    staged_items.append(("full-user-instructions.txt", "text/plain",
                                         user_text.encode("utf-8")))
                staged = stage_attachments(staged_items, marker_id, workdir,
                                           dynamic=dynamic)
                outbox = prepare_outbox(marker_id, workdir, dynamic=dynamic)
            except (ValueError, OSError) as exc:
                if stream_started:
                    raise RuntimeError(f"Could not prepare attachment: {exc}") from exc
                self.json_response(422, {"error": str(exc)})
                return
            if not stream_started:
                self.start_stream(thread_id, run_id)
                stream_started = True
            if long_text:
                user_text = (
                    "The complete user instruction is in the attached full-user-instructions.txt "
                    "file below. Read the entire file before doing any work; do not "
                    "answer from this summary alone."
                )
            attachment_instructions = ""
            if staged:
                attachment_instructions = (
                    "\n\nThe user provided these files in your working directory. "
                    "Read them with your normal file tools as needed; the files are not "
                    "included verbatim in this prompt. A file marked "
                    "source=openbot-derived-text is a reconstructed UTF-8 text copy, "
                    "not guaranteed to be byte-for-byte identical to the upload:\n" +
                    "\n".join(f"- {path}" for path in staged)
                )
            browser_hint = ""
            try:
                # Never for a client key: OpenBot's browser and file hand-back are OpenBot's alone.
                browser_turn = None if self.client else herdr_browser.open_turn(
                    body.get("forwardedProps"), self.headers.get("Authorization"),
                    outbox, self.gateway_address())
            except OSError as exc:
                self.log_message("OpenBot browser unavailable for this request (%s)", type(exc).__name__)
            if browser_turn is not None:
                browser_hint = herdr_browser.prompt_hint(
                    browser_turn, f".openbot-outbox/{marker_id}/{browser_turn.name}", BROWSER_CLI)
            prompt = (
                f"[OpenBot pilot request {marker_id}]\n{user_text}"
                f"{attachment_instructions}\n\n"
                "For this integration test, enclose your final response between "
                "these exact lines, with no formatting around them:\n"
                f"{begin}\n<your response>\n{end}\n"
                "To return up to four screenshots, save actual PNG, JPEG, or WebP files "
                f"into .openbot-outbox/{marker_id}/. The gateway automatically attaches "
                "the image files in that directory. No OPENBOT_IMAGE declaration or "
                "special reply formatting is needed. This is optional; never claim a "
                "screenshot was attached unless you saved the image. "
                + ("Each picture can be up to 8 MB. " if self.offers_send_file(body) else "")
                + f"{browser_hint}Keep the response concise."
            )
            if not self.client_still_allowed(session, pane_id):
                raise RuntimeError("This client key was revoked while the request waited. No prompt submitted.")
            if LEDGER:
                try:
                    reserved = LEDGER.reserve(request_key, session, pane_id,
                                              input_digest, marker_id)
                except ValueError as exc:
                    raise RuntimeError(str(exc)) from exc
                if not reserved["created"]:
                    if reserved["state"] == "finished":
                        self.send_reply(msg_id, thread_id, run_id, reserved["reply"] or "")
                    else:
                        self.send_event({"type": "RUN_ERROR", "message":
                                         f"Request {request_key} is already submitted or uncertain. "
                                         "No duplicate prompt sent."})
                    return
                ledger_reserved = True
                if self.client is not None:
                    CLIENT_REQUESTS.record(request_key, self.client)  # only a row this client just created
                self.send_submitted_event({"type": "CUSTOM", "name": "agent-fabric.request",
                                           "value": {"id": request_key, "state": "submitted"}})
            response = self.prompt_with_liveness(session, pane_id, prompt, marker_id)
            outgoing: list = []
            if self.offers_send_file(body):
                # OpenBot 1.2+: every file in the outbox, pictures included, goes back as a send_file call.
                try:
                    response, outgoing = collect_for_send_file(response, outbox)
                except (OSError, RuntimeError, ValueError) as exc:
                    self.log_message("Reply pictures failed: %s", type(exc).__name__)
                    response, outgoing = response.rstrip() + "\n\nNot attached: the files could not be read.", []
            else:
                response = persist_reply_images(response, outbox)
            if LEDGER:
                # A replay gets the text only, so the ledger's copy says which pictures went with it.
                LEDGER.finish(request_key, response + replay_note([name for name, _ in outgoing]))
                ledger_reserved = False
            self.send_reply(msg_id, thread_id, run_id, response, outgoing)
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            # A protocol run failure is not proof the Herdr prompt was not sent.
            if ledger_reserved and LEDGER:
                LEDGER.uncertain(request_key)
            try:
                self.send_event({"type": "RUN_ERROR", "message": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                pass
        except (BrokenPipeError, ConnectionResetError):
            if ledger_reserved and LEDGER:
                LEDGER.uncertain(request_key)
            pass
        except OSError as exc:
            # Any other I/O error (a reply folder the agent removed, say) ends the stream with RUN_ERROR and
            # leaves the ledger row uncertain, never a traceback that leaves it "submitted" for good.
            if ledger_reserved and LEDGER:
                LEDGER.uncertain(request_key)
            self.log_message("run failed request=%s reason=%s", request_key[:12] if request_key else "-",
                             type(exc).__name__)
            try:
                if stream_started:
                    self.send_event({"type": "RUN_ERROR", "message": f"The reply could not be finished ({type(exc).__name__})."})
                else:
                    self.json_response(503, {"error": f"The reply could not be finished ({type(exc).__name__})."})
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            herdr_browser.close_turn(browser_turn)
            if queue_ticket is not None and pane_queue is not None:
                with WAIT_QUEUES_GUARD:
                    pane_queue.remove(queue_ticket)
            if have_lock:
                lock.release()
            if have_slot:
                GLOBAL_SLOTS.release()
            if wait_enabled:
                WAITING_SLOTS.release()


def main() -> None:
    global LEDGER, CLIENT_KEYS, CLIENT_RUN_SECONDS
    if TARGET and not re.fullmatch(r"(?:w[0-9A-Za-z]+:p[0-9A-Za-z]+|[a-z][a-z0-9_-]{0,31})", TARGET):
        sys.exit("HERDR_AGENT_TARGET must be an existing agent name or pane ID")
    if not SESSIONS or any(not SESSION_RE.fullmatch(s) for s in SESSIONS):
        sys.exit("Set HERDR_SESSIONS to one or more named Herdr sessions")
    if TARGET and SESSION not in SESSIONS:
        sys.exit("HERDR_SESSION must belong to HERDR_SESSIONS when using legacy /ag-ui")
    configured = [bool(TOKEN), bool(TOKEN_SHA256), bool(ROUTE_HASHES)]
    if sum(configured) != 1:
        sys.exit("Configure exactly one of OPENBOT_BRIDGE_TOKEN(_FILE), OPENBOT_BRIDGE_TOKEN_SHA256(_FILE) "
                 "or OPENBOT_BRIDGE_ROUTE_TOKENS_FILE")
    if TOKEN and len(TOKEN) < 24:
        sys.exit("Set OPENBOT_BRIDGE_TOKEN to a random secret of at least 24 characters")
    if TOKEN_SHA256 and not re.fullmatch(r"[0-9a-f]{64}", TOKEN_SHA256):
        sys.exit("OPENBOT_BRIDGE_TOKEN_SHA256(_FILE) must be a 64-character hex SHA-256")
    if any(session not in SESSIONS for session, _ in ROUTE_HASHES):
        sys.exit("OPENBOT_BRIDGE_ROUTE_TOKENS_FILE names a session that is not in HERDR_SESSIONS")
    try:
        check_bind_host(HOST)
    except ValueError as exc:
        sys.exit(str(exc))
    if os.environ.get("OPENBOT_BRIDGE_CLIENT_KEYS_FILE", "").strip():
        if client_keys is None:
            sys.exit("OPENBOT_BRIDGE_CLIENT_KEYS_FILE is set but client_keys.py is not installed next to bridge.py")
        try:
            CLIENT_KEYS = client_keys.from_env("herdr", client_keys.digests_of(
                tokens=[TOKEN], hashes=[TOKEN_SHA256, globals().get("DISCOVERY_SHA256", ""),
                                        *ROUTE_HASHES.values()]))
        except (OSError, ValueError) as exc:
            sys.exit(f"OPENBOT_BRIDGE_CLIENT_KEYS_FILE: {exc}")
        CLIENT_RUN_SECONDS = client_keys.run_seconds_or_default()
    if MACHINE and (SESSION or SOCKET_PATH):
        sys.exit("Use HERDR_MACHINE OR local HERDR_SESSION/SOCKET_PATH, not both")
    if (MACHINE or SOCKET_PATH) and len(SESSIONS) != 1:
        sys.exit("Multi-session routing requires local Herdr sessions (no machine/socket override)")
    for root in ALLOWED_ROOTS:
        if not Path(root).is_absolute() or not Path(root).is_dir():
            sys.exit("Every OPENBOT_BRIDGE_ALLOWED_ROOTS entry must be an existing absolute directory")
    if TIMEOUT_MS < 1000 or TIMEOUT_MS > 600000:
        sys.exit("OPENBOT_BRIDGE_TIMEOUT_MS must be between 1000 and 600000")
    if BUSY_WAIT_SECONDS < 0 or BUSY_WAIT_SECONDS > 3600:
        sys.exit("OPENBOT_BRIDGE_BUSY_WAIT_SECONDS must be between 0 and 3600")
    if RECOVERY_SECONDS < 0 or RECOVERY_SECONDS > 3600:
        sys.exit("OPENBOT_BRIDGE_RECOVERY_SECONDS must be between 0 and 3600")
    if not 0 <= ACTIVE_WAIT_SECONDS <= 86400:
        sys.exit("OPENBOT_BRIDGE_ACTIVE_WAIT_SECONDS must be between 0 and 86400")
    if BUSY_WAIT_SECONDS and not LEDGER_PATH:
        sys.exit("Enable a persistent OPENBOT_BRIDGE_LEDGER_PATH before enabling busy waiting")
    if LEDGER_PATH:
        os.umask(0o077)
        LEDGER = RequestLedger(LEDGER_PATH)
        LEDGER.trim_finished()
    if ARTIFACT_DIR:
        directory = Path(ARTIFACT_DIR)
        if not directory.is_absolute() or directory.is_symlink():
            sys.exit("OPENBOT_BRIDGE_ARTIFACT_DIR must be a non-symlink absolute directory")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(directory, 0o700)
    if ARTIFACT_MODE not in ("inline", "signed_url"):
        sys.exit("OPENBOT_BRIDGE_ARTIFACT_MODE must be inline or signed_url")
    origin = urlsplit(PUBLIC_ORIGIN)
    if PUBLIC_ORIGIN and (origin.scheme != "https" or not origin.hostname or
                          origin.username is not None or origin.password is not None or
                          origin.path not in ("", "/") or origin.query or origin.fragment):
        sys.exit("OPENBOT_BRIDGE_PUBLIC_ORIGIN must be an HTTPS origin without path/query")
    if ARTIFACT_TTL_SECONDS < 3600 or ARTIFACT_TTL_SECONDS > 90 * 86400:
        sys.exit("OPENBOT_BRIDGE_ARTIFACT_TTL_SECONDS must be between one hour and 90 days")
    if ARTIFACT_STORAGE_BYTES < MAX_FILE_SIZE:
        sys.exit("OPENBOT_BRIDGE_ARTIFACT_STORAGE_BYTES must allow at least one screenshot")
    # A 64-deep listen queue (5 by default): a burst of uploads queues instead of being refused.
    server = type("Server", (ThreadingHTTPServer,), {"request_queue_size": 64})((HOST, PORT), Handler)
    print(f"Bridge ready on http://{HOST}:{PORT}/agents | "
          f"sessions={','.join(SESSIONS)} | legacy_target={TARGET or 'disabled'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()

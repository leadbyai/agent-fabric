"""A Claude Code agent's reply to one gateway request, read from that agent's own session transcript.

The gateway's first choice is the reply the agent marked on its screen (OPENBOT_BEGIN/END). That can
fail even when the agent answered correctly:
- the screen read loses lines after the pane is resized (a client of another size attached);
- the agent used another request's marker, or none at all;
- a question was answered on the agent's screen mid-turn, and the reply came without markers.

Claude Code writes every turn to `<config dir>/projects/<cwd as a name>/<session id>.jsonl`. This
module finds exactly that file for the pane's own process, never by searching: the config dir comes
from the process's environment, and the session id from Claude Code's own `sessions/<pid>.json`
record (or the id Herdr reports for the pane). In that file it finds the person's entry carrying this
request's id (`[OpenBot pilot request <id>]`) and returns this request's marked reply from that turn, or,
with no marker pair, the turn's final text once the turn has ended (recorded as `transcript_unmarked`).
A turn has ended at a turn-end record or the next person's entry, or, once the gateway has seen the pane
settle idle after the submission, when the turn's last entry is the model's own end of turn. Background
work that later flips the pane back to working then cannot hold the request open.

Codex panes use another format and are not read here; the caller keeps its current behaviour.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

# The most of a transcript read from its end. A turn far larger than this is not looked for.
TAIL_BYTES = 16 * 1024 * 1024
# How far into a person's entry the request tag may start (after a client's short envelope).
PROMPT_HEAD = 300
# The same bound a marked reply has today (the screen read returns at most 200 lines), plus a byte cap.
MAX_REPLY_LINES = 200
MAX_REPLY_CHARS = 64 * 1024
CUT_NOTE = "\n\n(The rest of this reply is on the agent's own screen in Herdr.)"
MARKER_LINE = re.compile(r"^\s*OPENBOT_(?:BEGIN|END)_[A-Za-z0-9]+\s*$")
PROJECT_NAME = re.compile(r"[^A-Za-z0-9]")


class Unavailable(Exception):
    """The transcript cannot be found or read; the caller falls back to its current behaviour."""


def project_dir_name(cwd: str) -> str:
    """Claude Code's name for a working directory under `projects/`: every other character a dash."""
    return PROJECT_NAME.sub("-", cwd)


def _process_env(pid: int, proc: Path) -> dict[str, str]:
    try:
        raw = (proc / str(pid) / "environ").read_bytes()
    except OSError as exc:
        raise Unavailable("process environment unreadable") from exc
    env: dict[str, str] = {}
    for item in raw.split(b"\0"):
        name, _, value = item.partition(b"=")
        if name in (b"CLAUDE_CONFIG_DIR", b"HOME"):
            env[name.decode()] = value.decode("utf-8", "replace")
    return env


def claude_process(process_info: dict) -> tuple[int, str] | None:
    """(pid, cwd) of the pane's foreground Claude Code process, or None when it is not Claude."""
    for process in process_info.get("foreground_processes") or []:
        if not isinstance(process, dict):
            continue
        argv = process.get("argv") or []
        name = os.path.basename(str(argv[0] if argv else process.get("name") or ""))
        if name == "claude" and isinstance(process.get("pid"), int) and isinstance(process.get("cwd"), str):
            return process["pid"], process["cwd"]
    return None


def transcript_path(process_info: dict, herdr_session_id: str | None = None,
                    proc: Path = Path("/proc")) -> Path:
    """The pane's own transcript file. Raises Unavailable for a non-Claude pane or anything missing."""
    found = claude_process(process_info)
    if found is None:
        raise Unavailable("not a Claude Code pane")
    pid, cwd = found
    env = _process_env(pid, proc)
    config = env.get("CLAUDE_CONFIG_DIR") or (env["HOME"] + "/.claude" if env.get("HOME") else "")
    if not config or not os.path.isabs(config):
        raise Unavailable("no config dir")
    config_dir = Path(config)
    session_id = herdr_session_id
    record_cwd = cwd
    record = config_dir / "sessions" / f"{pid}.json"
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        if data.get("pid") == pid and isinstance(data.get("sessionId"), str):
            session_id = session_id or data["sessionId"]
            if data["sessionId"] != session_id:
                raise Unavailable("session ids disagree")
            if isinstance(data.get("cwd"), str):
                record_cwd = data["cwd"]
    except (OSError, ValueError):
        pass
    if not session_id or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", session_id):
        raise Unavailable("no session id")
    path = config_dir / "projects" / project_dir_name(record_cwd) / f"{session_id}.jsonl"
    if path.is_symlink() or not path.is_file():
        raise Unavailable("transcript missing")
    return path


def _entries(path: Path) -> list[dict]:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TAIL_BYTES))
            data = handle.read()
    except OSError as exc:
        raise Unavailable("transcript unreadable") from exc
    if size > TAIL_BYTES:
        data = data.split(b"\n", 1)[-1]  # a partial first line
    entries = []
    for line in data.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content
                         if isinstance(part, dict) and part.get("type") == "text")
    return ""


def _is_person(entry: dict) -> bool:
    """An entry that starts a turn: not a tool result, an image note, a side chain or a compaction summary.

    Claude Code may compact mid-turn: it writes a `system/compact_boundary` entry, then a `user` entry
    flagged `isCompactSummary`/`isVisibleInTranscriptOnly` holding the summary. That is not a person
    and does not end the turn; the boundary itself is neither text nor a turn end, so scans pass it."""
    if (entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain")
            or entry.get("isCompactSummary") or entry.get("isVisibleInTranscriptOnly")):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list) and content and all(
            isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
        return False
    return True


ANY_PAIR = re.compile(r"OPENBOT_BEGIN_([A-Za-z0-9]+)\s*(.*?)\s*OPENBOT_END_\1", flags=re.DOTALL)


def _clean(text: str, marker_id: str) -> str:
    """What the agent meant for the person: the inside of its marker pair when it wrote one.

    This request's pair first. Failing that, the inside of a pair with another id (the agent used a
    wrong one): text outside an agent's markers was never meant for the Bot and could be an internal
    note. With no pair at all, the whole final text."""
    pair = re.search(rf"OPENBOT_BEGIN_{re.escape(marker_id)}\s*(.*?)\s*OPENBOT_END_{re.escape(marker_id)}",
                     text, flags=re.DOTALL)
    if pair:
        text = pair.group(1)
    else:
        pairs = list(ANY_PAIR.finditer(text))
        if pairs:
            text = pairs[-1].group(2)
    return "\n".join(line for line in text.splitlines() if not MARKER_LINE.match(line)).strip()


def _turn(entries: list[dict], marker_id: str) -> dict | None:
    """The turn request `marker_id` began, or None when the request is not in the transcript.

    texts: the main chain's assistant texts in that turn, in order.
    ended: a turn-end record or the next person's entry follows the request.
    final: the turn's last main-chain assistant entry is text the model ended its turn with
           (stop_reason "end_turn"), so no tool call of this turn is still to come."""
    tag = f"[OpenBot pilot request {marker_id}]"
    # The request itself: the first person's entry that opens with this request's tag (the gateway
    # puts it on the prompt's first line; a client may wrap the prompt in a short envelope). A later
    # message that merely quotes the id is never taken for it. Nothing before it is ever read.
    start = None
    for index, entry in enumerate(entries):
        if _is_person(entry) and tag in _text((entry.get("message") or {}).get("content"))[:PROMPT_HEAD]:
            start = index
            break
    if start is None:
        return None
    # Only the turn this request began: it ends at the first turn-end record or the next person's
    # entry. A later turn (a background task finishing, say) is never taken for the reply.
    texts, ended, last = [], False, None
    for entry in entries[start + 1:]:
        if _is_person(entry) or (entry.get("type") == "system" and entry.get("subtype") == "turn_duration"):
            ended = True
            break
        if entry.get("type") == "assistant" and not entry.get("isSidechain"):
            last = entry
            said = _text((entry.get("message") or {}).get("content")).strip()
            if said:
                texts.append(said)
    message = (last or {}).get("message") or {}
    final = bool(last is not None and message.get("stop_reason") == "end_turn"
                 and _text(message.get("content")).strip())
    return {"texts": texts, "ended": ended, "final": final}


def reply_and_source(path: Path, marker_id: str, pane_idle: bool,
                     settled: bool = False) -> tuple[str, str] | None:
    """The agent's reply to request `marker_id` and where it came from, or None while there is none yet.

    The source is "transcript" when the reply is the inside of a marker pair and "transcript_unmarked"
    when the agent wrote no pair, so the turn's final text is taken as it stands.
    - This request's pair wins wherever it is in the turn (an agent may write it and then keep working).
    - Unmarked text is taken only when it is the final text of a turn that has ended: a turn-end record
      or the next person's entry follows it, or (with `settled`: the caller saw the pane idle on
      consecutive polls after the submission) the turn's last entry is the model's own end of turn
      (stop_reason "end_turn"), with no tool call after it. An idle pane alone is not enough: an
      unmarked text in a turn that may still be running could be about anything.
    None also when the turn has not ended: no turn-end record follows the request and the pane was not
    seen idle. Raises Unavailable when the file cannot be read."""
    turn = _turn(_entries(path), marker_id)
    if turn is None:
        return None
    texts, ended = turn["texts"], turn["ended"]
    finished = ended or (settled and turn["final"])
    if not (finished or pane_idle or settled) or not texts:
        return None
    own = re.compile(rf"OPENBOT_BEGIN_{re.escape(marker_id)}\s*(.*?)\s*OPENBOT_END_{re.escape(marker_id)}",
                     flags=re.DOTALL)
    own_text = next((text for text in reversed(texts) if own.search(text)), None)
    if own_text is not None:
        reply, source = _clean(own_text, marker_id), "transcript"
    elif ANY_PAIR.search(texts[-1]):
        reply, source = _clean(texts[-1], marker_id), "transcript"
    elif finished:
        reply, source = _clean(texts[-1], marker_id), "transcript_unmarked"
    else:
        return None
    if not reply:
        return None
    lines = reply.splitlines()
    if len(lines) > MAX_REPLY_LINES or len(reply) > MAX_REPLY_CHARS:
        reply = "\n".join(lines[:MAX_REPLY_LINES])[:MAX_REPLY_CHARS].rstrip() + CUT_NOTE
    return reply, source


def turn_running(path: Path, marker_id: str) -> bool | None:
    """Is request `marker_id`'s own turn still going on (foreground work the gateway must wait for)?

    True when the request is in the transcript, its turn has not ended and its last entry is not the
    model's end of turn (a tool call or its result is the latest thing, or nothing yet). False only
    when the turn ended or its final text is written; activity after that is not this request's turn
    (a background task, a monitor, a new message). None when the request is not in the transcript:
    unknown, which the caller treats as still running. Raises Unavailable when the file cannot be read."""
    turn = _turn(_entries(path), marker_id)
    if turn is None:
        return None
    return not turn["ended"] and not turn["final"]


# The result Claude Code writes for an MCP call that goes on in the background: the call is still open.
BACKGROUNDED = re.compile(r'\AMCP tool ".{0,300}?\bbackground\b', re.DOTALL)


@lru_cache(maxsize=256)
def _open_calls(path: Path, _stamp: tuple[int, int]) -> tuple[dict, ...]:
    """The tool calls in this transcript without a result, as {"id", "name", "input", "started", "moved",
    "current", "rewritten"}. Cached per file state (`_stamp`), since a dialog may stay open for long.

    started:   Claude Code recorded the call as sent ("call-started", written at once; the message with the
               call itself may follow only when the call ends).
    moved:     it goes on in the background.
    current:   it belongs to the turn that is going on. A call of an earlier turn was given up.
    rewritten: a hook has changed a call to this tool before. The input recorded is the model's own, and
               the hook's change is written only once the call has ended."""
    entries = _entries(path)
    turn = max((i for i, entry in enumerate(entries) if _is_person(entry)), default=0)
    calls: dict[str, dict] = {}
    done: set[str] = set()
    moved: set[str] = set()
    rewritten: set[str] = set()

    def seen(index: int, call_id: object, name: object, given: object, started: bool) -> None:
        call = calls.setdefault(str(call_id), {"id": str(call_id), "name": str(name), "input": given,
                                               "started": False, "current": index >= turn})
        call["started"] = call["started"] or started
        if call["input"] != given:
            call["input"] = None  # recorded in two ways: which one was sent is not known

    for index, entry in enumerate(entries):
        if entry.get("type") == "call-started":
            seen(index, entry.get("toolUseId"), entry.get("name"), entry.get("input"), True)
        hook = entry.get("attachment")
        if isinstance(hook, dict) and hook.get("hookEvent") == "PreToolUse" and "updatedInput" in str(hook):
            rewritten.add(str(hook.get("hookName")).partition(":")[2])
        content = (entry.get("message") or {}).get("content") if entry.get("type") in ("assistant", "user") else None
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if entry["type"] == "assistant" and part.get("type") == "tool_use":
                seen(index, part.get("id"), part.get("name"), part.get("input"), False)
            elif entry["type"] == "user" and part.get("type") == "tool_result":
                result = str(part.get("tool_use_id"))
                (moved if BACKGROUNDED.match(_text(part.get("content"))) else done).add(result)
    return tuple({**call, "moved": call["id"] in moved, "rewritten": call["name"] in rewritten}
                 for call in calls.values() if call["id"] not in done)


def asking_call(path: Path, server: str) -> tuple[dict | None, tuple[str, ...]]:
    """(call, sent): the tool call that MCP server `server`'s confirmation on the pane's screen is about,
    as {"id", "tool", "input"}, or None when that can't be told without doubt; and the ids of this turn's
    calls that were sent and have no result yet.

    A server asks while it handles a call, so the call is the only one that can be it when: exactly one
    call is open in this conversation, it is to that server, Claude Code recorded it as sent, and none of
    the session's helper agents (`<session id>/…/*.jsonl`) has a call to that server open. A call queued
    behind it was not sent yet, and Claude Code records it only when it is. The results of calls made
    together may be written only when the last one ends, so after the first of them there are two open
    calls and no telling. Raises Unavailable when a transcript cannot be read."""
    # Claude Code's name for a server in its tools' names; its own connectors have repeats joined.
    key = re.sub(r"[^A-Za-z0-9_-]", "_", server)
    if server.startswith("claude.ai "):
        key = re.sub(r"_+", "_", key).strip("_")
    prefix = f"mcp__{key}__"

    def open_calls(file: Path) -> tuple[dict, ...]:
        try:
            state = file.stat()
        except OSError as exc:
            raise Unavailable("transcript unreadable") from exc
        return _open_calls(file, (state.st_mtime_ns, state.st_size))

    live = [call for call in open_calls(path)
            if call["current"] or (call["moved"] and call["name"].startswith(prefix))]
    sent = tuple(call["id"] for call in live if call["started"])
    if (len(live) != 1 or live[0]["moved"] or live[0]["rewritten"] or not sent
            or not live[0]["name"].startswith(prefix)):
        return None, sent
    for helper in path.with_suffix("").rglob("*.jsonl"):
        if any(call["name"].startswith(prefix) for call in open_calls(helper)):
            return None, sent
    return {"id": live[0]["id"], "tool": live[0]["name"][len(prefix):], "input": live[0]["input"]}, sent


def reply_for(path: Path, marker_id: str, pane_idle: bool) -> str | None:
    """The reply text alone (see reply_and_source)."""
    found = reply_and_source(path, marker_id, pane_idle)
    return found[0] if found else None

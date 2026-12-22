"""How one request's round ended for a Hermes agent in a pane, read from that agent's own record (state.db).

The gateway reads an agent's answer from its screen. For a Hermes agent that can fail for good though the round is over:
- the finished answer never showed on the pane;
- the round failed (its model refused, say), and Hermes closed it with a line of its own, without the markers.
Either way the person waited for the whole recovery time and then read that the reply couldn't be fetched.

Hermes writes every round into `<its home>/state.db`. This module finds exactly that file for the pane's own process, never by
searching: the process's environment names its home (HERMES_HOME). In it, it looks for the person's message that BEGINS with
this request's id, which this gateway made up for this request alone, and only since the request was sent. Then:
- "answered": the round's last message is the agent's own, finished ("stop"), with no tool call to come. Its text is given back.
- "unmarked": the same, but without this request's markers, and it is certainly the answer to this one message: nobody wrote
  anything else into the round, nothing follows it, and Hermes noted no failure. What is left of a marker is taken off.
- "said-nothing": the same, but the agent PROVABLY had no words for the person: since its last tool call it wrote this request's
  marker pair with nothing in it, and nothing else, and in the whole round every marker belongs to an empty pair with one id at
  both ends.
- "incomplete": Hermes closed the round itself. That is told by Hermes's own mark on the row (display_kind = failed_turn), never
  by its words: an agent can write the same words, but not the mark. Whether anything was done can't be told, also when Hermes
  writes "not processed" and no tool stands in the round: when it lets Codex run the round, a command only gets a row once it
  has finished. One that was started and then cut off leaves none.
- None: still running, or it can't be told. The caller goes on as if there were no record.

Read only and brief: the file is opened with mode=ro, for a fraction of a second, and closed again. Hermes keeps it in WAL form,
where a reader never holds up the writer. Nothing of Hermes's own error text is ever returned: it can name an account.
"""
from __future__ import annotations

import os
import re
import sqlite3
import stat
import time
from pathlib import Path
from urllib.parse import quote

# How far into the person's message the request's id may start (after a client's short envelope).
PROMPT_HEAD = 300
# How many of the newest messages are looked at. A round that began before them isn't found.
NEWEST = 20_000
# How long one look may take in all, waiting for a lock included.
SECONDS = 0.5
# What the queries need. A record without one of these is from another version of Hermes: it isn't read at all.
COLUMNS = frozenset({"id", "session_id", "role", "content", "tool_calls", "timestamp", "finish_reason", "display_kind"})
CLOSED_BY_HERMES = "failed_turn"
# The switch: is a finished answer delivered when the agent forgot this request's markers? Off unless the gateway's settings say 1.
WITHOUT_MARKERS = os.environ.get("OPENBOT_BRIDGE_HERMES_WITHOUT_MARKERS", "0").strip() == "1"
# For that only: the oldest layout (schema_version) whose rows were checked for it. An older record is read as before.
LAYOUT = 35
# How Hermes's own closing lines begin. Its older versions wrote them without the mark.
CLOSING_LINES = ("Your request was not processed.", "This turn did not complete.", "An automated delivery was interrupted")
ANY_PAIR = re.compile(r"OPENBOT_BEGIN_(\w+)\s*(.*?)\s*OPENBOT_END_\1", flags=re.DOTALL)
# What can be left of the gateway's own lines in an answer: a marker, the id of the request, the placeholder between the markers.
REMNANT = re.compile(r"[`*]*(?:OPENBOT_(?:BEGIN|END)\w*|\[OpenBot pilot request\b[^\]\n]*\]?|<your response>)[`*]*", flags=re.IGNORECASE)

_known: dict[tuple, str | None] = {}  # a file, as it was: None, or what it lacks


class Unavailable(Exception):
    """There is no record to read here; the caller goes on as before. Its text is for the gateway's log."""


def home_of(process_info: dict, proc: Path = Path("/proc")) -> Path:
    """The home of the Hermes agent in this pane, from its own processes. Raises Unavailable for any other pane."""
    homes = set()
    for process in process_info.get("foreground_processes") or []:
        pid = process.get("pid") if isinstance(process, dict) else None
        if not isinstance(pid, int):
            continue
        try:
            environment = (proc / str(pid) / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        homes.update(item[len(b"HERMES_HOME="):] for item in environment if item.startswith(b"HERMES_HOME="))
    homes = {os.fsdecode(home) for home in homes if home}
    if len(homes) != 1:
        raise Unavailable("no Hermes home in the pane's processes" if not homes else "the pane's processes name different Hermes homes")
    home = Path(homes.pop())
    if not home.is_absolute():
        raise Unavailable("the Hermes home isn't an absolute path")
    return home


def _open(home: Path) -> sqlite3.Connection:
    path = home / "state.db"
    try:
        found = os.lstat(path)
    except OSError as exc:
        raise Unavailable("no state.db") from exc
    if not stat.S_ISREG(found.st_mode) or found.st_uid != os.geteuid():
        raise Unavailable("state.db isn't this user's own file")
    db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=SECONDS / 2, isolation_level=None)
    try:
        # One look at a time that runs away is stopped, whatever it waits for or scans.
        until = time.monotonic() + SECONDS
        db.set_progress_handler(lambda: time.monotonic() > until, 2_000)
        db.execute("PRAGMA query_only = 1")
        version = (str(path), found.st_dev, found.st_ino, db.execute("PRAGMA schema_version").fetchone()[0])
        if version not in _known:
            has = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
            _known[version] = ", ".join(sorted(COLUMNS - has)) or None
        if _known[version]:
            raise Unavailable(f"state.db has another layout, without: {_known[version]}")
        return db
    except BaseException:
        db.close()
        raise


def _round(db: sqlite3.Connection, marker_id: str, since: float) -> tuple[list[sqlite3.Row], bool]:
    """(the messages of the round this request began, the person's own first; is that a round of its own, and the last one).

    Empty when the request isn't there (yet)."""
    db.row_factory = sqlite3.Row
    # This gateway puts its own id in front of the person's words, so it is the FIRST one in the message. One that somebody
    # quoted stands behind it. The OLDEST such message counts: when Hermes compresses a conversation in the middle of a round, it
    # writes copies behind it, not in their old order. A copy can stand right in front of the answer to an earlier request.
    tag ="[OpenBot pilot request "
    asked = db.execute(
        "SELECT id, session_id FROM messages WHERE id > (SELECT max(id) FROM messages) - ? AND role = 'user' AND timestamp >= ?"
        " AND display_kind IS NULL AND instr(substr(content, 1, ?), ?) > 0 AND instr(content, ?) = instr(content, ?) ORDER BY id LIMIT 1",
        (NEWEST, since, PROMPT_HEAD, f"{tag}{marker_id}]", f"{tag}{marker_id}]", tag)).fetchone()
    if asked is None:
        return [], False
    # A message that Hermes "redirected" into a running round follows a piece of that round, not the end of one.
    before = db.execute("SELECT role, finish_reason, display_kind FROM messages WHERE session_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
                        (asked["session_id"], asked["id"])).fetchone()
    own = before is None or before["role"] == "assistant" and (before["finish_reason"] == "stop" or before["display_kind"] == CLOSED_BY_HERMES)
    rows = []
    for row in db.execute(
            # What a tool gave back can be very large, and nobody here reads it. Of its calls only whether there are any.
            "SELECT role, CASE WHEN role <> 'tool' THEN content END AS content, tool_calls IS NOT NULL AND tool_calls <> '' AS tool_calls,"
            " finish_reason, display_kind FROM messages WHERE session_id = ? AND id >= ?"
            " ORDER BY id LIMIT 5000", (asked["session_id"], asked["id"])):
        # The next message of a person begins another round. (One typed into a running round mostly has a mark of its own. One that
        # Hermes "redirected" into it has none: this round then ends here without an answer, and nothing is said about it.)
        if rows and row["role"] == "user" and row["display_kind"] is None:
            return rows, False
        rows.append(row)
    return rows, own and len(rows) < 5000


def _layout(db: sqlite3.Connection) -> int:
    try:
        return int(db.execute("SELECT max(version) FROM schema_version").fetchone()[0])
    except (sqlite3.Error, TypeError, ValueError):
        return 0


def _without_markers(rows: list[sqlite3.Row]) -> str:
    """The words of the answer that ended this round, though the agent forgot the markers; "" when that isn't certain.

    Certain is: exactly one message of a person in the round, no closing row and no closing line of Hermes's. (That the answer is
    the agent's own and finished, that the round is this request's own and that nothing follows it, has been looked at before.)
    As with Claude Code, a pair with another id gives its inside: what stands outside was never meant for the person."""
    text = str(rows[-1]["content"] or "").strip()
    if any(row["role"] == "user" or row["display_kind"] == CLOSED_BY_HERMES for row in rows[1:]) or text.startswith(CLOSING_LINES):
        return ""
    if any(row["role"] == "assistant" and _words_at_a_marker(str(row["content"] or "")) for row in rows[1:-1]):
        return ""  # there were words for the person before the last tool call: they mustn't be passed over in silence
    pairs = ANY_PAIR.findall(text)
    lines = [(line, REMNANT.sub("", line)) for line in (pairs[-1][1] if pairs else text).splitlines()]
    return "\n".join(line if rest == line else rest.strip() for line, rest in lines if rest == line or rest.strip()).strip()


def _words_at_a_marker(text: str) -> bool:
    """Only an empty pair with one id at both ends has none. Words at any other marker, small letters too, were for the person."""
    return bool(re.search("openbot_(?:begin|end)", re.sub(r"OPENBOT_BEGIN_(\w+)\s*OPENBOT_END_\1(?!\w)", "", text), re.IGNORECASE))


def _said_nothing(rows: list[sqlite3.Row], marker_id: str) -> bool:
    own = re.compile(rf"OPENBOT_BEGIN_{re.escape(marker_id)}\s*OPENBOT_END_{re.escape(marker_id)}(?!\w)")
    said, last = [], []  # the agent's texts in the whole round, and since its last tool call
    for row in rows[1:]:
        if row["role"] == "assistant":
            said.append(str(row["content"] or ""))
            last.append(said[-1])
        if row["role"] == "tool" or row["tool_calls"]:
            last = []
    return any(own.search(text) for text in last) and not own.sub("", "\n".join(last)).strip() and not any(map(_words_at_a_marker, said))


def ending(home: Path, marker_id: str, since: float) -> tuple[str, str] | None:
    """("answered", its text), ("unmarked", its words), ("said-nothing", "") or ("incomplete", ""); None while it can't be told.

    `since`: when the request was sent, as time.time(). Raises Unavailable when there is no record to read."""
    try:
        db = _open(home)
        try:
            db.execute("BEGIN")  # one state of the record for both questions
            rows, by_itself = _round(db, marker_id, since - 5)
            known_rows = _layout(db) >= LAYOUT
        finally:
            db.close()
    except sqlite3.Error as exc:
        # Hermes is just tidying up its files, or the look took too long: there will be another one.
        raise Unavailable(f"state.db couldn't be read just now ({type(exc).__name__})") from exc
    if len(rows) < 2:
        return None
    last = rows[-1]
    if last["role"] != "assistant":
        return None
    if last["display_kind"] == CLOSED_BY_HERMES:
        return "incomplete", ""
    # "stop" is only on the model's own finished answers: what Hermes writes there itself, for an error say, has no finish_reason.
    if last["display_kind"] is None and not last["tool_calls"] and last["finish_reason"] == "stop":
        if _said_nothing(rows, marker_id):
            return "said-nothing", ""
        text = str(last["content"] or "")
        own = any(marker == marker_id for marker, _ in ANY_PAIR.findall(text))
        words = _without_markers(rows) if not own and by_itself and known_rows else ""
        return ("unmarked", words) if words else ("answered", text)
    return None

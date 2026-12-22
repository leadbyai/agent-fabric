#!/usr/bin/env python3
"""An agent on an installed Herdr gateway may answer with files and no words (README.md).

Usage: python3 -I files_without_words_patch.py <dir holding bridge.py> [--check | --undo]

Exact-text edits to bridge.py, on the eight forms in ops/safe-patch. It goes last: after the pending update, and on the two
gateways that get it, after ops/browser-first. Only known files, whole or not at all, a real copy of the old one beside it.
Exit 0: done, undone or already patched. 1: refused, nothing changed. 2: usage. 3: see ops/safe-patch. Restarts nothing.
"""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "safe-patch"))
import safe_patch
from safe_patch import Refused

NOTHING_OLD = '''def extract_reply(transcript: str, marker_id: str) -> str:
'''
NOTHING_NEW = '''def said_nothing(path: Path, marker_id: str) -> bool:
    """Does the agent's own transcript PROVE that it ended this request's turn without a word for the person?

    The turn has ended, and since its last tool call the agent wrote this request's marker pair with nothing in it and nothing
    else. In the whole turn every marker belongs to an empty pair with one id at both ends: words at one were for the person.
    Anything less is no proof: the transcript may be a moment late, and no words may be lost without an error."""
    own = re.compile(rf"OPENBOT_BEGIN_{re.escape(marker_id)}\\s*OPENBOT_END_{re.escape(marker_id)}(?!\\w)")
    empty = re.compile(r"OPENBOT_BEGIN_(\\w+)\\s*OPENBOT_END_\\1(?!\\w)")
    begun = ended = False
    said: list[str] = []  # in the whole turn
    last: list[str] = []  # since its last tool call
    for entry in transcript_reply._entries(path):
        message = entry.get("message") or {}
        content = message.get("content")
        if transcript_reply._is_person(entry):
            if begun:
                ended = True
                break
            begun = f"[OpenBot pilot request {marker_id}]" in transcript_reply._text(content)[:transcript_reply.PROMPT_HEAD]
        elif begun and entry.get("type") == "system" and entry.get("subtype") == "turn_duration":
            ended = True
            break
        elif begun and entry.get("type") == "assistant" and not entry.get("isSidechain"):
            ended = message.get("stop_reason") == "end_turn"
            for part in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
                if part.get("type") == "tool_use":
                    last = []
                elif part.get("type") == "text":
                    said.append(part.get("text", ""))
                    last.append(part.get("text", ""))
    return (ended and any(own.search(text) for text in last) and not own.sub("", "\\n".join(last)).strip()
            and not any(re.search("openbot_(?:begin|end)", empty.sub("", text), re.IGNORECASE) for text in said))


''' + NOTHING_OLD
AWAIT_OLD = '''                    reply, self.reply_source = fallback
                    return reply
'''
AWAIT_NEW = AWAIT_OLD + '''                if self.only_files(session, pane_id, marker_id, session_id):
                    self.log_message("reply without words, with files pilot=%s", marker_id)
                    self.reply_source = "transcript"
                    return ""
'''
FILES_OLD = '''    def prompt_with_liveness(self, session: str, pane_id: str, prompt: str,
'''
FILES_NEW = '''    def only_files(self, session: str, pane_id: str, marker_id: str, herdr_session_id: str | None) -> bool:
        """Is the agent's whole answer the files it left? Only with proof from its own transcript that it said nothing."""
        if not TRANSCRIPT_FALLBACK or MACHINE or not self.left_files():
            return False
        try:
            output = command("pane", "process-info", "--pane", pane_id, session=session)
            info = json.loads(output).get("result", {}).get("process_info", {})
            path = transcript_reply.transcript_path(info if isinstance(info, dict) else {}, herdr_session_id)
            return said_nothing(path, marker_id)
        except (transcript_reply.Unavailable, RuntimeError, ValueError, OSError, AttributeError, TypeError,
                subprocess.TimeoutExpired):
            return False  # what can't be read is no proof

    def left_files(self) -> bool:
        """Is there a file for this caller in the reply folder of the request being answered? What can never be sent doesn't
        count: a folder, a link, an empty file, and what the gateway skips anyway. A client key only gets pictures."""
        outbox = getattr(self, "reply_outbox", None)
        outbox = outbox() if callable(outbox) else outbox
        if not outbox or Path(outbox).is_symlink():
            return False
        only_pictures = getattr(self, "client", None) is not None
        try:
            with os.scandir(outbox) as entries:
                for entry in entries:
                    if (entry.name in agent_files.RESERVED or entry.name.startswith(".") or entry.name.endswith(".tmp")
                            or (only_pictures and Path(entry.name).suffix.lower() not in OUTBOUND_IMAGE_EXTENSIONS)):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode) and info.st_size > 0 and info.st_nlink == 1:
                        return True
        except OSError:
            pass
        return False

''' + FILES_OLD
RUN_OLD = '''            response = self.prompt_with_liveness(session, pane_id, prompt, marker_id)
'''
RUN_NEW = '''            self.reply_outbox = outbox
''' + RUN_OLD
# Only where an answered question's own reply is read (original_reply): that request's folder, not this one's. It is looked
# for only when that reply is empty.
ORIGINAL_OLD = '''        self.outbox_origin = where
'''
ORIGINAL_NEW = ORIGINAL_OLD + '''        self.reply_outbox = lambda: existing_outbox(origin["marker"], where["workdir"], dynamic=where["dynamic"]) if where else None
'''
# Only where send_reply also carries send_file calls: elsewhere files become text, so a reply is never empty.
SEND_OLD = '''                   response: str, files: list | None = None) -> None:
        self.send_event({"type": "TEXT_MESSAGE_START", "messageId": msg_id,
                         "role": "assistant"})
        self.send_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": msg_id,
                         "delta": response})
        self.send_event({"type": "TEXT_MESSAGE_END", "messageId": msg_id})
'''
SEND_NEW = '''                   response: str, files: list | None = None) -> None:
        if response or not files:  # files without words: no text message at all, an empty one may be refused
            self.send_event({"type": "TEXT_MESSAGE_START", "messageId": msg_id,
                             "role": "assistant"})
            self.send_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": msg_id,
                             "delta": response})
            self.send_event({"type": "TEXT_MESSAGE_END", "messageId": msg_id})
'''
# (what it is, old, new, the text that says this gateway has that part; None: every one has)
EDITS = [("said_nothing", NOTHING_OLD, NOTHING_NEW, None),
         ("await_reply", AWAIT_OLD, AWAIT_NEW, None),
         ("left_files", FILES_OLD, FILES_NEW, None),
         ("the run's folder", RUN_OLD, RUN_NEW, None),
         ("original_reply", ORIGINAL_OLD, ORIGINAL_NEW, "    def original_reply("),
         ("send_reply", SEND_OLD, SEND_NEW, "agent_files.send_file_events(")]


def make(name: str, old: bytes | None) -> bytes:
    text = old.decode()
    for what, before, after, part in EDITS:
        if part is not None and part not in text:
            continue
        if text.count(before) != 1:
            raise Refused(f"bridge.py {what}: its text was found {text.count(before)} times, not once")
        text = text.replace(before, after)
    return text.encode()


if __name__ == "__main__":
    sys.exit(safe_patch.main(sys.argv, "files-without-words", make, __doc__))

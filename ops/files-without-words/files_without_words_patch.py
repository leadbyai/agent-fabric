#!/usr/bin/env python3
"""Exact-text patch for an installed Herdr gateway: an agent may answer with files and no words.

An agent that puts a file in its reply folder and writes nothing between its markers gave the person an error, and the
file was lost: extract_reply() refuses an empty reply before anyone looks at the folder (README.md). With this patch such
a turn ends normally, with the files. Nothing else changes: any reply with words, a turn with neither words nor files,
and a reply that can't be matched to its request go exactly the way they did.

Usage: files_without_words_patch.py <dir holding bridge.py> [--check]
Exit 0: patched, or patched already. Exit 1: not the code this was made for; nothing written. --check never writes.
Restarts nothing.
"""
import hashlib
import sys
from pathlib import Path

EXTRACT_OLD = '''def extract_reply(transcript: str, marker_id: str) -> str:
'''
EXTRACT_NEW = '''class EmptyReply(RuntimeError):
    """The agent closed its marker pair with nothing in it. Its answer may be the files it left."""


def extract_reply(transcript: str, marker_id: str) -> str:
'''
EMPTY_OLD = '''    if (not text or text == "<your response>" or
'''
EMPTY_NEW = '''    # Only an empty pair that is surely the agent's own: the prompt's stands before it, or isn't on this screen.
    if not text and (len(parts) > 1 or f"[OpenBot pilot request {marker_id}]" not in transcript):
        raise EmptyReply("Agent reply could not be safely extracted; inspect Herdr")
    if (not text or text == "<your response>" or
'''
AWAIT_OLD = '''                    reply, self.reply_source = fallback
                    return reply
'''
AWAIT_NEW = AWAIT_OLD + '''                if isinstance(exc, EmptyReply) and state in ("idle", "done") and self.left_files():
                    self.log_message("reply without words, with files pilot=%s", marker_id)
                    return ""
'''
FILES_OLD = '''    def prompt_with_liveness(self, session: str, pane_id: str, prompt: str,
'''
FILES_NEW = '''    def left_files(self) -> bool:
        """Is there a file for this caller in the reply folder of the request being answered? The same files count as
        when they are collected afterwards; a client key only gets pictures."""
        outbox = getattr(self, "reply_outbox", None)
        try:
            outbox = outbox() if callable(outbox) else outbox
            names = os.listdir(outbox) if outbox else []
        except OSError:
            return False
        only_pictures = getattr(self, "client", None) is not None
        return any(name not in agent_files.RESERVED and not name.startswith(".") and not name.endswith(".tmp")
                   and (not only_pictures or Path(name).suffix.lower() in OUTBOUND_IMAGE_EXTENSIONS) for name in names)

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
EDITS = [("extract_reply", EXTRACT_OLD, EXTRACT_NEW, None),
         ("the empty reply", EMPTY_OLD, EMPTY_NEW, None),
         ("await_reply", AWAIT_OLD, AWAIT_NEW, None),
         ("left_files", FILES_OLD, FILES_NEW, None),
         ("the run's folder", RUN_OLD, RUN_NEW, None),
         ("original_reply", ORIGINAL_OLD, ORIGINAL_NEW, "    def original_reply("),
         ("send_reply", SEND_OLD, SEND_NEW, "agent_files.send_file_events(")]
MARK = "class EmptyReply(RuntimeError):"


def patched(text: str) -> str:
    for what, old, new, part in EDITS:
        if part is not None and part not in text:
            continue
        if text.count(old) != 1:
            raise ValueError(f"{what}: its text was found {text.count(old)} times, not once")
        text = text.replace(old, new)
    return text


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    path, check = Path(argv[1]) / "bridge.py", "--check" in argv[2:]
    try:
        old = path.read_text(encoding="utf-8")
        if MARK in old:
            if all(new in old for _, _, new, part in EDITS if part is None or part in old):
                print("already patched")
                return 0
            raise ValueError("it has only some of these changes")
        new = patched(old)
        compile(new, str(path), "exec")
    except (OSError, ValueError, SyntaxError) as exc:
        print(f"refused: {exc}")
        return 1
    before, after = (hashlib.sha256(text.encode()).hexdigest() for text in (old, new))
    if not check:
        path.write_text(new, encoding="utf-8")
    print(f"ok bridge.py {before} -> {after}{' (check only)' if check else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

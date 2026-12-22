#!/usr/bin/env python3
"""An installed Herdr gateway also reads a Hermes agent's own record, when its pane shows no reply (README.md).

Usage: python3 -I hermes_record_patch.py <dir holding bridge.py> [--check | --undo]

  bridge.py          exact-text edits: where a reply couldn't be read from the pane of a Hermes agent, its record is asked.
  hermes_record.py   added: it finds that record and reads it, and nothing else.

It goes after ops/files-without-words, on the eight forms that one leaves. Only known files, whole or not at all, a real copy of
the old one beside it (ops/safe-patch). Exit 0: done, undone or already patched. 1: refused, nothing changed. 2: usage.
Restarts nothing.
"""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "safe-patch"))
import safe_patch
from safe_patch import Refused

IMPORT_OLD = "import transcript_reply\n"
IMPORT_NEW = "import hermes_record\n" + IMPORT_OLD

# Behind the look into Claude Code's transcript, and before the end of the waiting time is looked at.
ASK_OLD = '''                    self.reply_source = "transcript"
                    return ""
'''
ASK_NEW = ASK_OLD + '''                # Not while the pane is at work: Hermes can send its agent on after an answer that looks finished.
                recorded = self.recorded_reply(session, pane_id, marker_id, initial_agent) if state in ("idle", "done") else None
                if recorded is not None:
                    reply, self.reply_source = recorded
                    return reply
'''

METHOD_OLD = '''    def only_files(self, session: str, pane_id: str, marker_id: str, herdr_session_id: str | None) -> bool:
'''
METHOD_NEW = '''    def recorded_reply(self, session: str, pane_id: str, marker_id: str, known: dict) -> tuple[str, str] | None:
        """(reply, source) from a Hermes agent's own record, when its pane doesn't show it. None while it can't be told.
        The reply is empty when its whole answer is the files it left.

        Raises the run's error when Hermes closed the round itself: no reply will come. Only in the gateway's words, since
        Hermes's own can name an account."""
        if not TRANSCRIPT_FALLBACK or MACHINE or not is_hermes_pane(known, session, pane_id):
            return None
        sent_at, request_key = self.submitted_request
        try:
            output = command("pane", "process-info", "--pane", pane_id, session=session)
            info = json.loads(output).get("result", {}).get("process_info", {})
            home = hermes_record.home_of(info if isinstance(info, dict) else {})
            how, text = hermes_record.ending(home, marker_id, sent_at) or (None, "")
        except (hermes_record.Unavailable, RuntimeError, ValueError, OSError, AttributeError, TypeError,
                subprocess.TimeoutExpired) as exc:
            reason = str(exc) if isinstance(exc, hermes_record.Unavailable) else type(exc).__name__
            if getattr(self, "_record_reason", None) != reason:
                self._record_reason = reason
                self.log_message("Hermes record unavailable pilot=%s reason=%s", marker_id, reason)
            return None
        check = f"No duplicate prompt will be sent; check /requests/{request_key or '-'}."
        if how == "not-processed":
            raise RuntimeError(f"Hermes did not process this request, nothing was done. {check}")
        if how == "incomplete":
            raise RuntimeError(f"Hermes run did not complete (TurnIncomplete). {check}")
        if how == "said-nothing" and self.left_files():
            self.log_message("reply without words, with files pilot=%s", marker_id)
            return "", "transcript"
        reply, source = text, "transcript_unmarked"
        if how == "unmarked" and hermes_record.WITHOUT_MARKERS:
            # Only when it is still the last word at the next look: then the round has ended with it.
            seen, self._unmarked = getattr(self, "_unmarked", None), (marker_id, text)
            if seen != self._unmarked:
                return None
        elif how == "answered":
            try:
                reply, source = extract_reply(text, marker_id), "transcript"
            except RuntimeError:
                return None  # nothing between its markers, or it can't be told: as before
        else:
            return None
        self.log_message("reply from the Hermes record pilot=%s", marker_id)
        lines = reply.splitlines()
        if len(lines) > transcript_reply.MAX_REPLY_LINES or len(reply) > transcript_reply.MAX_REPLY_CHARS:
            reply = ("\\n".join(lines[:transcript_reply.MAX_REPLY_LINES])[:transcript_reply.MAX_REPLY_CHARS].rstrip()
                     + transcript_reply.CUT_NOTE)
        return reply, source

''' + METHOD_OLD

RUN_OLD = '''            self.reply_outbox = outbox
'''
RUN_NEW = RUN_OLD + '''            self.submitted_request = (time.time(), request_key)
'''

EDITS = (("the import", IMPORT_OLD, IMPORT_NEW), ("await_reply", ASK_OLD, ASK_NEW), ("recorded_reply", METHOD_OLD, METHOD_NEW),
         ("the run", RUN_OLD, RUN_NEW))


def make(name: str, old: bytes | None) -> bytes:
    if name != "bridge.py":
        return (HERE / name).read_bytes()
    text = old.decode()
    for what, before, after in EDITS:
        if text.count(before) != 1:
            raise Refused(f"bridge.py {what}: its text was found {text.count(before)} times, not once")
        text = text.replace(before, after)
    return text.encode()


if __name__ == "__main__":
    sys.exit(safe_patch.main(sys.argv, "hermes-record", make, __doc__))

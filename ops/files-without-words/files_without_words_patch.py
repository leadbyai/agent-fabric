#!/usr/bin/env python3
"""Exact patch for an installed Herdr gateway: an agent may answer with files and no words (README.md).

Usage: files_without_words_patch.py <dir holding bridge.py> [--check | --undo]

  (nothing)  patches bridge.py. Keeps the old one first, beside it: bridge.py.before-files-without-words.<start of its hash>
  --check    says what would be done and writes nothing
  --undo     puts the old one back, if bridge.py is still exactly as this patch left it

It knows the forms in KNOWN and touches nothing else: the whole file's hash must match, before and after. Every file is
written completely under another name, read back, and only then put in place, so bridge.py is always the old one or the new
one, whole, also when the disk is full or the run is cut off. It restarts nothing.
Exit 0: done, or nothing to do. Exit 1: refused or failed, and bridge.py is as it was. Exit 2: wrong options, nothing done.
"""
import hashlib
import os
import stat
import sys
import tempfile
from pathlib import Path

# The two versions of transcript_reply.py on the installed lines. The new code reads the transcript with its functions.
T1 = "7f53fcdcde9be851f8b0e4f21f7118a7212d343c015d335c38fd62abc559c0bc"
T2 = "9f7ea290346a95097a47103a639535ba1f52ebd91211dc2063ef9c3e257bc9dd"
# bridge.py before: (after, the transcript_reply.py beside it, which line this is)
KNOWN = {
    "ccfd41ee2127be7ca3938114a619966ae44e0a44d7169057da9c10cb2869edc8":
        ("b55674783e8cdb94765f516cd1ad5c9994f4c4535e1450addd73b0e10d6f29f7", T1, "c6bbd1d, installed"),
    "515a2259e6701c04afdb75d413c077e689a94a78d6317f8e2cad5fbf212e5168":
        ("d90f82683016941c38a40f15de4516924e659822559eeab7c3acc7875c5698ae", T1, "c6bbd1d, pending (#144, #145)"),
    "33ac12193d1264a17dc3b4ce99a17ba36d55093d8c17213e4a437507eb7ed5ee":
        ("10b028d860dc410a5afee731dd48af02931e1da7e9666305f6b07292761f1484", T2, "0bc49eaa, installed"),
    "1be80f9163d5fcb49bc4cb59337bc44c80468f190cd861be72de5adfd3b18cdc":
        ("16866d79101c47806802ecec0551287f03219ecf6c4f8c6348d0d5ee786a5cbd", T2, "0bc49eaa, pending (#142, #146)"),
    "4a9cef3544789c3f4b9667f737701f7e15d7af5f405c30db1c5a4e26c037e7f2":
        ("3f5c3aabf1f55b35b85a655d00cbd626681a3810f2ff45cf1bc15c1651f1c6c1", T1, "f54c942, installed"),
    "32acb57e4d08596c6149f8038796957ed0baa3f532b689b589796e10a2801823":
        ("52bef1e1424b273c058e43ab842fe32c5c0f68c021dbf2ff33ac67837381b5d0", T1, "f54c942, pending (#141, #147)"),
    "9b340e160d9a08e388bac6302819258e6292d9b2802d015e95824528790e9ff2":
        ("39001704d952672d21a74f3a27063cf1bba644bd0e16993b9da3d90e7ffd7099", T1, "4d13534, installed"),
    "ef752d020a1dd5d117fedaca1404125226e0aa1e4e928e739ea4f44f7be37dd4":
        ("5c55994dc2ebd96a8725618f544d2be799b8cc49aaa0b2cb92d592accc8582b0", T1, "4d13534, pending (browser first)"),
    "7bde442c85b1e1891c247d806fde45a3858f87327f89a387c071340c20e811f5":
        ("9d7ce3204b0689ca35f5d5623fa7c5b307cf6f0369ccddd2cb88b6bd27c61e55", T2, "20a4409, installed"),
    "b1a9d345a05f84225ead2ef3d0289e5742afdeb563c6503bec79fa346e89f3a4":
        ("a4c03b5410bc9d47e46d15fb5405db4de6987e53911daa43f10f0ab081529622", T2, "20a4409, pending (browser first)"),
}

NOTHING_OLD = '''def extract_reply(transcript: str, marker_id: str) -> str:
'''
NOTHING_NEW = '''def said_nothing(path: Path, marker_id: str) -> bool:
    """Does the agent's own transcript PROVE that it ended this request's turn without a word for the person?

    The turn has ended, and since its last tool call the agent wrote this request's marker pair with nothing in it and nothing
    else; no other pair of this request has words in it. Anything less is no proof: the transcript may be a moment late, and
    words beside an empty pair must not be lost without an error."""
    pair = re.compile(rf"OPENBOT_BEGIN_{re.escape(marker_id)}\\s*(.*?)\\s*OPENBOT_END_{re.escape(marker_id)}", flags=re.DOTALL)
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
    return (ended and any(pair.search(text) for text in last) and not pair.sub("", "\\n".join(last)).strip()
            and not any(inner.strip() for text in said for inner in pair.findall(text)))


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


class Refused(Exception):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def patched(text: str) -> str:
    for what, old, new, part in EDITS:
        if part is not None and part not in text:
            continue
        if text.count(old) != 1:
            raise Refused(f"{what}: its text was found {text.count(old)} times, not once")
        text = text.replace(old, new)
    return text


def put(path: Path, data: bytes, like: os.stat_result, instead_of: str | None) -> None:
    """All of `data` at `path`, or no change at all. `instead_of`: the hash of what stands there; None when nothing may."""
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".new", dir=path.parent)
    new = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            mine = os.fstat(fd)
            if (mine.st_uid, mine.st_gid) != (like.st_uid, like.st_gid):
                os.fchown(fd, like.st_uid, like.st_gid)
            os.fchmod(fd, stat.S_IMODE(like.st_mode))
            os.fsync(fd)
        if new.read_bytes() != data:
            raise OSError(f"{path.name} could not be written whole")
        if instead_of is None:
            os.link(new, path)                                      # fails when something stands there by now
        else:
            if sha(path.read_bytes()) != instead_of:
                raise Refused(f"{path.name} was changed by someone else meanwhile")
            os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def kept(path: Path, before: str) -> Path:
    return path.with_name(f"{path.name}.before-files-without-words.{before[:12]}")


def patch(path: Path, check: bool) -> str:
    old = path.read_bytes()
    before = sha(old)
    if before in {after for after, _, _ in KNOWN.values()}:
        return "already patched"
    if before not in KNOWN:
        raise Refused(f"this isn't a bridge.py the patch was made for: {before}")
    after, transcript, line = KNOWN[before]
    if sha((path.parent / "transcript_reply.py").read_bytes()) != transcript:
        raise Refused("transcript_reply.py beside it isn't the one this was made for")
    new = patched(old.decode("utf-8")).encode("utf-8")
    compile(new, str(path), "exec")
    if sha(new) != after:
        raise Refused(f"the result would be {sha(new)}, not {after}")
    said = f"bridge.py {before} -> {after} ({line})"
    if check:
        return f"ok {said} (check only, nothing written)"
    like, backup = path.stat(), kept(path, before)
    if not os.path.lexists(backup):
        put(backup, old, like, None)
    elif backup.is_symlink() or sha(backup.read_bytes()) != before:
        raise Refused(f"{backup.name} is there already and isn't this bridge.py")
    put(path, new, like, before)
    return f"ok {said}, the old one is {backup.name}"


def undo(path: Path) -> str:
    now = sha(path.read_bytes())
    if now in KNOWN:
        return "not patched, nothing to undo"
    before = next((b for b, (after, _, _) in KNOWN.items() if after == now), None)
    if before is None:
        raise Refused(f"bridge.py isn't as this patch left it: {now}")
    backup = kept(path, before)
    if backup.is_symlink() or not backup.is_file() or sha(backup.read_bytes()) != before:
        raise Refused(f"{backup.name} is missing or isn't the old bridge.py")
    put(path, backup.read_bytes(), path.stat(), now)
    return f"ok undone, bridge.py {now} -> {before}"


def main(argv: list[str]) -> int:
    places, options = [a for a in argv[1:] if not a.startswith("-")], [a for a in argv[1:] if a.startswith("-")]
    if len(places) != 1 or options not in ([], ["--check"], ["--undo"]):
        print(__doc__)
        return 2
    path = Path(places[0]) / "bridge.py"
    try:
        if path.is_symlink() or not path.is_file():
            raise Refused(f"{path} isn't a file")
        print(undo(path) if options == ["--undo"] else patch(path, options == ["--check"]))
        return 0
    except (Refused, OSError, ValueError, SyntaxError) as exc:
        print(f"refused, bridge.py is as it was: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

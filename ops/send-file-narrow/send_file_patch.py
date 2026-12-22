"""Files back through OpenBot's send_file tool, as a narrow patch to an INSTALLED Hermes adapter.

Usage: python3 -I send_file_patch.py <adapter dir> [--check]

The live Hermes adapters run older snapshots than the base branch heads (hermes.7 plus the in-place
25 MiB and first-turn strip patches), and the heads also carry client keys (#83-#99), which need their
own go. This applies ONLY the reviewed send_file change (#54 on the 7b8deb6 line, #57 on the 579840c
line, with the prompt-by-mode follow-ups #59/#60/#65) to what is installed:

  agent_files.py    replaced whole by the reviewed file (sha256 f4b7b27f..., identical on both lines),
                    only when the installed one is a known hermes.7 copy (with or without #53).
  hermes_bridge.py  exact-text edits: answer OpenBot's send_file continuation here; on a server that
                    offers send_file, hand reply-folder files back as send_file tool calls; otherwise
                    the 1.0.x file route, unchanged.
  bridge.py         MAX_BODY 64 -> 192 MiB (1.2+ replays each sent file's base64 in later turns).

Dual mode: on OpenBot 1.0.2 (no send_file in the run's tools) every code path is the old one.
Not included: the over-limit "too many files" chat answer and body-read hardening (#59/#64-#78);
a body over 192 MiB still gets a 413 as today.

Exact-text edits only; refuses (exit 1, nothing written) if any anchor is missing or appears twice.
--check prints what it would do and writes nothing.
"""
import hashlib
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
NEW_AGENT_FILES = HERE / "agent_files.send_file.py"
NEW_AGENT_FILES_SHA = "f4b7b27f676a83f96f77474041e1cfe1463ad594f1336c906ac6a8d3e308b557"
KNOWN_AGENT_FILES = {
    "7bae59ccf8cda103858cf5ecca37583855997f6c86a163730e7bcf8fdef5d6ed": "hermes.7 + #53 pictures",
    "c7439ebce0dcd3632bb7839cadaa729536d3b3f170b95bc1df532d837208c80d": "hermes.7",
}

REPLY_FILES_PROMPT = '''def reply_files_prompt(outbox: Path, *, send_file: bool = False) -> str:
    """Tells the agent how to hand the person a file. Only this folder is read; paths in the reply are not.
    The limits depend on the server: OpenBot 1.2+ (send_file) takes 4 pictures and 4 other files, 8 MB
    each and 24 MB per reply; 1.0.x takes 4 files of 25 MB each. On a send_file server this folder is
    also where pictures and screenshots go (the media_root folder is not offered there)."""
    limits = ("up to 4 pictures and 4 other files, 8 MB each and 24 MB in all" if send_file
              else "up to 4 files of 25 MB each")
    # Pictures and screenshots are mentioned only on a send_file server: on 1.0.x a profile with media_root
    # has its own screenshot folder and instruction, and two would confuse the agent.
    kinds = ("Word, PDF, spreadsheet, audio, pictures and screenshots too, anything they should see or download"
             if send_file else "Word, PDF, spreadsheet, audio, anything they should download")
    return (
        f"\\n\\nGiving the person a file ({kinds}): save a copy directly in {outbox.as_posix()}/ before you finish. "
        f"Every file there is attached to your reply, {limits}. The person may be on a phone and "
        "cannot reach this server, so never answer with a server path or a MEDIA: line instead."
    )
'''

CONTINUATION_METHOD = '''
    def answer_send_file_continuation(self, body: dict, results: list[dict]) -> None:
        """OpenBot's run after our send_file calls carries only their results. It is answered here:
        no ledger row, no session, nothing submitted to Hermes. Text only when a file was refused."""
        thread_id = str(body.get("threadId") or uuid.uuid4())
        run_id = str(body.get("runId") or uuid.uuid4())
        self.log_message("send_file continuation answered here: files=%d refused=%d", len(results),
                         sum(1 for result in results if result.get("ok") is not True))
        self.start_stream(thread_id, run_id)
        text = agent_files.continuation_text(results)
        if text:
            self.send_reply(str(uuid.uuid4()), thread_id, run_id, text)
        else:
            self.send_event({"type": "RUN_FINISHED", "threadId": thread_id, "runId": run_id})
'''


class Refused(Exception):
    pass


def once(text: str, old: str, new: str, what: str) -> str:
    count = text.count(old)
    if count != 1:
        raise Refused(f"{what}: anchor found {count} times")
    return text.replace(old, new, 1)


def patch_hermes_bridge(s: str) -> tuple[str, dict]:
    if "send_file_continuation" in s or "use_send_file" in s:
        raise Refused("hermes_bridge.py already has send_file")
    info = {}
    # 1. OpenBot's continuation after our send_file calls is answered here, never parsed as a turn.
    s = once(s,
             "        try:\n            body = json.loads(self.read_request_body())\n"
             "            text, attachments = bridge.parse_user_message(body)\n",
             "        continuation = None\n"
             "        try:\n            body = json.loads(self.read_request_body())\n"
             "            # OpenBot's own bookkeeping after our send_file calls: answered here, never sent to Hermes.\n"
             "            continuation = agent_files.send_file_continuation(body)\n"
             "            if continuation is None:\n"
             "                text, attachments = bridge.parse_user_message(body)\n",
             "parse_user_message try block")
    start = s.index("            continuation = agent_files.send_file_continuation(body)\n")
    bad = '            self.json_response(400, {"error": str(exc)})\n            return\n'
    at = s.find(bad, start)
    next_method = s.find("\n    def ", start)
    if at < 0 or 0 <= next_method < at:
        raise Refused("400 answer after the try block not found")
    at += len(bad)
    s = s[:at] + ("        if continuation is not None:\n"
                  "            self.answer_send_file_continuation(body, continuation)\n"
                  "            return\n") + s[at:]
    # 2. The reply folder exists on a send_file server even without the 1.0.x files URL.
    match = re.search(r"\n        (reply_box|outbox) = None\n"
                      r"        if self\.config\.get\(\"files_url\"\) and isinstance\(assertion, str\) and assertion:\n", s)
    if not match or len(re.findall(r'if self\.config\.get\("files_url"\) and isinstance\(assertion, str\) and assertion:', s)) != 1:
        raise Refused("files_url condition")
    box = match.group(1)
    info["reply folder"] = box
    s = s.replace(match.group(0),
                  f"\n        {box} = None\n"
                  "        # OpenBot 1.2+ offers send_file: files go back as tool calls. Otherwise the 1.0.x file route.\n"
                  "        use_send_file = agent_files.offers_send_file(body)\n"
                  "        outgoing: list[agent_files.Outgoing] = []\n"
                  "        if use_send_file or (self.config.get(\"files_url\") and isinstance(assertion, str) and assertion):\n", 1)
    # 3. The prompt says the limits of the mode in use.
    s = once(s, f"prompt += reply_files_prompt({box})\n",
             f"prompt += reply_files_prompt({box}, send_file=use_send_file)\n", "reply_files_prompt call")
    func = re.search(r"def reply_files_prompt\(outbox: Path\) -> str:\n(?:    .*\n|\n)*?    \)\n", s)
    if not func or s.count("def reply_files_prompt(") != 1:
        raise Refused("reply_files_prompt function")
    s = s.replace(func.group(0), REPLY_FILES_PROMPT, 1)
    # 4. finish(): on a send_file server the folder's files become send_file calls, not uploads.
    s = once(s,
             f"        def finish(reply: str) -> str:\n            if {box} is None:\n                return reply\n",
             f"        def finish(reply: str) -> str:\n            if {box} is None:\n                return reply\n"
             "            if use_send_file:\n"
             "                try:\n"
             "                    reply, files = agent_files.collect_for_send_file(\n"
             f"                        reply, {box}, log=lambda line: self.log_message(\"%s request=%s\", line, key[:12]))\n"
             "                except (OSError, RuntimeError, ValueError) as exc:\n"
             "                    self.log_message(\"Reply files failed: %s\", type(exc).__name__)\n"
             "                    return reply.rstrip() + \"\\n\\nNot attached: the files could not be read.\"\n"
             "                outgoing.extend(files)\n"
             "                return reply\n",
             "finish()")
    # 5. 579840c line: the media_root screenshot folder is not offered on a send_file server.
    media = "                    if media_root:\n"
    info["media_root"] = s.count(media)
    if s.count(media) > 1:
        raise Refused("media_root anchor found more than once")
    if s.count(media) == 1:
        s = s.replace(media,
                      "                    # On a send_file server the reply folder takes pictures too: one folder, one way back, so\n"
                      "                    # a picture is never inlined as a data URI nor sent twice.\n"
                      "                    if media_root and not use_send_file:\n", 1)
    # 6. The ledger copy names the files; the files go out as send_file calls before RUN_FINISHED.
    s = once(s,
             "        self.ledger.finish(key, reply)\n"
             "        emit({\"type\": \"RUN_FINISHED\", \"threadId\": thread_id, \"runId\": run_id})\n",
             "        # A replay of this run (a retry after a dropped connection) gets the text only, so the ledger's copy\n"
             "        # says which files went with it.\n"
             "        self.ledger.finish(key, reply + agent_files.replay_note([item.name for item in outgoing]))\n"
             "        # The files, as OpenBot's send_file calls, before the run ends (OpenBot runs the tool).\n"
             "        for event in agent_files.send_file_events(outgoing, lambda: str(uuid.uuid4())):\n"
             "            emit(event)\n"
             "        emit({\"type\": \"RUN_FINISHED\", \"threadId\": thread_id, \"runId\": run_id})\n",
             "ledger finish")
    # 7. The continuation answer, as the last method of HermesHandler.
    classes = [m.start() for m in re.finditer(r"^class \w+", s, re.M)]
    handler = s.find("\nclass HermesHandler(bridge.Handler):")
    main = s.find("\n\ndef main() -> None:")
    if handler < 0 or main < 0 or any(handler + 1 < c < main for c in classes):
        raise Refused("HermesHandler is not the last class before main()")
    s = s[:main].rstrip("\n") + "\n" + CONTINUATION_METHOD + s[main:]
    if not re.search(r"^import uuid$", s, re.M):
        raise Refused("hermes_bridge.py does not import uuid")
    return s, info


def patch_bridge(s: str) -> str:
    if "MAX_BODY = 192 * 1024 * 1024" in s:
        raise Refused("bridge.py already has the 192 MiB body")
    s = once(s, "MAX_BODY = 64 * 1024 * 1024\n",
             "# OpenBot 1.2+ replays each send_file call's arguments (the file's base64) in every later turn of a\n"
             "# conversation, so a turn's body grows with the files sent before it (24 MB per reply at most).\n"
             "MAX_BODY = 192 * 1024 * 1024\n", "MAX_BODY")
    if s.count("Request exceeds the 64 MiB AG-UI limit") != 2:
        raise Refused("64 MiB limit messages")
    s = s.replace("Request exceeds the 64 MiB AG-UI limit", "Request exceeds the 192 MiB AG-UI limit")
    for need in ("def start_stream(self", "def send_reply(self", "def send_event(self"):
        if need not in s:
            raise Refused(f"bridge.py lacks {need}")
    return s


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    d = pathlib.Path(sys.argv[1])
    check = "--check" in sys.argv[2:]
    new_af = NEW_AGENT_FILES.read_bytes()
    if sha(new_af) != NEW_AGENT_FILES_SHA:
        print("refused: the bundled agent_files.send_file.py is not the reviewed file")
        return 1
    try:
        af = (d / "agent_files.py").read_bytes()
        if sha(af) == NEW_AGENT_FILES_SHA:
            raise Refused("agent_files.py already has send_file")
        if sha(af) not in KNOWN_AGENT_FILES:
            raise Refused(f"agent_files.py is not a known hermes.7 copy ({sha(af)[:8]})")
        hb_old = (d / "hermes_bridge.py").read_text()
        b_old = (d / "bridge.py").read_text()
        hb, info = patch_hermes_bridge(hb_old)
        b = patch_bridge(b_old)
        compile(hb, "hermes_bridge.py", "exec")
        compile(b, "bridge.py", "exec")
        compile(new_af, "agent_files.py", "exec")
    except (Refused, OSError, SyntaxError) as exc:
        print(f"refused: {exc}")
        return 1
    print(f"ok agent_files={sha(af)[:8]}({KNOWN_AGENT_FILES[sha(af)]})->{NEW_AGENT_FILES_SHA[:8]} "
          f"hermes_bridge={sha(hb_old.encode())[:8]}->{sha(hb.encode())[:8]} "
          f"bridge={sha(b_old.encode())[:8]}->{sha(b.encode())[:8]} "
          f"reply_folder={info['reply folder']} media_root_sites={info['media_root']}"
          + (" (check only)" if check else ""))
    if not check:
        (d / "agent_files.py").write_bytes(new_af)
        (d / "hermes_bridge.py").write_text(hb)
        (d / "bridge.py").write_text(b)
    return 0


if __name__ == "__main__":
    sys.exit(main())

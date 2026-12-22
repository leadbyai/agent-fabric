"""Files the companion keeps for a person, as a narrow patch to an INSTALLED Hermes adapter.

Usage: python3 -I kept_files_patch.py <adapter dir> [--check]

OpenBot 1.3.x refuses a zip, audio or video file at any size, and anything over 8 MB. The companion in
front of it keeps such a file, and the person's message carries a link (/api/lbai/bigfiles/<id>/<name>).
This applies the reviewed change (kept_files.py; line code #139 and #140) to what is installed, AFTER the
send_file narrow patch (ops/send-file-narrow):

  kept_files.py     added (the reviewed file, sha256 pinned below). Before Hermes gets the turn, the adapter
                    fetches each linked file through the companion's file route with the run OpenBot signed
                    and the credential OpenBot presented; the companion answers only in the run's own
                    conversation. The file is saved under the profile home like any attached file (programs
                    refused); one it can't have is named in the prompt with the reason.
  hermes_bridge.py  exact-text edits: import kept_files; the fetch before the person's files are saved; the
                    reply-folder prompt says 25 MB a file and 32 MB a reply.
  agent_files.py    replaced whole by agent_files.kept.py (send_file 25 MB a file, 32 MB a reply; was 8 and
                    24), only when the installed one is the send_file narrow patch's file.

The file route is OPENBOT_KEPT_FILES_URL (.../api/agent-fabric/files), or next to the adapter's OpenBot
file route (OPENBOT_FILES_URL, .../api/agent-fabric/attachments). Without either, nothing is fetched.
No-op on OpenBot 1.0.2 (no kept-file links).

Exact-text edits only; refuses (exit 1, nothing written) if any anchor is missing or appears twice, or a
file is not the expected one. Run again on a patched adapter: "already patched", exit 0, nothing written.
--check prints what it would do and writes nothing.
"""
import hashlib
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
KEPT_FILES = HERE / "kept_files.py"
KEPT_FILES_SHA = "3e7bdc819385f9b029eacf9359e86a6ec00a7e76014abe4e78534975c5978dae"
NEW_AGENT_FILES = HERE / "agent_files.kept.py"
NEW_AGENT_FILES_SHA = "0bd7a54e8f4661e0d3c7b05b81652d04495902efe9d82e6481b76145a38dcc5e"
# agent_files.py as the send_file narrow patch leaves it (ops/send-file-narrow/agent_files.send_file.py).
SEND_FILE_AGENT_FILES_SHA = "f4b7b27f676a83f96f77474041e1cfe1463ad594f1336c906ac6a8d3e308b557"

IMPORT_OLD = "import agent_files\n"
IMPORT_NEW = "import agent_files\nimport kept_files\n"
def fetch_code(add: str) -> str:
    """The fetch, for the list the adapter saves; `add` puts one fetched file on it."""
    return f"""        # Files the LeadByAI companion keeps for the person (OpenBot 1.3.x refuses them), linked in the
        # message: fetched for this run, in its own conversation only (kept_files.py), then saved like
        # any attached file. Programs are refused as above.
        kept, kept_notes = kept_files.fetch_linked(
            text, body.get("forwardedProps"), self.headers.get("Authorization", ""),
            kept_files.files_route(self.config.get("files_url")),
            room=bridge.MAX_FILES - len(attachments),
            used=sum(len(item[2]) for item in attachments), log=self.log_message)
        for item in kept:
            if is_program_bytes(item[2]):
                kept_notes.append(f"{{item[0]}}: programs can't be sent to an agent")
            else:
                {add}
"""


def hook(saved: str) -> tuple[tuple[str, str], ...]:
    """The fetch before the person's files are saved, as exact-text edits. `saved` names the list the adapter
    saves: `attachments` on the 7b8deb6 line and the installed hermes.7 copies, `files` on the 579840c line
    (pictures apart), `file_parts` on the installed form that admits pictures natively and saves the rest
    inside the turn itself. There the fetch stays where the other lines have it, before the stream starts;
    only the note is added where the prompt is made. A fetched picture is saved as a file: the person sent it
    as a link, and it is past the size Hermes takes as an image."""
    if saved == "file_parts":
        run = '        forwarded = body.get("forwardedProps")\n        assertion = forwarded.get("openbotRun")'
        made = "                    prompt = text{}\n                    if file_parts:\n"
        return ((run, fetch_code("file_parts.append(item)") + run),
                (made.format(""), made.format(" + kept_files.note_text(kept_notes)")))
    old = f"        prompt = text\n        if {saved}:\n"
    add = ("attachments = list(attachments) + [item]" if saved == "attachments" else "files.append(item)")
    return ((old, f"        prompt = text\n{fetch_code(add)}        prompt += kept_files.note_text(kept_notes)\n"
                  f"        if {saved}:\n"),)


FORMS = ("attachments", "files", "file_parts")
# How the installed forms save a person's files: their own save_files(), or the bridge's function directly.
SAVES = ("def save_files(", "saved = bridge.stage_attachments(\n                            file_parts, ")


PROMPT_EDITS = (
    ("""    The limits depend on the server: OpenBot 1.2+ (send_file) takes 4 pictures and 4 other files, 8 MB
    each and 24 MB per reply; 1.0.x takes 4 files of 25 MB each.""",
     """    The limits depend on the server: OpenBot 1.2+ (send_file) takes 4 pictures and 4 other files, 25 MB
    each and 32 MB per reply (the LeadByAI companion keeps what 1.3.x refuses); 1.0.x takes 4 files of 25 MB each."""),
    ('limits = ("up to 4 pictures and 4 other files, 8 MB each and 24 MB in all" if send_file',
     'limits = ("up to 4 pictures and 4 other files, 25 MB each and 32 MB in all" if send_file'),
)


class Refused(Exception):
    pass


def once(text: str, old: str, new: str, what: str) -> str:
    count = text.count(old)
    if count != 1:
        raise Refused(f"{what}: anchor found {count} times")
    return text.replace(old, new, 1)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def patch_hermes_bridge(s: str) -> str:
    for need in ("def is_program_bytes(", "bridge.MAX_FILES", "def answer_send_file_continuation("):
        if need not in s:
            raise Refused(f"hermes_bridge.py: {need} missing (send_file narrow patch not applied?)")
    if sum(save in s for save in SAVES) != 1:
        raise Refused("hermes_bridge.py: it saves the person's files in no known way")
    s = once(s, IMPORT_OLD, IMPORT_NEW, "hermes_bridge.py import")
    # The last edit of each form is the one that tells the forms apart.
    variants = [v for v in FORMS if s.count(hook(v)[-1][0]) == 1]
    if len(variants) != 1:
        raise Refused("hermes_bridge.py kept-file fetch: anchor found 0 times or in more than one form")
    for old, new in hook(variants[0]):
        s = once(s, old, new, "hermes_bridge.py kept-file fetch")
    for old, new in PROMPT_EDITS:
        s = once(s, old, new, "hermes_bridge.py reply-folder limits")
    return s


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    d = pathlib.Path(sys.argv[1])
    check = "--check" in sys.argv[2:]
    kept = KEPT_FILES.read_bytes()
    new_af = NEW_AGENT_FILES.read_bytes()
    if sha(kept) != KEPT_FILES_SHA or sha(new_af) != NEW_AGENT_FILES_SHA:
        print("refused: the bundled kept_files.py or agent_files.kept.py is not the reviewed file")
        return 1
    try:
        af = (d / "agent_files.py").read_bytes()
        hb_old = (d / "hermes_bridge.py").read_text()
        present = (d / "kept_files.py").read_bytes() if (d / "kept_files.py").exists() else None
        hooked = any(all(new in hb_old for _, new in hook(v)) for v in FORMS)
        if sha(af) == NEW_AGENT_FILES_SHA and hooked and IMPORT_NEW in hb_old and present == kept:
            print("already patched")
            return 0
        if sha(af) != SEND_FILE_AGENT_FILES_SHA:
            raise Refused(f"agent_files.py is not the send_file narrow patch's file ({sha(af)[:8]}); apply send_file first")
        if present is not None:
            raise Refused("kept_files.py is already there but this adapter is not patched")
        hb = patch_hermes_bridge(hb_old)
        compile(hb, "hermes_bridge.py", "exec")
        compile(new_af, "agent_files.py", "exec")
        compile(kept, "kept_files.py", "exec")
    except (Refused, OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"refused: {exc}")
        return 1
    print(f"ok agent_files={sha(af)[:8]}->{NEW_AGENT_FILES_SHA[:8]} "
          f"hermes_bridge={sha(hb_old.encode())[:8]}->{sha(hb.encode())[:8]} kept_files=+{KEPT_FILES_SHA[:8]}"
          + (" (check only)" if check else ""))
    if not check:
        (d / "kept_files.py").write_bytes(kept)
        (d / "agent_files.py").write_bytes(new_af)
        (d / "hermes_bridge.py").write_text(hb)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Tests for send_file_patch.py's edits, on the hermes.7 snapshots in this repository's history and on the installed forms.

What the tool does with files, known hashes, a full disk and --undo: ops/safe-patch/test_safe_patch.py.
Run from the repository root (needs the git history):  python3 -I ops/send-file-narrow/test_send_file_patch.py
"""
import difflib
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE.parent / "safe-patch")]
import installed_forms as forms
import safe_patch
import send_file_patch

FILES = ("agent_files.py", "hermes_bridge.py", "bridge.py")
# (installed snapshot, the reviewed send_file code on that line)
LINES = {
    "7b8deb6 line, hermes.7": ("cbfbd11", "576eb07"),
    "7b8deb6 line, hermes.7 + #53": ("791ad1a", "576eb07"),
    "579840c line, hermes.7": ("1158a0b", "5b906ef"),
}


def show(commit: str, name: str) -> str:
    return forms.show(commit, name).decode()


def changed(a: str, b: str) -> list[str]:
    return [line for line in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0)
            if line[:1] in "+-" and not line.startswith(("+++", "---")) and line[1:].strip()]


class SendFilePatchTests(unittest.TestCase):
    def reviewed_code(self, old: dict[str, str], reviewed: str, also: tuple[str, ...] = ()) -> None:
        new = {n: send_file_patch.make(n, old[n].encode()).decode() for n in FILES}
        self.assertEqual(new["agent_files.py"], show(reviewed, "agent_files.py"))
        # hermes_bridge.py equals the reviewed send_file code except the over-limit answer, which
        # this patch leaves out (a 413 as today), and #65's prompt wording on the 7b8deb6 line.
        allowed = ("too_many_files_reply", "Answered in the chat", "request_too_large",
                   "kinds", "media_root folder is not offered", "Pictures and screenshots are mentioned",
                   "has its own screenshot folder", "if send_file else", "Giving the person a file",
                   "they should see or download", "each and 24 MB per reply", *also)
        for line in changed(show(reviewed, "hermes_bridge.py"), new["hermes_bridge.py"]):
            self.assertTrue(any(a in line for a in allowed), f"unexpected difference: {line}")
        self.assertIn("MAX_BODY = 192 * 1024 * 1024", new["bridge.py"])

    def test_applies_to_each_line_and_matches_the_reviewed_code(self):
        for label, (installed, reviewed) in LINES.items():
            with self.subTest(label):
                self.reviewed_code({n: show(installed, n) for n in FILES}, reviewed)

    def test_the_installed_adapters_get_the_reviewed_code_too(self):
        for line, reviewed in (("7b8deb6", "576eb07"), ("579840c", "5b906ef")):
            with self.subTest(line):             # their only other difference: the 25 MiB of #117, in one line
                self.reviewed_code({n: forms.installed(line)[n].decode() for n in FILES}, reviewed, ('FILE_LIMITS = {"max_count"',))

    def test_a_second_time_is_refused(self):
        new = {n: send_file_patch.make(n, show("1158a0b", n).encode()) for n in FILES}
        for n in ("hermes_bridge.py", "bridge.py"):
            with self.assertRaisesRegex(safe_patch.Refused, "already has"):
                send_file_patch.make(n, new[n])

    def test_unknown_agent_files_is_refused_and_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = forms.put(pathlib.Path(tmp), forms.installed("7b8deb6"))
            self.assertEqual(forms.tool("strip", d).returncode, 0)
            (d / "agent_files.py").write_text((d / "agent_files.py").read_text() + "\n# local edit\n")
            before = {p.name: p.read_bytes() for p in d.iterdir()}
            result = forms.tool("send-file", d)
            self.assertEqual(result.returncode, 1)
            self.assertIn("not a version this was made for: agent_files.py", result.stdout)
            self.assertEqual({p.name: p.read_bytes() for p in d.iterdir()}, before)

    def test_a_missing_anchor_refuses(self):
        text = show("1158a0b", "hermes_bridge.py").replace("        self.ledger.finish(key, reply)\n", "        self.ledger.finish(key, reply)  # moved\n")
        with self.assertRaisesRegex(safe_patch.Refused, "ledger finish"):
            send_file_patch.make("hermes_bridge.py", text.encode())


if __name__ == "__main__":
    unittest.main()

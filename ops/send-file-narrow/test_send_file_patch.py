"""Tests for send_file_patch.py, on the hermes.7 snapshots in this repository's history.

Run from the repository root (needs the git history):  python3 -I ops/send-file-narrow/test_send_file_patch.py
"""
import difflib
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = HERE / "send_file_patch.py"
FILES = ("agent_files.py", "hermes_bridge.py", "bridge.py", "request_ledger.py")
# (installed snapshot, the reviewed send_file code on that line)
LINES = {
    "7b8deb6 line, hermes.7": ("cbfbd11", "576eb07"),
    "7b8deb6 line, hermes.7 + #53": ("791ad1a", "576eb07"),
    "579840c line, hermes.7": ("1158a0b", "5b906ef"),
}


def show(commit: str, name: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{name}"], check=True,
                          capture_output=True, text=True).stdout


def run(directory: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(PATCH), str(directory), *extra],
                          capture_output=True, text=True, timeout=60)


def changed(a: str, b: str) -> list[str]:
    return [line for line in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0)
            if line[:1] in "+-" and not line.startswith(("+++", "---")) and line[1:].strip()]


class SendFilePatchTests(unittest.TestCase):
    def snapshot(self, commit: str) -> pathlib.Path:
        tmp = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in FILES:
            (tmp / name).write_text(show(commit, name))
        return tmp

    def test_applies_to_each_line_and_matches_the_reviewed_code(self):
        for label, (installed, reviewed) in LINES.items():
            with self.subTest(label):
                d = self.snapshot(installed)
                before = {n: (d / n).read_bytes() for n in FILES}
                check = run(d, "--check")
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
                self.assertEqual({n: (d / n).read_bytes() for n in FILES}, before, "--check wrote files")
                self.assertEqual(run(d).returncode, 0)
                self.assertEqual((d / "agent_files.py").read_text(), show(reviewed, "agent_files.py"))
                # hermes_bridge.py equals the reviewed send_file code except the over-limit answer, which
                # this patch leaves out (a 413 as today), and #65's prompt wording on the 7b8deb6 line.
                diff = changed(show(reviewed, "hermes_bridge.py"), (d / "hermes_bridge.py").read_text())
                allowed = ("too_many_files_reply", "Answered in the chat", "request_too_large",
                           "kinds", "media_root folder is not offered", "Pictures and screenshots are mentioned",
                           "has its own screenshot folder", "if send_file else", "Giving the person a file",
                           "they should see or download", "each and 24 MB per reply")
                for line in diff:
                    self.assertTrue(any(a in line for a in allowed), f"unexpected difference: {line}")
                self.assertIn("MAX_BODY = 192 * 1024 * 1024", (d / "bridge.py").read_text())
                self.assertEqual((d / "request_ledger.py").read_bytes(), before["request_ledger.py"])
                again = run(d, "--check")
                self.assertEqual(again.returncode, 1)
                self.assertIn("already", again.stdout)

    def test_unknown_agent_files_is_refused_and_nothing_is_written(self):
        d = self.snapshot("cbfbd11")
        (d / "agent_files.py").write_text((d / "agent_files.py").read_text() + "\n# local edit\n")
        before = {n: (d / n).read_bytes() for n in FILES}
        result = run(d)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a known hermes.7 copy", result.stdout)
        self.assertEqual({n: (d / n).read_bytes() for n in FILES}, before)

    def test_a_missing_anchor_refuses_and_nothing_is_written(self):
        d = self.snapshot("1158a0b")
        text = (d / "hermes_bridge.py").read_text().replace("        self.ledger.finish(key, reply)\n",
                                                             "        self.ledger.finish(key, reply)  # moved\n")
        (d / "hermes_bridge.py").write_text(text)
        before = {n: (d / n).read_bytes() for n in FILES}
        result = run(d)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ledger finish", result.stdout)
        self.assertEqual({n: (d / n).read_bytes() for n in FILES}, before)

    def test_a_tampered_bundled_file_is_refused(self):
        tmp = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "send_file_patch.py").write_text(PATCH.read_text())
        (tmp / "agent_files.send_file.py").write_text((HERE / "agent_files.send_file.py").read_text() + "#\n")
        d = self.snapshot("cbfbd11")
        result = subprocess.run([sys.executable, "-I", str(tmp / "send_file_patch.py"), str(d)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not the reviewed file", result.stdout)


if __name__ == "__main__":
    unittest.main()

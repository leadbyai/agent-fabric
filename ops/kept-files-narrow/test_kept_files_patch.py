"""Tests for kept_files_patch.py, on the hermes.7 snapshots in this repository's history, after the send_file
narrow patch (the order it is installed in).

Run from the repository root (needs the git history):  python3 -I ops/kept-files-narrow/test_kept_files_patch.py
"""
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = HERE / "kept_files_patch.py"
SEND_FILE_PATCH = ROOT / "ops" / "send-file-narrow" / "send_file_patch.py"
FILES = ("agent_files.py", "hermes_bridge.py", "bridge.py", "request_ledger.py")
SNAPSHOTS = {"7b8deb6 line, hermes.7": "cbfbd11", "7b8deb6 line, hermes.7 + #53": "791ad1a", "579840c line, hermes.7": "1158a0b"}


def show(commit: str, name: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{name}"], check=True,
                          capture_output=True, text=True).stdout


def run(script: pathlib.Path, directory: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script), str(directory), *extra],
                          capture_output=True, text=True, timeout=60)


class KeptFilesPatchTests(unittest.TestCase):
    def snapshot(self, commit: str, send_file: bool = True) -> pathlib.Path:
        tmp = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in FILES:
            (tmp / name).write_text(show(commit, name))
        if send_file:
            self.assertEqual(run(SEND_FILE_PATCH, tmp).returncode, 0)
        return tmp

    def test_applies_after_send_file_on_each_line_and_runs_again_as_a_no_op(self):
        for label, commit in SNAPSHOTS.items():
            with self.subTest(label):
                d = self.snapshot(commit)
                before = {n: (d / n).read_bytes() for n in FILES}
                check = run(PATCH, d, "--check")
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
                self.assertEqual({n: (d / n).read_bytes() for n in FILES}, before, "--check wrote files")
                self.assertFalse((d / "kept_files.py").exists())
                done = run(PATCH, d)
                self.assertEqual(done.returncode, 0, done.stdout)
                self.assertEqual((d / "kept_files.py").read_bytes(), (HERE / "kept_files.py").read_bytes())
                self.assertEqual((d / "agent_files.py").read_bytes(), (HERE / "agent_files.kept.py").read_bytes())
                hb = (d / "hermes_bridge.py").read_text()
                self.assertEqual(hb.count("kept_files.fetch_linked("), 1)
                self.assertIn("import kept_files\n", hb)
                self.assertIn("25 MB each and 32 MB in all", hb)
                self.assertNotIn("8 MB each and 24 MB in all", hb)
                compile(hb, "hermes_bridge.py", "exec")
                again = run(PATCH, d)
                self.assertEqual((again.returncode, again.stdout.strip()), (0, "already patched"))
                self.assertEqual((d / "hermes_bridge.py").read_text(), hb)

    def test_the_raised_caps_are_the_only_change_to_agent_files(self):
        import difflib
        old = (ROOT / "ops" / "send-file-narrow" / "agent_files.send_file.py").read_text().splitlines()
        new = (HERE / "agent_files.kept.py").read_text().splitlines()
        changed = [line[1:] for line in difflib.unified_diff(old, new, lineterm="", n=0)
                   if line[:1] == "+" and not line.startswith("+++")]
        self.assertTrue(all(("25" in line or "32" in line or "companion" in line or "1.3.x" in line or "video" in line
                             or "BIG_FILES" in line or line.startswith("#")) for line in changed), changed)
        self.assertIn("SEND_FILE_MAX_BYTES = 25 * 1024 * 1024", new)
        self.assertIn("SEND_FILE_MAX_TOTAL = 32 * 1024 * 1024", new)

    def test_refuses_without_send_file_and_writes_nothing(self):
        d = self.snapshot("1158a0b", send_file=False)
        before = {n: (d / n).read_bytes() for n in FILES}
        result = run(PATCH, d)
        self.assertEqual(result.returncode, 1)
        self.assertIn("apply send_file first", result.stdout)
        self.assertEqual({n: (d / n).read_bytes() for n in FILES}, before)
        self.assertFalse((d / "kept_files.py").exists())

    def test_refuses_a_changed_anchor_and_a_foreign_kept_files(self):
        d = self.snapshot("1158a0b")
        hb = (d / "hermes_bridge.py").read_text()
        (d / "hermes_bridge.py").write_text(hb.replace("        prompt = text\n", "        prompt = text  # changed\n", 1))
        result = run(PATCH, d)
        self.assertEqual(result.returncode, 1)
        self.assertIn("anchor found 0 times", result.stdout)
        (d / "hermes_bridge.py").write_text(hb)
        (d / "kept_files.py").write_text("# something else\n")
        result = run(PATCH, d)
        self.assertEqual(result.returncode, 1)
        self.assertIn("already there", result.stdout)


if __name__ == "__main__":
    unittest.main()

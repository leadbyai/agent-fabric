"""Tests for strip_tools_changed_patch.py, on every strip line in this repository's history.

For each installed strip (the #119-#125 merges), the patch must produce exactly the reviewed bridge.py of the
matching fix/strip-tools-changed-* head (tools-changed block and the real date note), refuse a second run, and refuse a file without the anchor.
Run from the repository root (needs the git history):  python3 -I ops/strip-tools-changed/test_strip_tools_changed_patch.py
"""
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = HERE / "strip_tools_changed_patch.py"
# (installed strip commit, the reviewed fix commit on that line)
LINES = {
    "Hermes adapters, 7b8deb6 line (#119)": ("37e9d39", "72ec3d8"),
    "Hermes adapters, 579840c line (#120)": ("a9aa9b2", "892ffe3"),
    "Herdr gateway, c6bbd1d line (#123)": ("a20d867", "aa08a3b"),
    "Herdr gateway, 0bc49eaa line with send_file (#124 + #127)": ("d178556", "04213a0"),
    "Herdr gateway, f54c942 line (#125)": ("fbcdc2a", "7df6a43"),
    "c6bbd1d line with only the tools-changed edit (date-note edit still to do)": ("124f320", "aa08a3b"),
}


def show(commit: str, name: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{name}"], check=True,
                          capture_output=True, text=True).stdout


def run(directory: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(PATCH), str(directory), *extra], capture_output=True, text=True)


class StripToolsChangedPatchTests(unittest.TestCase):
    def test_each_line_becomes_the_reviewed_code(self):
        for label, (installed, reviewed) in LINES.items():
            with self.subTest(label), tempfile.TemporaryDirectory(dir=HERE) as tmp:
                d = pathlib.Path(tmp)
                (d / "bridge.py").write_text(show(installed, "bridge.py"))
                check = run(d, "--check")
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
                self.assertEqual((d / "bridge.py").read_text(), show(installed, "bridge.py"))  # --check writes nothing
                done = run(d)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual((d / "bridge.py").read_text(), show(reviewed, "bridge.py"))
                self.assertEqual(run(d).returncode, 1)               # a second run refuses
                self.assertEqual(run(d, "--check").returncode, 0)    # --check reports "already"

    def test_missing_anchor_refuses_and_writes_nothing(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            d = pathlib.Path(tmp)
            text = show("a20d867", "bridge.py").replace("def _openbot_block(inner: str) -> bool:", "def _other(inner):")
            (d / "bridge.py").write_text(text)
            self.assertEqual(run(d).returncode, 1)
            self.assertEqual((d / "bridge.py").read_text(), text)


if __name__ == "__main__":
    unittest.main()

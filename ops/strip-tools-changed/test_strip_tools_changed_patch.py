"""Tests for strip_tools_changed_patch.py's edits, on every strip line in this repository's history.

For each installed strip (the #119-#125 merges), they must give exactly the reviewed bridge.py of the matching
fix/strip-tools-changed-* head (tools-changed block and the real date note), change nothing a second time, and refuse a file
without the anchor. What the tool does with files, known hashes, a full disk and --undo: ops/safe-patch/test_safe_patch.py.
Run from the repository root (needs the git history):  python3 -I ops/strip-tools-changed/test_strip_tools_changed_patch.py
"""
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE.parent / "safe-patch")]
import installed_forms as forms
import safe_patch
import strip_tools_changed_patch as strip

# (installed strip commit, the reviewed fix commit on that line)
LINES = {
    "Hermes adapters, 7b8deb6 line (#119)": ("37e9d39", "72ec3d8"),
    "Hermes adapters, 579840c line (#120)": ("a9aa9b2", "892ffe3"),
    "Herdr gateway, c6bbd1d line (#123)": ("a20d867", "aa08a3b"),
    "Herdr gateway, 0bc49eaa line with send_file (#124 + #127)": ("d178556", "04213a0"),
    "Herdr gateway, f54c942 line (#125)": ("fbcdc2a", "7df6a43"),
    "c6bbd1d line with only the tools-changed edit (date-note edit still to do)": ("124f320", "aa08a3b"),
}


def show(commit: str) -> str:
    return forms.show(commit, "bridge.py").decode()


class StripToolsChangedPatchTests(unittest.TestCase):
    def test_each_line_becomes_the_reviewed_code(self):
        for label, (installed, reviewed) in LINES.items():
            with self.subTest(label):
                done = strip.make("bridge.py", show(installed).encode()).decode()
                self.assertEqual(done, show(reviewed))
                self.assertEqual(strip.edit(done), done)             # a second time changes nothing

    def test_the_installed_adapters_get_the_same_code(self):
        """Their bridge.py isn't a commit. The strip in it, after the patch, is the reviewed one word for word."""
        part = lambda t: t[t.index("OPENBOT_INJECTED_TAGS = "):t.index("\n\n\n", t.index("def with_date_hint("))]
        for line, reviewed in (("7b8deb6", "72ec3d8"), ("579840c", "892ffe3")):
            self.assertEqual(part(strip.edit(forms.installed(line)["bridge.py"].decode())), part(show(reviewed)))

    def test_missing_anchor_refuses_and_writes_nothing(self):
        text = show("a20d867").replace("def _openbot_block(inner: str) -> bool:", "def _other(inner):")
        with self.assertRaisesRegex(safe_patch.Refused, "found 0 times"):
            strip.edit(text)
        with tempfile.TemporaryDirectory() as tmp:                   # a gateway that no patch tool is for
            (pathlib.Path(tmp) / "bridge.py").write_text(show("a20d867"))
            done = subprocess.run([sys.executable, "-I", str(HERE / "strip_tools_changed_patch.py"), tmp], capture_output=True, text=True)
            self.assertEqual((done.returncode, [p.name for p in pathlib.Path(tmp).iterdir()]), (1, ["bridge.py"]))
            self.assertIn("not a version this was made for: bridge.py", done.stdout)


if __name__ == "__main__":
    unittest.main()

"""Tests for kept_files_patch.py, on the hermes.7 snapshots in this repository's history, after the send_file
narrow patch (the order it is installed in).

Run from the repository root (needs the git history):  python3 -I ops/kept-files-narrow/test_kept_files_patch.py
KEPT_FILES_DIRS=<dir>[:<dir>] also runs every patch, in both orders, and a real turn on copies of installed adapters.
"""
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = HERE / "kept_files_patch.py"
SEND_FILE_PATCH = ROOT / "ops" / "send-file-narrow" / "send_file_patch.py"
STRIP_PATCH = ROOT / "ops" / "strip-tools-changed" / "strip_tools_changed_patch.py"
BROWSER_PATCH = ROOT / "ops" / "browser-first" / "browser_first_patch.py"
# The installed form that saves files inside the turn, reduced to the lines the patch looks for.
FILE_PARTS_FORM = '''import agent_files

def is_program_bytes(data): ...
LIMIT = bridge.MAX_FILES
def answer_send_file_continuation(self): ...
"""
    The limits depend on the server: OpenBot 1.2+ (send_file) takes 4 pictures and 4 other files, 8 MB
    each and 24 MB per reply; 1.0.x takes 4 files of 25 MB each."""
def post(self):
    if True:
        image_parts, file_parts = split_attachments(attachments)
        forwarded = body.get("forwardedProps")
        assertion = forwarded.get("openbotRun") if isinstance(forwarded, dict) else None
        self.start_stream(thread_id, run_id)
        async def work():
            async with connect():
                with ExitStack() as cleanup:
                    prompt = text
                    if file_parts:
                        saved = bridge.stage_attachments(
                            file_parts, marker, home, absolute=True)
limits = ("up to 4 pictures and 4 other files, 8 MB each and 24 MB in all" if send_file else "")
'''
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

    def patch_text(self, text: str) -> str:
        sys.path.insert(0, str(HERE))
        self.addCleanup(sys.path.remove, str(HERE))
        import kept_files_patch
        return kept_files_patch.patch_hermes_bridge(text)

    def test_the_form_that_saves_files_inside_the_turn(self):
        new = self.patch_text(FILE_PARTS_FORM)
        self.assertEqual(new.count("kept_files.fetch_linked("), 1)
        self.assertIn("file_parts.append(item)", new)
        # Fetched before the stream starts, as on the other lines; the note goes where the prompt is made.
        self.assertLess(new.index("kept_files.fetch_linked("), new.index("self.start_stream("))
        self.assertIn("prompt = text + kept_files.note_text(kept_notes)\n                    if file_parts:\n", new)
        self.assertLess(new.index("split_attachments("), new.index("kept_files.fetch_linked("))

    def test_any_other_way_of_saving_files_is_refused(self):
        import re
        for bad in (FILE_PARTS_FORM.replace("bridge.stage_attachments(", "somewhere.save("),
                    FILE_PARTS_FORM + "\ndef save_files(): ...\n",
                    FILE_PARTS_FORM.replace("                    if file_parts:", "                    if other_parts:"),
                    re.sub(r"        forwarded = .*\n", "", FILE_PARTS_FORM)):
            with self.assertRaisesRegex(Exception, "no known way|kept-file fetch"):
                self.patch_text(bad)

    @unittest.skipUnless(os.environ.get("KEPT_FILES_DIRS"), "KEPT_FILES_DIRS not set")
    def test_copies_of_installed_adapters(self):
        for source in os.environ["KEPT_FILES_DIRS"].split(":"):
            with self.subTest(source):
                results = []
                for order in ((STRIP_PATCH, SEND_FILE_PATCH, PATCH, BROWSER_PATCH),
                              (STRIP_PATCH, SEND_FILE_PATCH, BROWSER_PATCH, PATCH)):
                    d = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
                    shutil.copytree(source, d, ignore=shutil.ignore_patterns("*.bak*", "__pycache__"))
                    for script in order:
                        done = run(script, d)
                        self.assertEqual(done.returncode, 0, f"{script.name}: {done.stdout}")
                    results.append({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in d.iterdir() if p.is_file()})
                    self.check_turns(d)
                self.assertEqual(results[0], results[1], "either order gives the same files")

    def check_turns(self, d: pathlib.Path) -> None:
        home = self.enterContext(tempfile.TemporaryDirectory())
        done = subprocess.run([sys.executable, str(HERE / "standin_kept_turn.py"), str(d)], capture_output=True, text=True,
                              timeout=300, env={**os.environ, "HOME": home, "HERMES_HOME": home, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        r = json.loads(done.stdout)
        for name, turn in r.items():
            if name != "expected":
                self.assertEqual((turn["status"], turn["types"][-1]), (200, "RUN_FINISHED"), name)
                self.assertTrue(all(c["ok"] for c in turn["calls"]), name)
        zipped, picture = [r["expected"]["week.zip"], "0o600"], [r["expected"]["poster.png"], "0o600"]
        self.assertEqual(r["zip"]["saved"], {"1-week.zip": zipped})
        # A picture past 8 MB is saved as a file, whole, and never handed over as an image.
        self.assertEqual((r["picture"]["saved"], r["picture"]["images"]), ({"1-poster.png": picture}, 0))
        beside = r["small_picture_beside_it"]
        self.assertIn(picture, beside["saved"].values())
        self.assertEqual(beside["images"] + len(beside["saved"]), 2, "the small picture still goes as this adapter sends it")
        self.assertEqual((r["refused"]["saved"], r["plain"]["saved"], r["plain"]["calls"]), ({}, {}, []))
        self.assertIn("setup.exe: programs can't be sent to an agent", r["refused"]["prompt"])
        self.assertIn("old.zip: not in this conversation", r["refused"]["prompt"])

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

"""Tests for browser_first_patch.py's edits, on installed snapshots in this repository's history, and a real turn on the
installed forms after all four steps.

What the tool does with files, known hashes, a full disk and --undo: ops/safe-patch/test_safe_patch.py.
Run from the repository root (needs the git history):  python3 -I ops/browser-first/test_browser_first_patch.py
SAFE_PATCH_DIRS=<dir>[:<dir>] also runs the turn on copies of installed adapters.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE.parent / "safe-patch")]
import installed_forms as forms
from safe_patch import Refused

HERMES_FILES = ("agent_files.py", "hermes_bridge.py", "bridge.py", "request_ledger.py")
# Two Hermes forms (reply folder `outbox` and `reply_box`), one of them able to attach pictures.
HERMES = {"7b8deb6 line, hermes.7 + #53": "791ad1a", "579840c line, hermes.7": "1158a0b"}
HERDR_FILES = ("bridge.py", "herdr_browser.py", "openbot_browser_cli.py")
HERDR = {"no User-Agent": "886d82c9", "no User-Agent, older": "20a44097", "with User-Agent": "f54c942"}


class PatchTests(unittest.TestCase):
    def snapshot(self, commit: str, names) -> pathlib.Path:
        return forms.put(pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())), {n: forms.show(commit, n) for n in names})

    def read(self, d: pathlib.Path) -> dict:
        return {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}

    def turn(self, d: pathlib.Path) -> dict:
        home = self.enterContext(tempfile.TemporaryDirectory())
        env = {**os.environ, "HOME": home, "HERMES_HOME": home, "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, str(HERE / "standin_turn.py"), str(d)], capture_output=True, text=True,
                              timeout=300, env=env)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return json.loads(done.stdout)

    def check_turn(self, r: dict) -> None:
        p = r["person"]
        self.assertTrue(p["hint"])
        self.assertIn("before Playwright or any headless browser, built-in ones included", p["prompt"])
        self.assertEqual([(x["action"], x["exit"]) for x in p["ran"]], [("navigate", 0), ("read", 0), ("screenshot", 0)])
        self.assertIn("Hello from the page", p["ran"][0]["out"])
        browser = [c for c in p["calls"] if c["route"] == "browser"]
        self.assertEqual([c["action"] for c in browser], ["navigate", "read", "screenshot"])
        for c in browser:
            self.assertTrue(c["run_ok"] and c["credential_ok"])
            self.assertEqual(c["agent"], "agent-fabric-openbot-browser/0.7.0")
        self.assertIn("openbot-browser-1.png", p["reply"], "1.0.x: the screenshot is a download on the reply")
        self.assertNotIn("browser.json", p["reply"])
        # The run and the credential never reach the model, the stream, the disk or the journal.
        self.assertFalse(p["prompt_leaks"] or p["stream_leaks"])
        self.assertEqual(set(json.loads(p["on_disk"])), {"endpoint"})
        self.assertEqual(p["mode"], "0o600")
        self.assertEqual({k: r["journal"][k] for k in ("key", "credential", "run")},
                         {"key": False, "credential": False, "run": False})
        self.assertGreater(r["journal"]["browser_lines"], 0)
        # The browser ends with the turn.
        self.assertFalse(p["turn_file_left"] or p["turns_left"])
        self.assertEqual((r["after"][0], r["unknown_key"][0]), (404, 404))
        # Turns OpenBot would refuse are answered as always, with no word about a browser.
        for name in ("group", "group_id", "not_listed", "no_run", "off_bot", "routine"):
            self.assertEqual((r[name]["answered"], r[name]["hint"], r[name]["ran"]), (1, False, []), name)
        # A refusal reaches the agent in OpenBot's own words.
        self.assertEqual(r["refused"]["ran"][0]["exit"], 1)
        self.assertIn("limited to your own one-to-one chat", r["refused"]["ran"][0]["out"])

    def test_the_edits_alone_and_after_the_other_ones(self):
        for label, commit in HERMES.items():
            with self.subTest(label):
                first, last = self.snapshot(commit, HERMES_FILES), self.snapshot(commit, HERMES_FILES)
                attaches = b"AGENT_FILES_INCLUDE_IMAGES" in (first / "agent_files.py").read_bytes()
                if attaches:
                    forms.edit("browser-first", first)
                    self.check_turn(self.turn(first))
                for other in ("send-file", "kept-files"):
                    forms.edit(other, last)
                    if attaches:
                        forms.edit(other, first)
                forms.edit("browser-first", last)
                if attaches:
                    self.assertEqual(self.read(first), self.read(last), "the edits don't touch each other")
                result = self.turn(last)
                self.check_turn(result)
                self.assertEqual(result["send_file"]["sent"], ["openbot-browser-1.png"], "1.2+: through send_file")

    def test_a_turn_on_every_installed_form(self):
        for name, (content, steps) in forms.forms().items():
            if "strip" in steps:
                with self.subTest(name):
                    d = forms.put(pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())), content)
                    for step in steps:
                        done = forms.tool(step, d)
                        self.assertEqual(done.returncode, 0, f"{step}: {done.stdout}")
                    self.check_turn(self.turn(d))

    def test_off_until_a_profile_is_named(self):
        d = self.snapshot("791ad1a", HERMES_FILES)
        forms.edit("browser-first", d)
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENBOT_BROWSER")}
        done = subprocess.run([sys.executable, "-c", "import hermes_bridge as h; print(sorted(h.env_config()['browser_profiles']))"],
                              cwd=d, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "[]", done.stderr)

    def test_herdr_gateway_forms(self):
        for label, commit in HERDR.items():
            with self.subTest(label):
                d = self.snapshot(commit, HERDR_FILES)
                old = (d / "bridge.py").read_text()
                forms.edit("browser-first", d)
                new = (d / "bridge.py").read_text()
                self.assertEqual((d / "herdr_browser.py").read_bytes(), (HERE / "herdr_browser.py").read_bytes())
                changed = [(a, b) for a, b in zip(old.splitlines(), new.splitlines()) if a != b]
                self.assertEqual(len(changed), 1)
                self.assertEqual(len(old.splitlines()), len(new.splitlines()))

    def test_refuses_a_changed_or_doubled_anchor(self):
        hb = forms.show("791ad1a", "hermes_bridge.py").decode()
        for bad in (hb.replace('SESSION_SOURCE = "gui"\n', 'SESSION_SOURCE = "other"\n'), hb + "\nimport bridge\n"):
            with self.assertRaises(Refused):
                forms.make("browser-first")("hermes_bridge.py", bad.encode())

    def test_refuses_foreign_files_and_a_gateway_it_isnt_for(self):
        for commit, broken in (("4d13534", "herdr_browser.py"), ("f54c942", None), ("886d82c9", None)):
            d = self.snapshot(commit, HERDR_FILES)
            if broken:
                (d / broken).write_text("# something else\n")
            before = self.read(d)
            result = forms.tool("browser-first", d)
            self.assertEqual(result.returncode, 1)
            self.assertIn("not a version this was made for", result.stdout)
            self.assertEqual(self.read(d), before)


if __name__ == "__main__":
    unittest.main()

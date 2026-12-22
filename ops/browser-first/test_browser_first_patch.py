"""Tests for browser_first_patch.py, on installed snapshots in this repository's history.

Run from the repository root (needs the git history):  python3 ops/browser-first/test_browser_first_patch.py
BROWSER_FIRST_DIRS=<dir>[:<dir>] also runs the end-to-end turn on copies of other installed adapters.
"""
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
PATCH = HERE / "browser_first_patch.py"
# The strip patch is not here: it edits bridge.py only, and needs a later one than these snapshots.
OTHERS = (ROOT / "ops/send-file-narrow/send_file_patch.py", ROOT / "ops/kept-files-narrow/kept_files_patch.py")
HERMES_FILES = ("agent_files.py", "hermes_bridge.py", "bridge.py", "request_ledger.py")
# Two installed Hermes forms (reply folder `outbox` and `reply_box`), one of them able to attach pictures.
HERMES = {"7b8deb6 line, hermes.7 + #53": "791ad1a", "579840c line, hermes.7": "1158a0b"}
HERDR_FILES = ("bridge.py", "herdr_browser.py", "openbot_browser_cli.py")
HERDR = {"no User-Agent": "886d82c9", "no User-Agent, older": "20a44097", "with User-Agent": "f54c942"}


def run(*args, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", *map(str, args)], capture_output=True, text=True, timeout=300, **kwargs)


class PatchTests(unittest.TestCase):
    def snapshot(self, commit: str, names) -> pathlib.Path:
        tmp = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in names:
            (tmp / name).write_bytes(subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{name}"], check=True,
                                                    capture_output=True).stdout)
        return tmp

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

    def test_hermes_adapter_as_installed_and_after_the_other_patches(self):
        for label, commit in HERMES.items():
            with self.subTest(label):
                first, last = self.snapshot(commit, HERMES_FILES), self.snapshot(commit, HERMES_FILES)
                attaches = b"AGENT_FILES_INCLUDE_IMAGES" in (first / "agent_files.py").read_bytes()
                if attaches:
                    before = self.read(first)
                    self.assertEqual(run(PATCH, first, "--check").returncode, 0)
                    self.assertEqual(self.read(first), before, "--check wrote files")
                    self.assertEqual(run(PATCH, first).returncode, 0)
                    self.check_turn(self.turn(first))
                else:
                    refused = run(PATCH, first)
                    self.assertEqual(refused.returncode, 1)
                    self.assertIn("apply the send_file narrow patch first", refused.stdout)
                for other in OTHERS:
                    done = run(other, last)
                    self.assertEqual(done.returncode, 0, done.stdout)
                    if attaches:
                        self.assertEqual(run(other, first).returncode, 0)
                self.assertEqual(run(PATCH, last).returncode, 0)
                if attaches:
                    self.assertEqual(self.read(first), self.read(last), "either order gives the same files")
                result = self.turn(last)
                self.check_turn(result)
                self.assertEqual(result["send_file"]["sent"], ["openbot-browser-1.png"], "1.2+: through send_file")
                self.assertEqual(run(PATCH, last).stdout.strip(), "already patched")

    def test_off_until_a_profile_is_named(self):
        d = self.snapshot("791ad1a", HERMES_FILES)
        self.assertEqual(run(PATCH, d).returncode, 0)
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENBOT_BROWSER")}
        done = subprocess.run([sys.executable, "-c", "import hermes_bridge as h; print(sorted(h.env_config()['browser_profiles']))"],
                              cwd=d, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "[]", done.stderr)

    def test_herdr_gateway_forms(self):
        for label, commit in HERDR.items():
            with self.subTest(label):
                d = self.snapshot(commit, HERDR_FILES)
                old = (d / "bridge.py").read_text()
                self.assertEqual(run(PATCH, d).returncode, 0)
                new = (d / "bridge.py").read_text()
                self.assertEqual((d / "herdr_browser.py").read_bytes(), (HERE / "herdr_browser.py").read_bytes())
                changed = [(a, b) for a, b in zip(old.splitlines(), new.splitlines()) if a != b]
                self.assertEqual(len(changed), 1)
                self.assertEqual(len(old.splitlines()), len(new.splitlines()))
                self.assertEqual(run(PATCH, d).stdout.strip(), "already patched")

    def test_refuses_and_writes_nothing(self):
        d = self.snapshot("791ad1a", HERMES_FILES)
        hb = (d / "hermes_bridge.py").read_text()
        for bad in (hb.replace('SESSION_SOURCE = "gui"\n', 'SESSION_SOURCE = "other"\n'), hb + "\nimport bridge\n"):
            (d / "hermes_bridge.py").write_text(bad)
            before = self.read(d)
            self.assertEqual(run(PATCH, d).returncode, 1)
            self.assertEqual(self.read(d), before)
        (d / "hermes_bridge.py").write_text(hb)
        (d / "herdr_browser.py").write_text("# something else\n")
        self.assertIn("already there", run(PATCH, d).stdout)
        g = self.snapshot("f54c942", HERDR_FILES)
        (g / "herdr_browser.py").write_text("# something else\n")
        before = self.read(g)
        self.assertIn("not a known version", run(PATCH, g).stdout)
        self.assertEqual(self.read(g), before)

    @unittest.skipUnless(os.environ.get("BROWSER_FIRST_DIRS"), "BROWSER_FIRST_DIRS not set")
    def test_copies_of_other_installed_adapters(self):
        for source in os.environ["BROWSER_FIRST_DIRS"].split(":"):
            with self.subTest(source):
                d = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
                shutil.copytree(source, d, ignore=shutil.ignore_patterns("*.bak*", "__pycache__"))
                done = run(PATCH, d)
                self.assertEqual(done.returncode, 0, done.stdout)
                self.check_turn(self.turn(d))


if __name__ == "__main__":
    unittest.main()

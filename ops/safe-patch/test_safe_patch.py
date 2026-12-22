"""Tests for safe_patch.py and the six tools on it, on the installed forms in installed_forms.py. (The Herdr gateways that are
replaced whole aren't there: ops/files-without-words and ops/hermes-record have them in their own tests.)

Run from the repository root (needs the git history):  python3 -I ops/safe-patch/test_safe_patch.py
SAFE_PATCH_DIRS=<dir>[:<dir>] adds copies of installed adapters. A really full disk: ops/safe-patch/full_disk.sh.
"""
import contextlib
import fcntl
import hashlib
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import installed_forms as forms
import safe_patch as sp

FORMS = forms.forms()
sha = lambda data: hashlib.sha256(data).hexdigest()


def files(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in d.iterdir() if p.is_file()}


def programs(d: Path) -> dict[str, tuple[bytes, int]]:
    return {n: x for n, x in files(d).items() if n.endswith(".py")}


class Base(unittest.TestCase):
    def folder(self, content=None) -> Path:
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for n, data in (content or {}).items():
            (d / n).write_bytes(data)
            (d / n).chmod(0o640)
        return d

    def run_tool(self, step, d, *extra, code=0):
        done = forms.tool(step, d, *extra)
        self.assertEqual(done.returncode, code, f"{step} {extra}: {done.stdout}{done.stderr}")
        self.assertEqual(done.stderr, "")
        return done.stdout.strip()

    def own(self, *argv, code=0):
        done = subprocess.run([sys.executable, "-I", str(forms.HERE / "safe_patch.py"), *map(str, argv)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout.strip()

    made = {}                                                       # each state is made once, by the tools, and then copied

    def after(self, name, upto, and_it=False) -> Path:
        """A folder of this form after the steps before `upto` (or after that one as well)."""
        content, steps = FORMS[name]
        last = steps.index(upto) + and_it
        if (name, last) not in self.made:
            keep = tempfile.TemporaryDirectory()
            self.addClassCleanup(self.made.clear)
            self.addClassCleanup(keep.cleanup)
            d = self.folder(content)
            for step in steps[:last]:
                self.run_tool(step, d)
            shutil.copytree(d, keep.name, dirs_exist_ok=True)
            self.made[name, last] = Path(keep.name)
        d = self.folder()
        shutil.copytree(self.made[name, last], d, dirs_exist_ok=True)
        return d

    def nothing_left(self, d):
        self.assertEqual([p.name for p in d.iterdir() if p.name.endswith(".new")], [])


class TheWholeWay(Base):
    def test_every_form_there_and_back_with_every_hash_known(self):
        for name, (content, steps) in FORMS.items():
            with self.subTest(name):
                d = self.folder(content)
                line = next(line for line in sp.LINES if sp.stands(line, 0, {n: sha(content[n]) if n in content else None for n in line["files"]}))
                self.assertIn(f'after "installed"; still to come: {", ".join(steps)}', self.own("where", d))
                states = [programs(d)]
                for step in steps:
                    now = files(d)
                    self.assertIn("nothing written", self.run_tool(step, d, "--check"))
                    self.assertEqual(files(d), now, "--check wrote something")
                    self.assertTrue(self.run_tool(step, d).startswith("ok "))
                    states.append(programs(d))
                    for n in line["files"]:
                        want = sp.at(line, sp.STEPS.index(step), n)
                        self.assertIn(sha(states[-1][n][0]) if n in states[-1] else None, want or (None,), f"{n} after {step}")
                    now = files(d)
                    for extra in ((), ("--check",)):
                        self.assertTrue(self.run_tool(step, d, *extra).startswith("already patched"))
                    self.assertEqual(files(d), now, "a second run changes nothing, the record included")
                self.assertIn("still to come: nothing", self.own("where", d))
                for step in steps[:-1]:                              # every earlier tool sees that it is done, and that others came after it
                    self.assertIn("after it", self.run_tool(step, d))
                    self.assertIn("undo that first", self.run_tool(step, d, "--undo", code=1))
                for i, step in reversed(list(enumerate(steps))):
                    self.assertTrue(self.run_tool(step, d, "--undo").startswith("ok undone"))
                    self.assertEqual(programs(d), states[i], f"after the undo of {step}: every byte and every mode")
                    self.assertEqual(self.run_tool(step, d, "--undo"), "not patched, nothing to undo")
                self.nothing_left(d)

    def test_what_nobody_asked_for_stays(self):
        for name, (content, steps) in FORMS.items():
            d = self.folder({**content, "own.txt": b"mine"})
            for step in steps:
                self.run_tool(step, d)
            for n in ("own.txt", *forms.OTHERS):
                self.assertEqual((d / n).read_bytes(), {**content, "own.txt": b"mine"}[n])

    def test_the_copies_are_real_ones(self):
        """A hard link would be cut together with the live file by whatever writes over that one."""
        for name, (content, steps) in FORMS.items():
            d = self.folder(content)
            for step in steps:
                old = programs(d)
                self.run_tool(step, d)
                for n, (data, mode) in old.items():
                    if (d / n).read_bytes() != data:
                        copy = d / f"{n}.before-{step}.{sha(data)[:12]}"
                        self.assertEqual((copy.read_bytes(), copy.stat().st_nlink, stat.S_IMODE(copy.stat().st_mode)), (data, 1, mode))
                        with open(d / n, "r+b") as f:                # what `cp` does to a live file
                            f.truncate(10)
                        self.assertEqual(copy.read_bytes(), data)
                        (d / n).write_bytes(b"")
                        shutil.copyfile(copy, d / n)                 # by hand, as a person would
                self.run_tool(step, d)                              # and the tool goes on from the old ones

    def test_one_line_a_change(self):
        content, steps = FORMS["Hermes 579840c"]
        d = self.folder(content)
        for step in steps:
            self.run_tool(step, d)
        self.run_tool(steps[-1], d, "--undo")
        lines = [json.loads(x) for x in (d / sp.RECORD).read_text().splitlines()]
        self.assertEqual({tuple(x) for x in lines}, {("time", "tool", "what", "file", "before", "after")})
        self.assertEqual([(x["tool"], x["what"], x["file"]) for x in lines], [
            ("strip", "patch", "bridge.py"), ("send-file", "patch", "agent_files.py"), ("send-file", "patch", "bridge.py"), ("send-file", "patch", "hermes_bridge.py"),
            ("kept-files", "patch", "kept_files.py"), ("kept-files", "patch", "agent_files.py"), ("kept-files", "patch", "hermes_bridge.py"),
            ("browser-first", "patch", "herdr_browser.py"), ("browser-first", "patch", "openbot_browser_cli.py"), ("browser-first", "patch", "hermes_bridge.py"),
            ("browser-first", "undo", "hermes_bridge.py"), ("browser-first", "undo", "openbot_browser_cli.py"), ("browser-first", "undo", "herdr_browser.py")])
        last = {x["file"]: x["after"] for x in lines}
        self.assertEqual(last, {n: sha((d / n).read_bytes()) if (d / n).exists() else None for n in last})
        self.assertNotIn(str(d), (d / sp.RECORD).read_text())


class Refusals(Base):
    def refused(self, step, d, word, *extra):
        now = files(d)
        said = self.run_tool(step, d, *extra, code=1)
        self.assertIn("refused, every file is as it was", said)
        self.assertIn(word, said)
        self.assertEqual(files(d), now)
        self.nothing_left(d)

    def test_wrong_options_do_nothing(self):
        d = self.folder(FORMS["Hermes 7b8deb6"][0])
        now = files(d)
        for step in forms.TOOLS:
            for extra in (["--chekc"], ["--check", "--undo"], ["--check", "--check"], ["--undo", "-v"], ["--help"], ["-h"], [str(d)]):
                self.run_tool(step, d, *extra, code=2)
            self.assertEqual(subprocess.run([sys.executable, "-I", str(forms.TOOLS[step])], capture_output=True).returncode, 2)
        for argv in ([], ["keep"], ["keep", d], ["keep", d, "x"], ["restore", d], ["restore", d, "x", "y"], ["keep", d, "x", "../a"], ["keep", d, "a/b", "bridge.py"], ["keep", d, "x", "a", "a"],
                     ["where", d, "x"], ["where"], ["remove", d, "x"], ["where", "--force"]):
            self.own(*argv, code=2)
        self.assertEqual(files(d), now)

    def test_the_order_is_fixed(self):
        for name, (content, steps) in FORMS.items():
            for i, step in enumerate(steps):
                for early in steps[i + 1:]:
                    self.refused(early, self.after(name, step), "the order is")

    def test_one_wrong_byte_anywhere_is_never_already_patched(self):
        for name, (content, steps) in FORMS.items():
            for step in steps:
                d = self.after(name, step)
                for done in (False, True):
                    if done:
                        self.run_tool(step, d)
                    known = [n for n in next(x for x in sp.LINES if x["line"].startswith(name.split()[0]))["files"] if (d / n).exists()] if "outside" not in name else ["hermes_bridge.py"]
                    for n in known:
                        good = (d / n).read_bytes()
                        for bad in (good + b"\n", good[:-1], b"", good[:len(good) // 2]):
                            (d / n).write_bytes(bad)
                            for extra in ((), ("--check",), ("--undo",)):
                                self.refused(step, d, f"{n} {sha(bad)[:12]}", *extra)
                        (d / n).write_bytes(good)

    def test_files_that_dont_belong_together(self):
        d = self.after("Hermes 579840c", "send-file")
        (d / "hermes_bridge.py").write_bytes(FORMS["Hermes 7b8deb6"][0]["hermes_bridge.py"])
        self.refused("send-file", d, "these files don't belong together")
        (d / "hermes_bridge.py").unlink()
        self.refused("send-file", d, "hermes_bridge.py missing")
        d = self.after("Hermes 579840c", "kept-files")
        (d / "kept_files.py").write_bytes((forms.OPS / "kept-files-narrow/kept_files.py").read_bytes())
        self.assertTrue(self.run_tool("kept-files", d).startswith("ok "))        # its own file, from a run that was cut off: it goes on
        self.refused("strip", self.folder(), "missing")
        self.assertIn("no such folder", self.run_tool("strip", Path("/nonexistent"), code=1))

    def test_links_are_refused(self):
        d = self.folder(FORMS["Herdr 4d13534"][0])
        (d / "real").write_bytes((d / "bridge.py").read_bytes())
        (d / "bridge.py").unlink()
        (d / "bridge.py").symlink_to("real")
        self.refused("browser-first", d, "is a link")

    def test_a_file_beside_a_tool_that_isnt_the_reviewed_one(self):
        ops = self.folder() / "ops"
        shutil.copytree(forms.OPS, ops, ignore=shutil.ignore_patterns("__pycache__"))
        for step, name, n in (("send-file", "agent_files.send_file.py", "agent_files.py"), ("kept-files", "kept_files.py", "kept_files.py"), ("kept-files", "agent_files.kept.py", "agent_files.py"),
                              ("browser-first", "herdr_browser.py", "herdr_browser.py"), ("browser-first", "openbot_browser_cli.py", "openbot_browser_cli.py")):
            bundled = ops / forms.TOOLS[step].parent.name / name
            good = bundled.read_bytes()
            bundled.write_bytes(good + b"#\n")
            with unittest.mock.patch.dict(forms.TOOLS, {step: ops / forms.TOOLS[step].parent.name / forms.TOOLS[step].name}):
                self.refused(step, self.after("Hermes 7b8deb6", step), f"{n} would become")
            bundled.write_bytes(good)

    def test_a_copy_that_isnt_what_its_name_says(self):
        for what in ("changed", "linked", "gone", "two"):
            d = self.after("Hermes 7b8deb6", "strip")
            self.run_tool("strip", d)
            [copy] = d.glob("bridge.py.before-strip.*")
            if what == "changed":
                copy.write_bytes(copy.read_bytes()[:-1])
            elif what == "linked":
                os.link(copy, d / "second")
            elif what == "gone":
                copy.unlink()
            if what == "two":                                       # a stranger's copy: its hash is no known one, so it doesn't count
                (d / "bridge.py.before-strip.000000000000").write_bytes(b"x")
                self.assertTrue(self.run_tool("strip", d, "--undo").startswith("ok undone"))
            else:
                self.refused("strip", d, "no copy" if what == "gone" else "isn't the copy it should be", "--undo")

    def test_one_run_at_a_time(self):
        d = self.folder(FORMS["Hermes 7b8deb6"][0])
        fd = os.open(d, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.refused("strip", d, "another run is at work")


class CutOff(Base):
    """What stands in the folder when something fails or the process dies at any point. In this process, with os.* counted."""
    CALLS = ("replace", "unlink", "fsync", "rename", "fchmod")

    def job(self, name, step, undo):
        d, i, make = self.after(name, step, undo), sp.STEPS.index(step), forms.make(step)
        return d, (lambda: sp.undo(d, i)) if undo else (lambda: sp.patch(d, i, make, False))

    def counted(self, stop_at, act):
        """os.* as they are, but the call number `stop_at` does act() instead."""
        seen = [0, None]                                            # how many so far, and which one was stopped
        def wrap(real, name):
            def f(*a, **k):
                seen[0] += 1
                if seen[0] != stop_at:
                    return real(*a, **k)
                seen[1] = name
                return act(real, a, k)
            return f
        return seen, [unittest.mock.patch.object(os, c, wrap(getattr(os, c), c)) for c in self.CALLS]

    def every_point(self, name, step, undo, each):
        d, work = self.job(name, step, undo)
        seen, patches = self.counted(-1, None)
        for p in patches: p.start()
        try: work()
        finally:
            for p in patches: p.stop()
        self.assertGreater(seen[0], 5)
        for at in range(1, seen[0] + 1):
            with self.subTest(name=name, step=step, undo=undo, call=at):
                each(at)
        return seen[0]

    def cases(self):
        return [(name, step, undo) for name, (_, steps) in FORMS.items() if "outside" not in name for step in steps for undo in (False, True)]

    def test_any_call_that_fails_leaves_everything_as_it_was(self):
        def full(real, a, k):
            raise OSError(28, "No space left on device")
        for name, step, undo in self.cases():
            def each(at):
                d, work = self.job(name, step, undo)
                before = programs(d)
                log = (d / sp.RECORD).read_bytes() if (d / sp.RECORD).exists() else None
                seen, patches = self.counted(at, full)
                for p in patches: p.start()
                try: work(); done = True
                except (OSError, sp.Refused): done = False
                finally:
                    for p in patches: p.stop()
                if not done:
                    self.assertEqual(programs(d), before)
                    self.assertEqual((d / sp.RECORD).read_bytes() if (d / sp.RECORD).exists() else None, log)
                if seen[1] != "unlink":                             # a spare file that can't be removed stays, and nothing else
                    self.nothing_left(d)
                work()                                              # and it can be done now
                self.assertEqual(programs(d), programs(self.after(name, step, not undo)))
                self.nothing_left(d)
            self.every_point(name, step, undo, each)

    def test_a_process_that_dies_anywhere_can_go_on_or_go_back(self):
        for name, step, undo in self.cases():
            def each(at):
                for then in (False, True):                          # patch or undo, whichever was cut off
                    d, work = self.job(name, step, undo)
                    child = os.fork()
                    if child == 0:                                  # dies in the middle, as from a kill or a power cut
                        _, patches = self.counted(at, lambda *_: os.kill(os.getpid(), signal.SIGKILL))
                        for p in patches: p.start()
                        try: work()
                        finally: os._exit(0)
                    os.waitpid(child, 0)
                    for n, (data, _) in programs(d).items():        # never a file that is half written
                        self.assertTrue(n in forms.OTHERS or any(sha(data) in sp.at(line, i, n) for line in sp.LINES if n in line["files"] for i in range(len(sp.STEPS))), n)
                    i, make = sp.STEPS.index(step), forms.make(step)
                    sp.undo(d, i) if then else sp.patch(d, i, make, False)
                    self.assertEqual(programs(d), programs(self.after(name, step, not then)))
                    self.nothing_left(d)                            # the killed run's spare files are gone, too
            self.every_point(name, step, undo, each)

    def test_only_our_own_spare_files_go_and_only_when_nobody_needs_them(self):
        ours = [".bridge.py.a1b2c3d4.new", ".kept_files.py.________.new", ".patch-record.jsonl.zzzzzzz9.new", f".bridge.py.before-strip.{'0' * 12}.abcdefgh.new"]
        theirs = [".bridge.py.a1b2c3d.new", ".bridge.py.a1b2c3d4e.new", ".bridge.py.A1B2C3D4.new", ".bridge.py.a1b2c3d4.new~", "bridge.py.a1b2c3d4.new", ".own.py.a1b2c3d4.new", ".bridge.py.new", ".bridgexpy.a1b2c3d4.new"]
        step, d = "send-file", self.after("Hermes 7b8deb6", "send-file")
        def lay():
            for n in ours + theirs:
                (d / n).write_bytes(b"x")
        lay()
        os.symlink("bridge.py", d / ".bridge.py.linklink.new")
        (d / ".bridge.py.a_folder.new").mkdir()
        there = lambda: sorted(p.name for p in d.iterdir() if p.name.endswith((".new", ".new~")))
        everything = there()
        self.run_tool(step, d, "--check")                           # it only looks
        self.own("where", d)
        good = (d / "bridge.py").read_bytes()
        (d / "bridge.py").write_bytes(b"cut")                       # a file nobody knows: one of the spare ones may be its only whole copy
        for extra in ((), ("--undo",)):
            self.run_tool(step, d, *extra, code=1)
        self.own("keep", d, "now", "bridge.py")
        self.assertEqual(there(), everything)
        (d / "bridge.py").write_bytes(good)
        stays = sorted(set(everything) - set(ours))
        for extra in ((), (), ("--undo",), ("--undo",)):            # done, already patched, undone, nothing to undo
            self.run_tool(step, d, *extra)
            self.assertEqual(there(), stays)
            lay()

    def test_a_stop_in_the_middle_waits_and_the_command_says_what_was_done(self):
        for stop in sorted(sp.STOPS):
            def each(at):
                d, work = self.job("Hermes 7b8deb6", "send-file", False)
                def asked(real, a, k):
                    os.kill(os.getpid(), stop)
                    return real(*a, **k)
                _, patches = self.counted(at, asked)
                for p in patches: p.start()
                try:
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        code = sp.run(str(d), lambda _: work())
                finally:
                    for p in patches: p.stop()
                self.assertEqual((code, programs(d)), (0, programs(self.after("Hermes 7b8deb6", "send-file", True))))
                self.assertRegex(out.getvalue(), r"^ok .* \(asked to stop meanwhile: it was finished first\)\n$")
                self.nothing_left(d)
            self.every_point("Hermes 7b8deb6", "send-file", False, each)
        self.assertFalse(signal.sigpending() & sp.STOPS)
        self.assertFalse(signal.pthread_sigmask(signal.SIG_BLOCK, []) & sp.STOPS)

    def test_nobody_listens_any_more(self):
        d, work = self.job("Hermes 7b8deb6", "send-file", False)
        with unittest.mock.patch("builtins.print", side_effect=BrokenPipeError()):
            self.assertEqual(sp.run(str(d), lambda _: work()), 0)

    def test_when_the_way_back_fails_too_it_says_so_and_leaves_the_copies(self):
        d, work = self.job("Hermes 7b8deb6", "send-file", False)
        old, real, calls = programs(d), os.replace, []
        def replace(a, b):
            calls.append(b)
            if len(calls) >= 3:                                     # the third file, and then the way back
                raise OSError(5, "Input/output error")
            return real(a, b)
        with unittest.mock.patch.object(os, "replace", replace):
            with self.assertRaises(sp.NotWhole) as said:
                work()
        self.assertRegex(str(said.exception), "Not as before: agent_files.py bridge.py$")
        for n in ("agent_files.py", "bridge.py"):                   # the old ones are there, twice
            self.assertEqual((d / sp.copy_name(n, "send-file", sha(old[n][0]))).read_bytes(), old[n][0])
        self.assertTrue([p for p in d.glob(".agent_files.py.*.new") if p.read_bytes() == old["agent_files.py"][0]])
        self.assertTrue(self.run_tool("send-file", d, "--undo").startswith("ok undone"))
        self.assertEqual({n: x[0] for n, x in programs(d).items() if not n.startswith(".")}, {n: x[0] for n, x in old.items()})

    def test_somebody_else_writes_meanwhile(self):
        d, work = self.job("Hermes 7b8deb6", "send-file", False)
        real = sp.whole
        def whole(folder, name, data, *more):
            if name == sp.RECORD:
                (d / "bridge.py").write_bytes(b"theirs")
            return real(folder, name, data, *more)
        with unittest.mock.patch.object(sp, "whole", whole):
            with self.assertRaisesRegex(sp.Refused, "changed by someone else"):
                work()
        self.assertEqual((d / "bridge.py").read_bytes(), b"theirs")
        self.nothing_left(d)


class ForInstallers(Base):
    def test_keep_and_restore_by_themselves(self):
        content, steps = FORMS["Hermes 579840c"]
        d = self.folder({**content, "agent_files.py": content["agent_files.py"]})
        old = programs(d)
        names = ["bridge.py", "hermes_bridge.py", "agent_files.py", "kept_files.py"]
        self.assertIn("kept_files.py (not there)", self.own("keep", d, "window-1", *names))
        self.assertTrue(self.own("keep", d, "window-1", *names).startswith("ok kept"))          # the same again is fine
        for step in steps[:3]:
            self.run_tool(step, d)
        (d / "bridge.py").write_bytes(b"")                           # and one was cut to nothing
        added = (d / "kept_files.py").read_bytes()
        self.assertIn("take another label", self.own("keep", d, "window-1", *names, code=1))
        self.assertIn("bridge.py", self.own("restore", d, "window-1"))
        self.assertEqual(programs(d), old)
        self.assertEqual((d / f"kept_files.py.removed-window-1.{sha(added)[:12]}").read_bytes(), added)
        self.assertIn("nothing to restore", self.own("restore", d, "window-1"))
        self.assertIn("no before-other.json", self.own("restore", d, "other", code=1))
        lines = [json.loads(x) for x in (d / sp.RECORD).read_text().splitlines()]
        self.assertEqual({x["file"] for x in lines if x["what"] == "restore"}, set(names))

    def test_a_restore_without_all_its_copies_changes_nothing(self):
        d = self.folder(FORMS["Hermes 7b8deb6"][0])
        self.own("keep", d, "w", "bridge.py", "hermes_bridge.py")
        [copy] = d.glob("bridge.py.before-w.*")
        for damage in (lambda: copy.write_bytes(copy.read_bytes() + b"x"), copy.unlink):
            damage()
            (d / "hermes_bridge.py").write_bytes(b"new")
            now = files(d)
            self.assertIn("cop", self.own("restore", d, "w", code=1))
            self.assertEqual(files(d), now)

    def test_where_says_what_it_doesnt_know(self):
        d = self.folder({**FORMS["Hermes 7b8deb6"][0], "bridge.py": b"x"})
        self.assertIn("no known version at a known step", self.own("where", d, code=1))


if __name__ == "__main__":
    unittest.main()

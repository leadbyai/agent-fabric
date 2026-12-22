"""files_without_words_patch.py on the real gateway code of every line, as installed and as its pending update leaves it.

For each: the turns below run through the real HTTP handler on that tree's own fake Herdr, before and after the patch. A turn
whose agent provably said nothing and left files must end with the files; every other turn must answer the same bytes as before.
Run from the repository root (needs the git history):  python3 -I ops/files-without-words/test_files_without_words_patch.py
"""
import base64
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import resource
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = pathlib.Path(os.environ.get("FILES_WITHOUT_WORDS_PATCH", HERE / "files_without_words_patch.py"))
BROWSER_FIRST = ROOT / "ops/browser-first/browser_first_patch.py"
# label (as in the tool's KNOWN): (commit, apply browser-first too)
LINES = {
    "c6bbd1d, installed": ("6789926", False),
    "c6bbd1d, pending (#144, #145)": ("9ccf544", False),
    "0bc49eaa, installed": ("28ee96e", False),
    "0bc49eaa, pending (#142, #146)": ("02bd7f2", False),
    "f54c942, installed": ("e432c46", False),
    "f54c942, pending (#141, #147)": ("33b4fb7", False),
    "4d13534, installed": ("4d13534", False),
    "4d13534, pending (browser first)": ("4d13534", True),
    "20a4409, installed": ("20a4409", False),
    "20a4409, pending (browser first)": ("20a4409", True),
}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4 a report"
FILES = {"chart.png": PNG, "report.pdf": PDF, ".hidden.pdf": PDF, "browser.json": b"{}", "half.tmp": PDF, "empty.pdf": b""}
NO_FILES = ["folder.pdf/", "link.pdf@", "hard.pdf&", "empty.pdf"]          # /: a folder, @: a symbolic link, &: a hard link
OFFER = [{"name": "send_file", "description": "x", "parameters": {"type": "object"}}]
# What the agent's screen shows at the end: P the prompt, B and E its markers.
SCREENS = {"words": "{P}\n{B}\nHere it is.\n{E}", "empty": "{P}\n{B}\n{E}", "empty, prompt scrolled off": "{B}\n\n{E}\n",
           "only the prompt": "{P}", "prompt drawn without its placeholder": "{Q}", "no markers": "Here it is.", "markers inside": "{P}\n{B}\n{B} x {E}\n{E}"}


def agent(*parts, stop="end_turn"):
    return {"type": "assistant", "message": {"stop_reason": stop, "content": [p if isinstance(p, dict) else {"type": "text", "text": p} for p in parts]}}


TOOL, RESULT = {"type": "tool_use", "id": "t1", "name": "Write", "input": {}}, {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}
ASKED, ENDED, NEXT = {"type": "user", "message": {"content": "{P}"}}, {"type": "system", "subtype": "turn_duration"}, {"type": "user", "message": {"content": "A peer's next message"}}
EMPTY, WORDS = "{B}\n{E}", "{B}\nRevenue rose.\n{E}"
# The agent's own transcript of the turn. The first ones prove that it said nothing.
SAID_NOTHING = {
    "an empty pair": [ASKED, agent(EMPTY), ENDED],
    "an empty pair, no end record yet": [ASKED, agent(EMPTY)],
    "an empty pair, then the next message": [ASKED, agent(EMPTY, stop=None), NEXT, agent("Hello, peer.")],
    "what it does, a tool, an empty pair": [ASKED, agent("I'll make the chart now.", TOOL, stop="tool_use"), RESULT, agent({"type": "thinking", "thinking": "Done."}, EMPTY), ENDED],
}
NO_PROOF = {
    "words just before the pair": [ASKED, agent("Revenue rose.\n" + EMPTY), ENDED],
    "words just before it, as a text of their own": [ASKED, agent(TOOL, stop="tool_use"), RESULT, agent("Revenue rose.", stop=None), agent(EMPTY), ENDED],
    "words after the pair": [ASKED, agent(EMPTY + "\nRevenue rose."), ENDED],
    "words in an earlier pair": [ASKED, agent(WORDS, TOOL, stop="tool_use"), RESULT, agent(EMPTY), ENDED],
    "a pair, then a tool, then no more": [ASKED, agent(EMPTY, TOOL, stop="tool_use"), RESULT, ENDED],
    "still at work": [ASKED, agent(EMPTY, stop=None)],
    "still at work, after a tool": [ASKED, agent(EMPTY), agent(TOOL, stop="tool_use"), RESULT],
    "no answer yet": [ASKED],
    "nothing yet": [],
    "another request's turn": [{"type": "user", "message": {"content": "[OpenBot pilot request 0000000000000000]"}}, agent(EMPTY), ENDED],
    "somebody else's side chain": [ASKED, {**agent(EMPTY), "isSidechain": True}, ENDED],
    "lines that can't be read": ["x", {"type": "assistant", "message": "x"}],
    "another session's, or none": None,
}


# ---------------------------------------------------------------- one tree, in a process of its own

def gateway(tree: str):
    """This tree's own test case, set up, with its fake Herdr."""
    sys.path.insert(0, tree); sys.path.insert(0, tree + "/tests")
    from tests import test_bridge
    case = next(c for c in vars(test_bridge).values() if isinstance(c, type) and "fake_command" in vars(c))()
    case.setUp()
    return case


def put(folder: pathlib.Path, names: list) -> None:
    for name in names:
        if name.endswith("/"): (folder / name[:-1]).mkdir()
        elif name.endswith("@"): (folder / name[:-1]).symlink_to(__file__)
        elif name.endswith("&"): os.link(put_elsewhere(folder), folder / name[:-1])
        else: (folder / name).write_bytes(FILES[name])


def put_elsewhere(folder: pathlib.Path) -> pathlib.Path:
    other = folder.parent / "elsewhere.pdf"; other.write_bytes(PDF)
    return other


def transcript(kind: str, prompt: str, marker: str) -> str:
    fill = lambda text: text.replace("{P}", json.dumps(prompt)[1:-1]).replace("{B}", f"OPENBOT_BEGIN_{marker}").replace("{E}", f"OPENBOT_END_{marker}")
    return "".join(fill(json.dumps(entry)) + "\n" for entry in {**SAID_NOTHING, **NO_PROOF, "words": [ASKED, agent(WORDS), ENDED]}[kind])


def play(tree: str, turns: list) -> list:
    """Each turn {screen, files, tools, transcript, late} through this tree's real handler. Random ids become letters."""
    os.environ["OPENBOT_BROWSER_CALLBACK_URL"] = "http://127.0.0.1:9/api/agent-fabric/browser"
    case = gateway(tree)
    bridge, herdr, answers, uploaded = case.bridge, case.fake_command, [], []
    def upload(url, credential, assertion, name, data, *_, **__):
        uploaded.append([name, len(data)])
        return {"id": "00000000-0000-4000-8000-000000000000", "mimeType": "application/pdf"}
    bridge.agent_files.upload = upload
    bridge.STATE_POLL_SECONDS, usual = 0.02, bridge.RECOVERY_SECONDS
    try:
        bridge.herdr_browser.open_turn = lambda *a, **k: None       # no browser in these turns
        for turn in turns:
            log = pathlib.Path(case.tmp.name, f"transcript-{len(answers)}.jsonl"); log.write_text("")
            late, kind, reads = turn.get("late", 0), turn["transcript"], []
            write = []
            def path(info, sid=None):
                if NO_PROOF.get(kind, 1) is None: raise bridge.transcript_reply.Unavailable("session ids disagree")
                return log
            bridge.transcript_reply.transcript_path = path
            bridge.RECOVERY_SECONDS = 0.4 if late else usual        # as in the lines' own tests
            bridge.MACHINE, bridge.TRANSCRIPT_FALLBACK = "another machine" if turn.get("off") == "machine" else "", turn.get("off") != "switch"
            def command(*args, session=None, **kw):
                out = herdr(*args, session=session, **kw)
                if args[:2] == ("agent", "prompt"):
                    prompt, marker = args[3], re.search(r"OPENBOT_BEGIN_(\w+)", args[3])[1]
                    folder = pathlib.Path(re.search(r"save them into (\S+?)/ too", prompt)[1])
                    cwd = next(a["cwd"] for a in case.roster[session] if a["pane_id"] == args[2])
                    put(pathlib.Path(cwd, folder), turn["files"])
                    begin, end = f"OPENBOT_BEGIN_{marker}", f"OPENBOT_END_{marker}"
                    case.replies[(session, args[2])] = SCREENS[turn["screen"]].replace("{P}", prompt).replace("{Q}", prompt.replace("<your response>", "")).replace("{B}", begin).replace("{E}", end)
                    if NO_PROOF.get(kind, 1) is not None: write.append(lambda: log.write_text(transcript(kind, prompt, marker)))
                if write and args[:2] == ("agent", "read") and "recent-unwrapped" in args: reads.append(1)     # one look for the reply
                if write and len(reads) >= late: write.pop()()
                return out
            bridge.command = command
            uploaded.clear()
            started = time.monotonic()
            status, body = case.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", {
                "threadId": "t", "runId": f"r{len(answers)}", "messages": [{"id": "u", "role": "user", "content": "the chart please"}],
                "tools": turn["tools"], "state": {}, "context": [], "forwardedProps": {"openbotRun": "signed.run"}})
            took, names = time.monotonic() - started, {}
            body = re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|call_[0-9a-f]{24}", lambda m: names.setdefault(m[0], f"id{len(names)}"), body)
            answers.append({"status": status, "body": body, "took": took, "uploaded": list(uploaded)})
    finally:
        case.doCleanups()
    return answers


def parts(tree: str) -> list:
    """Parts of the real handler alone: a client key's folder, and the reply to a request whose question was answered."""
    os.environ.pop("OPENBOT_BROWSER_CALLBACK_URL", None)
    case = gateway(tree)
    bridge, out = case.bridge, {}
    try:
        for client in (None, "a client"):
            for files in ([], ["chart.png"], ["report.pdf"], [".hidden.pdf", "browser.json", "half.tmp"], NO_FILES, [*NO_FILES, "chart.png"]):
                with tempfile.TemporaryDirectory() as tmp:
                    folder = pathlib.Path(tmp, "outbox"); folder.mkdir(); put(folder, files)
                    handler = object.__new__(bridge.Handler)
                    handler.client, handler.reply_outbox = client, folder
                    link = pathlib.Path(tmp, "link"); link.symlink_to(folder)
                    linked = object.__new__(bridge.Handler)
                    linked.client, linked.reply_outbox = client, link
                    out[f"{client}: {' '.join(files)}"] = [handler.left_files(), linked.left_files()]
        handler = object.__new__(bridge.Handler)
        out["no folder"] = handler.left_files()
        handler.reply_outbox = pathlib.Path("/nowhere/at/all")
        out["a folder that is gone"] = handler.left_files()
        if hasattr(bridge.Handler, "original_reply"):
            agent_, marker = case.roster["Main"][0], "A1B2C3D4E5F60718"
            log = pathlib.Path(case.tmp.name, "transcript.jsonl"); log.write_text(transcript("an empty pair", f"[OpenBot pilot request {marker}] hi", marker))
            bridge.transcript_reply.transcript_path = lambda info, sid=None: log
            outbox = bridge.prepare_outbox(marker, agent_["cwd"], dynamic=True)
            (outbox / "chart.png").write_bytes(PNG)
            case.replies[("Main", agent_["pane_id"])] = f"OPENBOT_BEGIN_{marker}\nOPENBOT_END_{marker}"
            handler.client, handler.log_message, handler.answer_ctx = None, lambda *a: None, None
            handler.send_event = lambda event: None
            handler.answer_body, handler.answer_request_key, handler.answer_outgoing = {"tools": OFFER}, "k", []
            origin = {"marker": marker, "outbox": {"workdir": agent_["cwd"], "dynamic": True}, "terminal_id": None, "session_id": None}
            reply = handler.original_reply("Main", agent_["pane_id"], dict(agent_, agent="claude"), origin, "Demo")
            looked = []
            real, bridge.existing_outbox = bridge.existing_outbox, lambda *a, **k: looked.append(a[0]) or real(*a, **k)
            case.replies[("Main", agent_["pane_id"])] = f"OPENBOT_BEGIN_{marker}\nHere it is.\nOPENBOT_END_{marker}"
            words = handler.original_reply("Main", agent_["pane_id"], dict(agent_, agent="claude"), origin, "Demo")
            out["an answered question's own reply"] = [reply, [item.name for item in handler.answer_outgoing], words, looked]
    finally:
        case.doCleanups()
    return [out]


def in_tree(tree: pathlib.Path, what: str, argument=None, **env) -> list:
    r = subprocess.run([sys.executable, "-I", __file__, what, str(tree), json.dumps(argument)], capture_output=True, text=True, timeout=240,
                       env={"PATH": os.environ.get("PATH", ""), "HOME": str(tree), "PYTHONDONTWRITEBYTECODE": "1", **env}, cwd=tree)
    if r.returncode: raise AssertionError(r.stderr[-3000:])
    return json.loads(r.stdout.splitlines()[-1])


# ---------------------------------------------------------------- the tests

def tool():
    spec = importlib.util.spec_from_file_location("the_patch", PATCH)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


KNOWN = {line: (before, after) for before, (after, _, line) in tool().KNOWN.items()}


def run(directory, *extra: str, largest_file: int | None = None) -> subprocess.CompletedProcess:
    """`largest_file`: writing past it fails, as on a full disk (part of the file is there by then)."""
    limit = (lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (largest_file, largest_file))) if largest_file else None
    return subprocess.run([sys.executable, "-I", str(PATCH), *([str(directory)] if directory else []), *extra], capture_output=True, text=True, preexec_fn=limit)


def checkout(commit: str, to: pathlib.Path, browser_first: bool = False) -> None:
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", commit], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(to)], input=tar, check=True)
    if browser_first:
        (to / "hermes_bridge.py").unlink()                          # as installed: a Herdr gateway's folder doesn't have it
        subprocess.run([sys.executable, "-I", str(BROWSER_FIRST), str(to)], check=True, capture_output=True)


def sha(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def everything(directory: pathlib.Path) -> dict:
    """Every file in the folder itself: name, content, mode."""
    return {p.name: (sha(p), oct(p.stat().st_mode)) for p in directory.iterdir() if p.is_file()}


def said(body: str) -> list:
    return [json.loads(f[5:]) for f in body.split("\n\n") if f.startswith("data:")]


class TheTool(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.d = pathlib.Path(tmp.name); checkout("6789926", self.d)
        self.old, self.before = (self.d / "bridge.py").read_bytes(), sha(self.d / "bridge.py")
        self.kept = self.d / f"bridge.py.before-files-without-words.{self.before[:12]}"

    def refused(self, *extra, code=1, **limits):
        """It says no, and every file in the folder is as it was."""
        was = everything(self.d)
        r = run(self.d, *extra, **limits)
        self.assertEqual((r.returncode, everything(self.d)), (code, was), r.stdout + r.stderr)
        return r.stdout

    def test_every_line_becomes_this_exact_code_once_and_comes_back(self):
        for label, (commit, browser_first) in LINES.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d, browser_first)
                before, after = KNOWN[label]
                (d / "bridge.py").chmod(0o640)
                was = everything(d)
                self.assertEqual(was["bridge.py"][0], before)
                self.assertEqual((run(d, "--check").returncode, everything(d)), (0, was))
                self.assertEqual((run(d, "--undo").stdout, everything(d)), ("not patched, nothing to undo\n", was))
                r = run(d); self.assertEqual(r.returncode, 0, r.stdout)
                kept = f"bridge.py.before-files-without-words.{before[:12]}"
                patched = {**was, "bridge.py": (after, "0o100640"), kept: was["bridge.py"]}
                self.assertEqual(everything(d), patched)
                for again in ((), ("--check",)):
                    r = run(d, *again)
                    self.assertEqual((r.returncode, r.stdout, everything(d)), (0, "already patched\n", patched))
                self.assertEqual((run(d, "--undo").returncode, everything(d)), (0, {**was, kept: was["bridge.py"]}))
                self.assertEqual((run(d).returncode, everything(d)), (0, patched))                   # and once more, with that copy there

    def test_the_readme_has_the_same_hashes(self):
        rows = re.findall(r"^\| (.+?) \| `([0-9a-f]{64})` \| `([0-9a-f]{64})` \|$", (HERE / "README.md").read_text(), flags=re.M)
        self.assertEqual({line: (before, after) for line, before, after in rows}, KNOWN)
        self.assertEqual(set(LINES), set(KNOWN))

    def test_the_order_with_browser_first_does_not_matter(self):
        for commit in ("4d13534", "20a4409"):
            with self.subTest(commit), tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
                a, b = pathlib.Path(one), pathlib.Path(two)
                checkout(commit, a, True); self.assertEqual(run(a).returncode, 0)
                checkout(commit, b); self.assertEqual(run(b).returncode, 0)
                (b / "hermes_bridge.py").unlink()
                subprocess.run([sys.executable, "-I", str(BROWSER_FIRST), str(b)], check=True, capture_output=True)
                self.assertEqual(sha(a / "bridge.py"), sha(b / "bridge.py"))

    def test_code_it_does_not_know_is_refused(self):
        whole = self.old.decode()
        # Each still has every passage the patch changes, once.
        for other in (whole + "\n", whole.replace("STATE_POLL_SECONDS = 2.0", "STATE_POLL_SECONDS = 3.0"), whole.replace("\n", "\r\n"), whole[:-1], ""):
            (self.d / "bridge.py").write_bytes(other.encode())
            for extra in ((), ("--check",), ("--undo",)): self.refused(*extra)
        (self.d / "bridge.py").write_bytes(self.old)
        reads = self.d / "transcript_reply.py"
        reads.write_text(reads.read_text() + "\n")
        self.refused(); self.refused("--check")
        reads.unlink(); self.refused()

    def test_wrong_options_do_nothing(self):
        for extra in (("--chek",), ("--check", "--undo"), ("-n",), ("--check", "--check"), ("--Check",), (str(self.d),)): self.refused(*extra, code=2)
        self.assertEqual(run(None).returncode, 2)
        self.assertEqual(run(self.d / "nowhere").returncode, 1)

    def test_a_link_in_its_place_is_refused(self):
        (self.d / "bridge.py").rename(self.d / "real.py"); (self.d / "bridge.py").symlink_to(self.d / "real.py")
        self.refused()

    def test_a_full_disk_changes_nothing(self):
        small, between = 100 * 1024, len(self.old) + 100                                               # the new file is larger by more than that
        self.refused(largest_file=small)
        r = run(self.d, largest_file=between)                                                        # the old one can be kept, the new one not written
        self.assertEqual((r.returncode, (self.d / "bridge.py").read_bytes(), self.kept.read_bytes()), (1, self.old, self.old), r.stdout)
        self.assertEqual([p.name for p in self.d.iterdir() if p.name.endswith(".new")], [])
        self.assertEqual(run(self.d).returncode, 0)                                                  # room again: it goes on from there
        self.refused("--undo", largest_file=small)
        self.assertEqual((run(self.d, "--undo").returncode, (self.d / "bridge.py").read_bytes()), (0, self.old))

    def test_cut_off_at_any_point_leaves_a_whole_file_and_the_next_run_goes_on(self):
        # Killed at its first opening, renaming, linking or removing of a file, at its second, and so on until it gets through.
        kill = ("import os, runpy, sys; n = [int(sys.argv.pop(1))]\n"
                "def hook(event, args):\n"
                "    if event in ('open', 'os.rename', 'os.link', 'os.remove', 'os.chmod', 'os.chown'):\n"
                "        n[0] -= 1\n"
                "        if n[0] == 0: os._exit(9)\n"
                "tool = sys.argv[0] = sys.argv.pop(1); code = compile(open(tool).read(), tool, 'exec'); sys.addaudithook(hook)\n"
                "exec(code, {'__name__': '__main__'})")
        for option in ((), ("--undo",)):
            for at in range(1, 200):
                if option: self.assertEqual(run(self.d).returncode, 0)                               # patched, to be undone
                else: (self.d / "bridge.py").write_bytes(self.old); self.kept.unlink(missing_ok=True)
                r =subprocess.run([sys.executable, "-I", "-c", kill, str(at), str(PATCH), str(self.d), *option], capture_output=True, text=True)
                now = sha(self.d / "bridge.py")
                self.assertIn(now, KNOWN["c6bbd1d, installed"], (option, at))
                if self.kept.exists(): self.assertEqual(self.kept.read_bytes(), self.old)
                if r.returncode != 9: break
                self.assertEqual(run(self.d, *option).returncode, 0, (option, at))
                self.assertEqual(sha(self.d / "bridge.py"), KNOWN["c6bbd1d, installed"][0 if option else 1])
            self.assertEqual((r.returncode, at > 5), (0, True), r.stdout + r.stderr)

    def test_undo_only_what_this_patch_did(self):
        self.assertEqual(run(self.d).returncode, 0)
        new = (self.d / "bridge.py").read_bytes()
        (self.d / "bridge.py").write_bytes(new + b"\n"); self.refused("--undo")                        # changed since
        (self.d / "bridge.py").write_bytes(new)
        self.kept.write_bytes(self.old + b"\n"); self.refused("--undo")
        self.kept.unlink(); self.refused("--undo")
        self.kept.symlink_to(self.d / "transcript_reply.py"); self.refused("--undo")

    def test_a_file_that_isnt_the_old_one_is_never_overwritten(self):
        self.kept.write_text("mine"); self.refused()
        self.kept.unlink(); self.kept.symlink_to(self.d / "nowhere"); self.refused()


class TheTurns(unittest.TestCase):
    def test_turns(self):
        def turns(screens, transcripts, *files, late=0, off=None):
            return [{"screen": s, "files": list(f), "tools": t, "transcript": k, "late": late, "off": off} for s in screens for k in transcripts for f in files for t in (OFFER, [])]
        nothing = "an empty pair"
        FILES_ONLY = turns(["empty"], SAID_NOTHING, ["chart.png"]) + turns(["empty", "empty, prompt scrolled off"], [nothing], ["report.pdf"], ["chart.png", "report.pdf"])
        FILES_ONLY += turns(["only the prompt", "no markers", "markers inside"], [nothing], ["chart.png"])                # the transcript knows, whatever the screen shows
        FILES_ONLY += turns(["empty"], [nothing], ["chart.png"], late=3)                                            # the transcript comes a moment late
        SAME = turns(["empty"], NO_PROOF, ["chart.png"]) + turns(["empty"], [nothing], [], [".hidden.pdf", "browser.json", "half.tmp"], NO_FILES)
        SAME += turns(["empty", "words"], ["words"], ["chart.png"], []) + turns(["words"], [nothing, "nothing yet"], ["report.pdf"], [])
        SAME += turns(["empty"], ["words"], ["chart.png"], late=3)                                                  # words that come a moment late
        SAME += turns(SCREENS, ["another session's, or none"], ["report.pdf"], [])                                  # no transcript: as today
        SAME += turns(["empty"], [nothing], ["chart.png"], off="machine") + turns(["empty"], [nothing], ["chart.png"], off="switch")      # the gateway may not read it
        ERROR, everyone = '"type":"RUN_ERROR"', FILES_ONLY + SAME
        for label, (commit, browser_first) in LINES.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d, browser_first)
                sends = "agent_files.send_file_events(" in (d / "bridge.py").read_text()
                before = in_tree(d, "play", everyone)
                self.assertEqual(run(d).returncode, 0)
                after = in_tree(d, "play", everyone)
                for turn, old, new in zip(everyone, before, after):
                    files, tools = turn["files"], turn["tools"]
                    with self.subTest(turn={**turn, "tools": bool(tools)}):
                        events = said(new["body"])
                        texts = [e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"]
                        if turn not in FILES_ONLY:
                            self.assertEqual((new["status"], new["body"], new["uploaded"]), (old["status"], old["body"], old["uploaded"]))
                            self.assertEqual(ERROR in new["body"], "words" not in (turn["screen"], turn["transcript"]))
                            if turn["transcript"] == "words" and turn["screen"] == "empty": self.assertTrue(texts[0].startswith("Revenue rose."))
                            continue
                        self.assertIn(ERROR, old["body"])                       # today: an error, and the file is lost
                        self.assertNotIn(ERROR, new["body"])
                        self.assertEqual((new["status"], events[0]["type"], events[-1]["type"]), (200, "RUN_STARTED", "RUN_FINISHED"))
                        calls = [json.loads(e["delta"]) for e in events if e["type"] == "TOOL_CALL_ARGS"]
                        if sends and tools:                                     # OpenBot 1.2 and later: send_file, no empty message
                            self.assertEqual((texts, new["uploaded"]), ([], []))
                            self.assertEqual({c["name"]: base64.b64decode(c["content"]) for c in calls}, {f: FILES[f] for f in files})
                            self.assertFalse([e for e in events if e["type"].startswith("TEXT_MESSAGE")])
                        else:                                                   # 1.0.2: the picture inline, other files by upload
                            self.assertEqual((calls, len(texts)), ([], 1))
                            self.assertEqual("data:image/png;base64," + base64.b64encode(PNG).decode() in texts[0], "chart.png" in files)
                            self.assertEqual(new["uploaded"], [["report.pdf", len(PDF)]] if "report.pdf" in files else [])
                            self.assertEqual("[report.pdf](/api/attachments/" in texts[0], "report.pdf" in files)
                            self.assertEqual(texts[0], texts[0].strip())

    def test_without_proof_it_waits_as_long_as_before(self):
        turns = [{"screen": "empty", "files": f, "tools": OFFER, "transcript": k} for f, k in (([], "an empty pair"), (["chart.png"], "nothing yet"), (["chart.png"], "an empty pair"))]
        for commit in ("6789926", "20a4409"):
            with self.subTest(commit), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d); self.assertEqual(run(d).returncode, 0)
                nothing, late, files = in_tree(d, "play", turns, OPENBOT_BRIDGE_RECOVERY_SECONDS="2")
                for waits in (nothing, late):
                    self.assertIn('"type":"RUN_ERROR"', waits["body"])
                    self.assertGreater(waits["took"], 1.9)
                self.assertNotIn('"type":"RUN_ERROR"', files["body"])
                self.assertLess(files["took"], 1.5)

    def test_which_files_count_and_an_answered_question(self):
        for label, (commit, browser_first) in LINES.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d, browser_first); self.assertEqual(run(d).returncode, 0)
                has = "    def original_reply(" in (d / "bridge.py").read_text()
                (got,) = in_tree(d, "parts")
                question = got.pop("an answered question's own reply", None)
                none, bad = ".hidden.pdf browser.json half.tmp", " ".join(NO_FILES)
                self.assertEqual({k: v for k, v in got.items() if v is True or v == [True, False]},
                                 {"None: chart.png": [True, False], "None: report.pdf": [True, False], f"None: {bad} chart.png": [True, False],
                                  "a client: chart.png": [True, False], f"a client: {bad} chart.png": [True, False]})
                self.assertEqual({k for k, v in got.items() if v is False or v == [False, False]},
                                 {"None: ", f"None: {none}", f"None: {bad}", "a client: ", "a client: report.pdf", f"a client: {none}", f"a client: {bad}", "no folder", "a folder that is gone"})
                self.assertEqual(question, ["", ["chart.png"], "Here it is.", ["A1B2C3D4E5F60718"]] if has else None)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] in ("play", "parts"):
        print(json.dumps(play(sys.argv[2], json.loads(sys.argv[3])) if sys.argv[1] == "play" else parts(sys.argv[2])))
    else:
        unittest.main()

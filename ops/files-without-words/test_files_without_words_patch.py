"""files_without_words_patch.py on the real gateway code of every line, as installed and as its pending update leaves it.

For each: the turns below run through the real HTTP handler on that tree's own fake Herdr, before and after the patch. A turn
with files and no words must end with the files; every other turn must answer the same bytes as before.
Run from the repository root (needs the git history):  python3 -I ops/files-without-words/test_files_without_words_patch.py
"""
import base64
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = HERE / "files_without_words_patch.py"
BROWSER_FIRST = ROOT / "ops/browser-first/browser_first_patch.py"
# label: (commit, apply browser-first too, bridge.py before, after; the start of each sha256)
LINES = {
    "c6bbd1d, installed": ("6789926", False, "ccfd41ee2127be7c", "786897033bb71375"),
    "c6bbd1d, pending (#144, #145)": ("9ccf544", False, "515a2259e6701c04", "5dcd17ccddbf951b"),
    "0bc49eaa, installed": ("28ee96e", False, "33ac12193d1264a1", "0846a5d4b46183af"),
    "0bc49eaa, pending (#142, #146)": ("02bd7f2", False, "1be80f9163d5fcb4", "428d49f2465e7d54"),
    "f54c942, installed": ("e432c46", False, "4a9cef3544789c3f", "a9b0c19c0718262a"),
    "f54c942, pending (#141, #147)": ("33b4fb7", False, "32acb57e4d08596c", "ea7d0817a36d6510"),
    "4d13534, installed": ("4d13534", False, "9b340e160d9a08e3", "8585da6490732284"),
    "4d13534, pending (browser first)": ("4d13534", True, "ef752d020a1dd5d1", "1e0109dd110ee62a"),
    "20a4409, installed": ("20a4409", False, "7bde442c85b1e189", "f1eb4c4b359f3be3"),
    "20a4409, pending (browser first)": ("20a4409", True, "b1a9d345a05f8422", "545a06bbdbfe33b3"),
}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4 a report"
FILES = {"chart.png": PNG, "report.pdf": PDF, ".hidden.pdf": PDF, "browser.json": b"{}", "half.tmp": PDF}
# What the agent's screen shows at the end: P the prompt, B and E its markers.
SCREENS = {"words": "{P}\n{B}\nHere it is.\n{E}", "empty": "{P}\n{B}\n{E}", "empty, prompt scrolled off": "{B}\n\n{E}\n",
           "only the prompt": "{P}", "prompt drawn without its placeholder": "{Q}", "no markers": "Here it is.", "markers inside": "{P}\n{B}\n{B} x {E}\n{E}"}
OFFER = [{"name": "send_file", "description": "x", "parameters": {"type": "object"}}]


# ---------------------------------------------------------------- one tree, in a process of its own

def play(tree: str, turns: list) -> list:
    """Each turn (screen, files, tools offered) through this tree's real handler. Random ids become letters."""
    os.environ["OPENBOT_BROWSER_CALLBACK_URL"] = "http://127.0.0.1:9/api/agent-fabric/browser"
    sys.path.insert(0, tree); sys.path.insert(0, tree + "/tests")
    from tests import test_bridge
    case = next(c for c in vars(test_bridge).values() if isinstance(c, type) and "fake_command" in vars(c))()
    case.setUp()
    bridge, herdr, answers = case.bridge, case.fake_command, []
    uploaded = []
    def upload(url, credential, assertion, name, data, *_, **__):
        uploaded.append([name, len(data)])
        return {"id": "00000000-0000-4000-8000-000000000000", "mimeType": "application/pdf"}
    bridge.agent_files.upload = upload
    try:
        bridge.herdr_browser.open_turn = lambda *a, **k: None       # no browser in these turns
        for screen, files, tools in turns:
            def command(*args, session=None, **kw):
                out = herdr(*args, session=session, **kw)
                if args[:2] == ("agent", "prompt"):
                    prompt, marker = args[3], re.search(r"OPENBOT_BEGIN_(\w+)", args[3])[1]
                    folder = pathlib.Path(re.search(r"save them into (\S+?)/ too", prompt)[1])
                    cwd = next(a["cwd"] for a in case.roster[session] if a["pane_id"] == args[2])
                    for name in files: pathlib.Path(cwd, folder, name).write_bytes(FILES[name])
                    begin, end = f"OPENBOT_BEGIN_{marker}", f"OPENBOT_END_{marker}"
                    case.replies[(session, args[2])] = SCREENS[screen].replace("{P}", prompt).replace("{Q}", prompt.replace("<your response>", "")).replace("{B}", begin).replace("{E}", end)
                return out
            bridge.command = command
            uploaded.clear()
            started = time.monotonic()
            status, body = case.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", {
                "threadId": "t", "runId": f"r{len(answers)}", "messages": [{"id": "u", "role": "user", "content": "the chart please"}],
                "tools": tools, "state": {}, "context": [], "forwardedProps": {"openbotRun": "signed.run"}})
            took, names = time.monotonic() - started, {}
            body = re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|call_[0-9a-f]{24}", lambda m: names.setdefault(m[0], f"id{len(names)}"), body)
            answers.append({"status": status, "body": body, "took": took, "uploaded": list(uploaded)})
    finally:
        case.doCleanups()
    return answers


def answered(tree: str) -> list:
    """Two parts of the real handler alone: a client key's folder, and the reply to a request whose question was answered."""
    os.environ.pop("OPENBOT_BROWSER_CALLBACK_URL", None)
    sys.path.insert(0, tree); sys.path.insert(0, tree + "/tests")
    from tests import test_bridge
    case = next(c for c in vars(test_bridge).values() if isinstance(c, type) and "fake_command" in vars(c))()
    case.setUp()
    bridge, out = case.bridge, {}
    try:
        for client in (None, "a client"):
            for files in ([], ["chart.png"], ["report.pdf"], [".hidden.pdf", "browser.json", "half.tmp"]):
                with tempfile.TemporaryDirectory() as folder:
                    for name in files: pathlib.Path(folder, name).write_bytes(FILES[name])
                    handler = object.__new__(bridge.Handler)
                    handler.client, handler.reply_outbox = client, pathlib.Path(folder)
                    out[f"{client}: {' '.join(files)}"] = handler.left_files()
        handler = object.__new__(bridge.Handler)
        out["no folder"] = handler.left_files()
        if hasattr(bridge.Handler, "original_reply"):
            agent, marker = case.roster["Main"][0], "A1B2C3D4E5F60718"
            outbox = bridge.prepare_outbox(marker, agent["cwd"], dynamic=True)
            (outbox / "chart.png").write_bytes(PNG)
            case.replies[("Main", agent["pane_id"])] = f"OPENBOT_BEGIN_{marker}\nOPENBOT_END_{marker}"
            handler.client, handler.log_message, handler.answer_ctx = None, lambda *a: None, None
            handler.send_event = lambda event: None
            handler.answer_body, handler.answer_request_key, handler.answer_outgoing = {"tools": OFFER}, "k", []
            origin = {"marker": marker, "outbox": {"workdir": agent["cwd"], "dynamic": True}, "terminal_id": None, "session_id": None}
            reply = handler.original_reply("Main", agent["pane_id"], dict(agent, agent="claude"), origin, "Demo")
            looked = []
            real, bridge.existing_outbox = bridge.existing_outbox, lambda *a, **k: looked.append(a[0]) or real(*a, **k)
            case.replies[("Main", agent["pane_id"])] = f"OPENBOT_BEGIN_{marker}\nHere it is.\nOPENBOT_END_{marker}"
            words = handler.original_reply("Main", agent["pane_id"], dict(agent, agent="claude"), origin, "Demo")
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

def run(directory: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(PATCH), str(directory), *extra], capture_output=True, text=True)


def checkout(commit: str, to: pathlib.Path, browser_first: bool = False) -> None:
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", commit], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(to)], input=tar, check=True)
    if browser_first:
        (to / "hermes_bridge.py").unlink()                          # as installed: a Herdr gateway's folder doesn't have it
        subprocess.run([sys.executable, "-I", str(BROWSER_FIRST), str(to)], check=True, capture_output=True)


def sha(directory: pathlib.Path) -> str:
    import hashlib
    return hashlib.sha256((directory / "bridge.py").read_bytes()).hexdigest()


def said(body: str) -> list:
    return [json.loads(f[5:]) for f in body.split("\n\n") if f.startswith("data:")]


class FilesWithoutWordsPatchTests(unittest.TestCase):
    def test_every_line_becomes_this_exact_code_and_only_once(self):
        for label, (commit, browser_first, before, after) in LINES.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d, browser_first)
                old = (d / "bridge.py").read_text()
                self.assertTrue(sha(d).startswith(before), sha(d))
                check = run(d, "--check")
                self.assertEqual((check.returncode, (d / "bridge.py").read_text()), (0, old), check.stdout)
                self.assertEqual(run(d).returncode, 0)
                self.assertTrue(sha(d).startswith(after), sha(d))
                new = (d / "bridge.py").read_text()
                again = run(d)
                self.assertEqual((again.returncode, again.stdout, (d / "bridge.py").read_text()), (0, "already patched\n", new))

    def test_the_order_with_browser_first_does_not_matter(self):
        for commit in ("4d13534", "20a4409"):
            with self.subTest(commit), tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
                a, b = pathlib.Path(one), pathlib.Path(two)
                checkout(commit, a, True); self.assertEqual(run(a).returncode, 0)
                checkout(commit, b); self.assertEqual(run(b).returncode, 0)
                (b / "hermes_bridge.py").unlink()
                subprocess.run([sys.executable, "-I", str(BROWSER_FIRST), str(b)], check=True, capture_output=True)
                self.assertEqual((a / "bridge.py").read_text(), (b / "bridge.py").read_text())

    def test_other_code_is_refused_and_nothing_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp); checkout("6789926", d)
            whole = (d / "bridge.py").read_text()
            twice = whole + "\ndef extract_reply(transcript: str, marker_id: str) -> str:\n    return ''\n"
            half = whole.replace("def extract_reply(", "class EmptyReply(RuntimeError):\n    pass\n\n\ndef extract_reply(", 1)
            for text in (whole.replace("reply, self.reply_source = fallback", "self.reply_source, reply = fallback"),
                         whole.replace("self.outbox_origin = where\n", "self.outbox_origin = None\n"), twice, half, ""):
                (d / "bridge.py").write_text(text)
                self.assertEqual(run(d).returncode, 1)
                self.assertEqual((d / "bridge.py").read_text(), text)
        with tempfile.TemporaryDirectory() as tmp: self.assertEqual(run(pathlib.Path(tmp)).returncode, 1)

    def test_turns(self):
        both = lambda screen, *files: [[screen, list(files), OFFER], [screen, list(files), []]]
        FILES_ONLY = [t for s in ("empty", "empty, prompt scrolled off") for f in (["chart.png"], ["report.pdf"], ["chart.png", "report.pdf"]) for t in both(s, *f)]
        SAME = [t for s in SCREENS for t in both(s)]                                                                    # no files at all
        SAME += [t for s in SCREENS if not s.startswith("empty") for f in (["chart.png"], ["report.pdf"]) for t in both(s, *f)]
        SAME += both("empty", ".hidden.pdf", "browser.json", "half.tmp")                                               # nothing for the person
        ERROR = '"type":"RUN_ERROR"'
        for label, (commit, browser_first, _, _) in LINES.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d, browser_first)
                sends = "agent_files.send_file_events(" in (d / "bridge.py").read_text()
                before = in_tree(d, "play", FILES_ONLY + SAME)
                self.assertEqual(run(d).returncode, 0)
                after = in_tree(d, "play", FILES_ONLY + SAME)
                n = len(FILES_ONLY)
                for turn, old, new in zip(FILES_ONLY, before, after):
                    screen, files, tools = turn
                    with self.subTest(turn=(screen, files, bool(tools))):
                        self.assertIn(ERROR, old["body"])                       # today: an error, and the file is lost
                        self.assertNotIn(ERROR, new["body"])
                        events = said(new["body"])
                        self.assertEqual((new["status"], events[0]["type"], events[-1]["type"]), (200, "RUN_STARTED", "RUN_FINISHED"))
                        texts = [e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"]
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
                for turn, old, new in zip(SAME, before[n:], after[n:]):
                    with self.subTest(turn=(turn[0], turn[1], bool(turn[2]))):
                        self.assertEqual((new["status"], new["body"], new["uploaded"]), (old["status"], old["body"], old["uploaded"]))
                        self.assertEqual(ERROR in new["body"], turn[0] != "words")

    def test_a_turn_with_neither_still_waits_as_long(self):
        turns = [["empty", [], OFFER], ["empty", ["chart.png"], OFFER]]
        for commit in ("6789926", "20a4409"):
            with self.subTest(commit), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d); self.assertEqual(run(d).returncode, 0)
                nothing, files = in_tree(d, "play", turns, OPENBOT_BRIDGE_RECOVERY_SECONDS="2")
                self.assertIn('"type":"RUN_ERROR"', nothing["body"])
                self.assertGreater(nothing["took"], 1.9)
                self.assertNotIn('"type":"RUN_ERROR"', files["body"])
                self.assertLess(files["took"], 1.5)

    def test_which_files_count_and_an_answered_question(self):
        for commit in ("6789926", "33b4fb7", "4d13534", "20a4409"):
            with self.subTest(commit), tempfile.TemporaryDirectory() as tmp:
                d = pathlib.Path(tmp); checkout(commit, d); self.assertEqual(run(d).returncode, 0)
                (got,) = in_tree(d, "answered")
                question = got.pop("an answered question's own reply", None)
                self.assertEqual(got, {"None: ": False, "None: chart.png": True, "None: report.pdf": True, "None: .hidden.pdf browser.json half.tmp": False, "no folder": False,
                                       "a client: ": False, "a client: chart.png": True, "a client: report.pdf": False, "a client: .hidden.pdf browser.json half.tmp": False})
                self.assertEqual(question, ["", ["chart.png"], "Here it is.", ["A1B2C3D4E5F60718"]] if commit in ("6789926", "33b4fb7") else None)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] in ("play", "answered"):
        print(json.dumps(play(sys.argv[2], json.loads(sys.argv[3])) if sys.argv[1] == "play" else answered(sys.argv[2])))
    else:
        unittest.main()

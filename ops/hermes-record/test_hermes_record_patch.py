"""hermes_record_patch.py on the real gateway code of all ten forms, after ops/files-without-words.

The turns run through the real HTTP handler on that tree's own fake Herdr, before and after the patch. The agent's process is a
real one whose environment names its home, and the record there is a real SQLite file. Everything in it is made up.
Run from the repository root (needs the git history):  python3 -I ops/hermes-record/test_hermes_record_patch.py
"""
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "files-without-words"))
import test_files_without_words_patch as first                                     # the ten forms, and how they are made

PATCH = pathlib.Path(os.environ.get("HERMES_RECORD_PATCH", HERE / "hermes_record_patch.py"))
LAYOUT = """CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT,
  tool_calls TEXT, timestamp REAL NOT NULL, finish_reason TEXT, display_kind TEXT)"""
SECRET = "HTTP 429: account someone@example.test is out of credit"                   # what Hermes's own text could hold
NOT_PROCESSED = "Your request was not processed. Send it again if you still want me to carry it out."
INCOMPLETE = "This turn did not complete. Some actions may already have run; verify their effects before resending."


def says(text, **more):
    return {"role": "assistant", "content": text, "finish_reason": "stop", **more}


# In all of these: {P} the prompt, {B} and {E} this request's markers.
ASKED, RESULT = {"role": "user", "content": "{P}"}, {"role": "tool", "content": "ok"}
TOOL = {"role": "assistant", "content": "I'll look.", "tool_calls": '[{"id": "c1"}]', "finish_reason": "tool_calls"}
WORDS, NO_WORDS = says("{B}\nRevenue rose.\n\n| a | b |\n{E}"), says("{B}\n{E}")
FAILED = {"role": "assistant", "content": f"{NOT_PROCESSED} ({SECRET})", "display_kind": "failed_turn"}
PARTLY = {**FAILED, "content": f"{INCOMPLETE} ({SECRET})"}
ANSWERED = {"an answer": [ASKED, WORDS], "a tool, then an answer": [ASKED, TOOL, RESULT, WORDS],
            "words around the pair": [ASKED, says("Thinking.\n{B}\nRevenue rose.\n\n| a | b |\n{E}\nDone.")],
            "an answer, then the next message": [ASKED, WORDS, {"role": "user", "content": "A peer's message"}, says("Hello, peer.")]}
# One sentence for all of them. The first one can also be a command that was started and never finished: Codex leaves no row for it.
CLOSED = {what: (rows, "Hermes run did not complete (TurnIncomplete).") for what, rows in {
    "not processed": [ASKED, FAILED], "not processed, after a tool": [ASKED, TOOL, RESULT, FAILED], "did not complete": [ASKED, TOOL, RESULT, PARTLY]}.items()}
AS_BEFORE = {
    "nothing yet": [], "no answer yet": [ASKED], "still at work": [ASKED, TOOL, RESULT],
    "without markers": [ASKED, says("Revenue rose.")], "nothing between the markers": [ASKED, NO_WORDS],
    "cut off by its own limit": [ASKED, says("{B}\nRevenue rose.\n{E}", finish_reason="length")],
    "the same line in its own answer": [ASKED, says(NOT_PROCESSED)],
    "another request, closed": [{"role": "user", "content": "[OpenBot pilot request 0000000000000000] hi"}, FAILED],
    "this id quoted in another request": [{"role": "user", "content": "[OpenBot pilot request 0000000000000000] what is {P}"}, FAILED],
}
THE_ANSWER = "Revenue rose.\n\n| a | b |"
SHOWN, ONLY_PROMPT = "{P}\n{B}\nRevenue rose.\n\n| a | b |\n{E}", "{P}"
CHECK = re.compile(r" No duplicate prompt will be sent; check /requests/([0-9a-f]{64})\.")


def put(home: pathlib.Path, rows: list, fill, **more) -> None:
    db = sqlite3.connect(home / "state.db")
    with db:
        for row in rows:
            row = {"session_id": "s1", "timestamp": time.time(), **row, "content": fill(row["content"]), **more}
            db.execute(f"INSERT INTO messages ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    db.close()


def record(home: pathlib.Path) -> None:
    db = sqlite3.connect(home / "state.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute(LAYOUT)
    db.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    db.execute("INSERT INTO schema_version VALUES (35)")
    db.commit()
    db.close()


def play(tree: str, turns: list) -> list:
    """Each turn {screen, record, ...} through this tree's real handler. `record_at`, `screen_at`: at which look for the reply the
    record has it, and the pane shows it. Random ids become letters."""
    case = first.gateway(tree)
    bridge, herdr, answers, logged = case.bridge, case.fake_command, [], []
    bridge.STATE_POLL_SECONDS, usual = 0.02, bridge.RECOVERY_SECONDS
    bridge.LEDGER = bridge.RequestLedger(str(pathlib.Path(case.tmp.name, "ledger.sqlite3")))
    bridge.Handler.log_message = lambda self, form, *args: logged.append(form % args)
    bridge.herdr_browser.open_turn = lambda *a, **k: None
    pane = next(a for a in case.roster["Main"] if a["pane_id"] == "w3:p1")
    try:
        for n, turn in enumerate(turns):
            home = pathlib.Path(case.tmp.name, f"home {n}"); home.mkdir()               # a blank, as a folder may have
            if turn.get("home") != "without a record": record(home)
            names = {"none": {}, "without a record": {"HERMES_HOME": str(home)}}.get(turn.get("home"), {"HERMES_HOME": str(home)})
            process = subprocess.Popen(["sleep", "60"], env=names)
            case.process_info = {"foreground_processes": [{"pid": process.pid, "name": "node"}]}
            pane["agent"] = turn.get("agent", "hermes")
            bridge.RECOVERY_SECONDS = turn.get("recovery", 0.5 if turn.get("record_at") or turn.get("screen_at") else usual)
            bridge.MACHINE, bridge.TRANSCRIPT_FALLBACK = "another machine" if turn.get("off") == "machine" else "", turn.get("off") != "switch"
            waiting, looks = [], []
            def command(*args, session=None, **kw):
                if args[:2] == ("agent", "read") and "recent-unwrapped" in args:
                    looks.append(1)
                    for at, do in list(waiting):
                        if len(looks) >= at: do(); waiting.remove((at, do))
                out = herdr(*args, session=session, **kw)
                if args[:2] == ("agent", "prompt"):
                    prompt, marker = args[3], re.search(r"OPENBOT_BEGIN_(\w+)", args[3])[1]
                    fill = lambda text: text.replace("{P}", prompt).replace("{B}", f"OPENBOT_BEGIN_{marker}").replace("{E}", f"OPENBOT_END_{marker}")
                    if turn.get("file"): pathlib.Path(pane["cwd"], re.search(r"save them into (\S+?)/ too", prompt)[1], "chart.png").write_bytes(first.PNG)
                    show = lambda text: case.replies.__setitem__((session, args[2]), fill(text))
                    show(ONLY_PROMPT)
                    waiting.append((turn.get("screen_at", 0), lambda: show(turn["screen"])))
                    if turn.get("home") is None:
                        waiting.append((turn.get("record_at", 0), lambda: put(home, turn["record"], fill, **turn.get("row", {}))))
                        if turn.get("then"): waiting.append((2, lambda: put(home, turn["then"], fill)))      # written before the second look
                    pane["agent_status"] = turn.get("status", "idle")
                return out
            bridge.command = command
            logged.clear()
            body = {"threadId": "t", "runId": f"r{n}", "messages": [{"id": "u", "role": "user", "content": "the chart please"}],
                    "tools": first.OFFER, "state": {}, "context": [], "forwardedProps": {"openbotRun": "signed.run"}}
            started = time.monotonic()
            status, answer = case.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", body)
            took, ids = time.monotonic() - started, {}
            again = case.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", body)[1] if turn.get("again") else ""
            key = re.search(r"[0-9a-f]{64}", answer)
            row = json.loads(case.request("GET", f"/requests/{key[0]}")[1]) if key else {}
            process.kill(); process.wait(); pane["agent_status"] = "idle"
            answer = re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|call_[0-9a-f]{24}", lambda m: ids.setdefault(m[0], f"id{len(ids)}"), answer)
            answers.append({"status": status, "body": answer, "took": took, "log": list(logged), "row": row.get("state"), "again": again, "looks": len(looks),
                            "prompts": len(case.prompts)})
            case.prompts.clear()
    finally:
        case.doCleanups()
    return answers


def in_tree(tree: pathlib.Path, turns: list, **env) -> list:
    r = subprocess.run([sys.executable, "-I", __file__, "play", str(tree), json.dumps(turns)], capture_output=True, text=True, timeout=240,
                       env={"PATH": os.environ.get("PATH", ""), "HOME": str(tree), "PYTHONDONTWRITEBYTECODE": "1", **env}, cwd=tree)
    if r.returncode: raise AssertionError(r.stderr[-3000:])
    return json.loads(r.stdout.splitlines()[-1])


def run(d, *extra):
    return subprocess.run([sys.executable, "-I", str(PATCH), str(d), *extra], capture_output=True, text=True, timeout=60)


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def programs(d) -> dict:
    return {p.name: (sha(p), p.stat().st_mode) for p in d.glob("*.py")}


class Base(unittest.TestCase):
    def form(self, label) -> pathlib.Path:
        """This form as ops/files-without-words leaves it."""
        d = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        first.checkout(first.LINES[label][0], d, first.LINES[label][1])
        self.assertEqual(first.run(d).returncode, 0)
        return d


class TheTool(Base):
    def test_every_form_there_and_back(self):
        """The writing itself is tested in ops/safe-patch; here: that its table has these forms, and each hash is right."""
        for label in first.LINES:
            with self.subTest(label):
                d = self.form(label)
                was = programs(d)
                self.assertNotIn("hermes_record.py", was)
                self.assertTrue(run(d, "--check").stdout.startswith("ok "))
                self.assertEqual(programs(d), was)
                r = run(d); self.assertTrue(r.stdout.startswith("ok "), r.stdout)
                self.assertIn(label, r.stdout)
                new = programs(d)
                self.assertEqual({n for n in new if new[n] != was.get(n)}, {"bridge.py", "hermes_record.py"})
                self.assertEqual(new["hermes_record.py"][0], sha(HERE / "hermes_record.py"))
                self.assertTrue(run(d).stdout.startswith("already patched"))
                self.assertIn("undo that first", first.run(d, "--undo").stdout)
                self.assertTrue(run(d, "--undo").stdout.startswith("ok undone"))
                self.assertEqual(programs(d), was)

    def test_without_the_one_before_or_with_other_code_it_is_refused(self):
        d = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())); first.checkout("6789926", d)
        was = programs(d)
        self.assertIn("the order is files-without-words, hermes-record", run(d).stdout)
        self.assertEqual(programs(d), was)
        d = self.form("c6bbd1d before its update")
        for name in ("bridge.py", "transcript_reply.py"):
            good = (d / name).read_bytes()
            (d / name).write_bytes(good + b"\n")
            was = programs(d)
            r = run(d)
            self.assertEqual((r.returncode, programs(d)), (1, was))
            self.assertIn(name, r.stdout)
            (d / name).write_bytes(good)

    def test_the_readme_has_the_same_hashes(self):
        rows = re.findall(r"^\| (.+?) \| `([0-9a-f]{64})` \| `([0-9a-f]{64})` \|$", (HERE / "README.md").read_text(), flags=re.M)
        sys.path.insert(0, str(HERE.parent / "safe-patch"))
        import safe_patch
        table = {line["line"].removeprefix("Herdr gateway, "): line["files"]["bridge.py"] for line in safe_patch.LINES if "hermes_record.py" in line["files"]}
        self.assertEqual({line: (before, after) for line, before, after in rows}, {line: (hashes["files-without-words"], hashes["hermes-record"]) for line, hashes in table.items()})
        self.assertEqual(set(table), set(first.LINES))


class TheTurns(Base):
    def test_turns(self):
        turn = lambda rows, screen=ONLY_PROMPT, **more: {"screen": screen, "record": rows, **more}
        FROM_RECORD = [turn(rows) for rows in ANSWERED.values()] + [turn(ANSWERED["an answer"], file=True), turn(ANSWERED["an answer"], record_at=3)]
        FROM_RECORD += [turn(ANSWERED["an answer"], "no markers at all"), turn(ANSWERED["an answer"], again=True)]
        # Both have it, one a little before the other: one answer, whichever comes first.
        ONCE = [turn(ANSWERED["an answer"], SHOWN, screen_at=s, record_at=r, again=True) for s, r in ((1, 1), (1, 4), (2, 1), (4, 1), (3, 3))]
        ENDS = [(turn(rows, recovery=2, again=True), text) for rows, text in CLOSED.values()] + [(turn(CLOSED["not processed"][0], recovery=2, record_at=3), CLOSED["not processed"][1])]
        SAME = [turn(rows) for rows in AS_BEFORE.values()] + [turn(rows, SHOWN) for rows in (*AS_BEFORE.values(), ANSWERED["an answer"], CLOSED["not processed"][0])]
        for rows in (ANSWERED["an answer"], CLOSED["not processed"][0]):
            SAME += [turn(rows, off="machine"), turn(rows, off="switch"), turn(rows, agent="claude"), turn(rows, agent=""), turn(rows, home="none"),
                     turn(rows, home="without a record"), turn(rows, row={"timestamp": time.time() - 3600}), turn(rows, status="working")]
        # Files and provably no words: the files alone. With words beside the empty pair, or in an earlier one: as before.
        EMPTY = "{P}\n{B}\n{E}"
        FILES = [turn([ASKED, NO_WORDS], file=True), turn([ASKED, TOOL, RESULT, NO_WORDS], EMPTY, file=True), turn([ASKED, NO_WORDS], EMPTY, file=True, record_at=3, again=True)]
        SAME += [turn([ASKED, says("Revenue rose.\n{B}\n{E}")], EMPTY, file=True), turn([ASKED, {**TOOL, "content": WORDS["content"]}, RESULT, NO_WORDS], EMPTY, file=True),
                 turn([ASKED, NO_WORDS], EMPTY), turn([ASKED], EMPTY, file=True), turn([ASKED, NO_WORDS], EMPTY, file=True, home="without a record")]
        everyone = FROM_RECORD + ONCE + FILES + [t for t, _ in ENDS] + SAME
        for label in os.environ.get("ONLY_FORM", "").split("|") if os.environ.get("ONLY_FORM") else first.LINES:
            with self.subTest(label):
                d = self.form(label)
                before = in_tree(d, everyone)
                self.assertEqual(run(d).returncode, 0)
                after = in_tree(d, everyone)
                texts = lambda got: [e["delta"] for e in first.said(got["body"]) if e["type"] == "TEXT_MESSAGE_CONTENT"]
                kinds = lambda got: [e["type"] for e in first.said(got["body"])]
                for i, (what, old, new) in enumerate(zip(everyone, before, after)):
                    with self.subTest(turn=what):
                        self.assertNotIn("example.test", json.dumps(new))               # Hermes's own words, nowhere, the log included
                        self.assertEqual(new["prompts"], 1, "sent once, a repeated run included")
                        if what in FROM_RECORD:
                            self.assertIn("RUN_ERROR", kinds(old))
                            self.assertEqual(([text.split("\n\n![Screenshot](data:image/png")[0] for text in texts(new)], kinds(new)[-1]), ([THE_ANSWER], "RUN_FINISHED"))
                            self.assertEqual("chart.png" in new["body"] or "data:image/png" in new["body"], bool(what.get("file")))
                            self.assertEqual(sum("reply from the Hermes record" in line for line in new["log"]), 1)
                        elif what in ONCE:
                            self.assertEqual((texts(new), kinds(new).count("TEXT_MESSAGE_START"), kinds(new)[-1]), ([THE_ANSWER], 1, "RUN_FINISHED"))
                        elif what in FILES:
                            self.assertIn("RUN_ERROR", kinds(old))
                            self.assertEqual(kinds(new)[-1], "RUN_FINISHED")
                            self.assertEqual("TOOL_CALL_ARGS" in kinds(new), "agent_files.send_file_events(" in (d / "bridge.py").read_text())
                            self.assertTrue([] == texts(new) or texts(new)[0].startswith("![Screenshot](data:image/png"), texts(new))
                            self.assertTrue(texts(new) or "chart.png" in new["body"])
                        elif i < len(everyone) - len(SAME):
                            errors = [e for e in first.said(new["body"]) if e["type"] == "RUN_ERROR"]
                            said = next(text for t, text in ENDS if t is what)
                            self.assertEqual((len(errors), texts(new)), (1, []))
                            self.assertIn('data:{"type":"RUN_ERROR"', new["body"].replace(" ", ""))
                            self.assertEqual(CHECK.sub("", errors[0]["message"]), said)
                            self.assertTrue(CHECK.search(errors[0]["message"]))
                            self.assertEqual(new["row"], "uncertain")
                            self.assertGreater(old["took"], 1.9)                        # today: the whole time
                            self.assertLess(new["took"], 1.2)
                        else:
                            self.assertEqual((new["status"], new["body"]), (old["status"], old["body"]))
                            if what.get("home"): self.assertEqual(sum("Hermes record unavailable" in line for line in new["log"]), what["screen"] != SHOWN)
                        if what.get("again"):                                           # the same run once more: the same answer, or "already submitted"
                            repeated = {"body": new["again"]}
                            if what in FILES and not texts(new):                        # a repeat never carries the files again, it names them
                                self.assertTrue(texts(repeated)[0].strip().startswith("(Files sent with this reply: chart.png"), texts(repeated))
                                continue
                            self.assertEqual(texts(repeated), texts(new))
                            if not texts(new): self.assertRegex(new["again"], "(is|was) already submitted or (is )?uncertain")

    def test_the_switch_for_an_answer_without_markers(self):
        """Which answers count is tested on the record itself (test_hermes_record.py); here: the switch, the second look, the ledger."""
        turn = lambda *rows, **more: {"screen": ONLY_PROMPT, "record": [ASKED, *rows], "again": True, "recovery": 0.3, **more}
        ROSE = says("Revenue rose.")
        DELIVERED = [turn(ROSE), turn(TOOL, RESULT, ROSE, file=True), turn(says("{B}\nRevenue rose.")), turn(ROSE, record_at=3),
                     turn(says("An answer that looks finished."), then=[TOOL, RESULT, ROSE])]              # Hermes sent its agent on after it
        NEVER = [turn(NO_WORDS), turn(says("Revenue rose.\n{B}\n{E}")), turn(TOOL, RESULT), turn(ROSE, recovery=0), turn(ROSE, then=[{"role": "user", "content": "more"}]),
                 turn(ROSE, off="switch"), turn(ROSE, agent="claude"), turn(ROSE, status="working", recovery=0), turn(says(NOT_PROCESSED)), turn(says("An answer that looks finished."), then=[TOOL])]
        ERROR = "got your message, but its reply couldn't be fetched"
        for label in ("c6bbd1d before its update", "20a4409"):
            d = self.form(label); self.assertEqual(run(d).returncode, 0)
            for switch, delivered in (("1", DELIVERED), ("0", []), ("", []), ("true", []), (None, [])):
                never = NEVER + DELIVERED if switch == "0" else DELIVERED[:1] if switch != "1" else NEVER
                with self.subTest(label, switch=switch):
                    got = in_tree(d, delivered + never + [turn(WORDS), turn(FAILED)], **({} if switch is None else {"OPENBOT_BRIDGE_HERMES_WITHOUT_MARKERS": switch}))
                    *got, words, failed = got
                    for what, g in zip(delivered + never, got):
                        with self.subTest(turn=what):
                            texts = [e["delta"] for e in first.said(g["body"]) if e["type"] == "TEXT_MESSAGE_CONTENT"]
                            if what in delivered:
                                self.assertEqual([t.split("\n\n![Screenshot](data:image/png")[0] for t in texts], ["Revenue rose."])
                                self.assertEqual((g["row"], sum("reply_source=transcript_unmarked" in line for line in g["log"])), ("finished", 1))
                                self.assertEqual("chart.png" in g["body"] or "data:image/png" in g["body"], bool(what.get("file")))
                            else:
                                self.assertEqual((texts, ERROR in g["body"], g["row"]), ([], True, "uncertain"))
                    self.assertIn("Revenue rose.", words["body"])
                    self.assertIn("reply_source=transcript request", " ".join(words["log"]))
                    self.assertIn("Hermes run did not complete (TurnIncomplete).", failed["body"])

    def test_a_very_long_answer_is_cut_as_one_from_a_transcript(self):
        d = self.form("c6bbd1d before its update"); self.assertEqual(run(d).returncode, 0)
        (got,) = in_tree(d, [{"screen": ONLY_PROMPT, "record": [ASKED, says("{B}\n" + "line\n" * 500 + "{E}")]}])
        (text,) = [e["delta"] for e in first.said(got["body"]) if e["type"] == "TEXT_MESSAGE_CONTENT"]
        self.assertEqual((text.count("line\n"), text.endswith("on the agent's own screen in Herdr.)")), (200, True))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "play":
        print(json.dumps(play(sys.argv[2], json.loads(sys.argv[3]))))
    else:
        unittest.main()

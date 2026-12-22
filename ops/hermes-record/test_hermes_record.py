"""How one request's round ended, from a Hermes agent's own record (hermes_record.py). Every record here is made up."""
import os
import sqlite3
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermes_record
from hermes_record import Unavailable, ending, home_of

# The columns this module reads and a few more, in Hermes 1.0.6's own order and types.
LAYOUT = """CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT,
  tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL NOT NULL, finish_reason TEXT, active INTEGER NOT NULL DEFAULT 1,
  api_content TEXT, display_kind TEXT, display_metadata TEXT)"""
MINE, OTHER = "A1B2C3D4E5F60718", "0F0F0F0F0F0F0F0F"
NOT_PROCESSED = "Your request was not processed. Send it again if you still want me to carry it out."
INCOMPLETE = "This turn did not complete. Some actions may already have run; verify their effects before resending."
CALL = '[{"id": "c1", "function": {"name": "terminal", "arguments": "{}"}}]'


def asks(marker=MINE, before="", after=" the chart please"):
    return {"role": "user", "content": f"{before}[OpenBot pilot request {marker}]{after}"}


def says(text, **more):
    return {"role": "assistant", "content": text, "finish_reason": "stop", **more}


def closes(text, **more):
    return {"role": "assistant", "content": text, "display_kind": "failed_turn", **more}


# Words for the person at a marker that isn't this request's own whole pair.
AT_A_MARKER = [f"OPENBOT_BEGIN_{OTHER}\nRevenue rose.\nOPENBOT_END_{OTHER}", f"OPENBOT_BEGIN_{OTHER}\nRevenue rose.\nOPENBOT_END_{MINE}", f"OPENBOT_BEGIN_{MINE}\nRevenue rose.",
               f"Revenue rose.\nOPENBOT_END_{MINE}", "OPENBOT_BEGIN\nRevenue rose.\nOPENBOT_END", f"OPENBOT_BEGIN_{MINE[:8]}\nRevenue rose.\nOPENBOT_END_{MINE[:8]}",
               f"OPENBOT_BEGIN_{MINE}9\nRevenue rose.\nOPENBOT_END_{MINE}9", f"OPENBOT_BEGIN_{MINE}\nOPENBOT_END_{OTHER}", f"OPENBOT_BEGIN_{MINE}\nOPENBOT_END_{MINE}9",
               f"OPENBOT_BEGIN_{MINE}\nOPENBOT_BEGIN_{MINE}\nOPENBOT_END_{MINE}\nRevenue rose.\nOPENBOT_END_{MINE}", f"openbot_begin_{MINE.lower()}\nRevenue rose.\nopenbot_end_{MINE.lower()}"]
TOOL, RESULT = {"role": "assistant", "content": "", "tool_calls": CALL, "finish_reason": "tool_calls"}, {"role": "tool", "content": "ok"}


class HermesRecordTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.home, self.now = Path(tmp.name), time.time()
        self.db = sqlite3.connect(self.home / "state.db", isolation_level=None); self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode = WAL"); self.db.execute(LAYOUT)
        hermes_record._known.clear()

    def write(self, *rows, session="s1", at=None):
        for row in rows:
            row = {"session_id": session, "timestamp": at or time.time(), **row}
            self.db.execute(f"INSERT INTO messages ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))

    def end(self, marker=MINE):
        return ending(self.home, marker, self.now)

    def test_a_finished_answer(self):
        text = f"OPENBOT_BEGIN_{MINE}\nHere it is.\nOPENBOT_END_{MINE}"
        self.write(asks(), TOOL, RESULT, says(text))
        self.assertEqual(self.end(), ("answered", text))

    def test_a_finished_round_without_a_word_only_with_proof(self):
        begin, end = f"OPENBOT_BEGIN_{MINE}", f"OPENBOT_END_{MINE}"
        empty, words = f"{begin}\n{end}", f"{begin}\nRevenue rose.\n{end}"
        working = {**TOOL, "content": "I'll make the chart now."}
        for rows in ([says(empty)], [TOOL, RESULT, says(empty)], [working, RESULT, says(f"\n{begin}{end}\n")], [{**TOOL, "content": empty}, RESULT, says(empty)]):
            with self.subTest(rows=rows):
                self.db.execute("DELETE FROM messages"); self.write(asks(), *rows)
                self.assertEqual(self.end(), ("said-nothing", ""))
        for rows in ([says("Revenue rose.\n" + empty)], [says(empty + "\nRevenue rose.")], [{**TOOL, "content": words}, RESULT, says(empty)], [TOOL, RESULT, says("Revenue rose."), says(empty)],
                     [says("")], [says(f"OPENBOT_BEGIN_{OTHER}\nOPENBOT_END_{OTHER}")], [says(begin)], [says(empty + words)], [says(empty + "9")],
                     *([{**TOOL, "content": text}, RESULT, says(empty)] for text in AT_A_MARKER)):
            with self.subTest(rows=rows):
                self.db.execute("DELETE FROM messages"); self.write(asks(), *rows)
                self.assertEqual(self.end(), ("answered", rows[-1]["content"]))
        self.db.execute("DELETE FROM messages"); self.write(asks(), {**TOOL, "content": empty}, RESULT)
        self.assertIsNone(self.end())

    def test_large_results_of_tools_are_not_read(self):
        text = f"OPENBOT_BEGIN_{MINE}\nHere it is.\nOPENBOT_END_{MINE}"
        self.write(asks(), *[{**TOOL, "tool_calls": CALL + " " * 200_000}, {"role": "tool", "content": "x" * 200_000}] * 60, says(text))
        tracemalloc.start(); self.addCleanup(tracemalloc.stop)
        self.assertEqual(self.end(), ("answered", text))
        self.assertLess(tracemalloc.get_traced_memory()[1], 2_000_000)          # of 24 MB

    def test_hermes_closed_the_round(self):
        # The first one is also what stands there when Hermes let Codex run the round, and Codex was cut off in the middle of its first
        # command: a command only gets a row once it has finished. So "not processed" and no tool are no proof that nothing was done.
        for rows in ([closes(NOT_PROCESSED)], [TOOL, RESULT, closes(INCOMPLETE)], [TOOL, RESULT, closes(NOT_PROCESSED)], [says("Working on it."), closes(NOT_PROCESSED)], [closes(INCOMPLETE)],
                     [closes("An automated delivery was interrupted and was not run again.")], [closes("Another wording of a later version.")], [closes("")]):
            with self.subTest(rows=rows):
                self.db.execute("DELETE FROM messages"); self.write(asks(), *rows)
                self.assertEqual(self.end(), ("incomplete", ""))

    def test_an_agent_that_writes_the_same_words_has_answered(self):
        for text in (NOT_PROCESSED, INCOMPLETE):
            self.db.execute("DELETE FROM messages"); self.write(asks(), says(text))
            self.assertEqual(self.end(), ("answered", text))

    def test_not_finished_or_not_certain(self):
        for rows in ([], [TOOL], [TOOL, RESULT], [says("Half of", finish_reason="length")], [says("Half of", finish_reason=None)], [says("x", tool_calls=CALL)], [says("x", display_kind="something new")],
                     [{"role": "tool", "content": NOT_PROCESSED}]):
            with self.subTest(rows=rows):
                self.db.execute("DELETE FROM messages"); self.write(asks(), *rows)
                self.assertIsNone(self.end())

    def test_only_this_requests_own_round(self):
        # Another request's, before and after it, in the same session and in another one at the same time.
        self.write(asks(OTHER), says("for someone else"))
        self.assertIsNone(self.end())
        self.write(asks(OTHER), session="s2")
        self.write(asks())
        self.write(says("for someone else"), session="s2")
        self.assertIsNone(self.end())
        self.write(says("mine"), {"role": "user", "content": "and now?"}, says("something later"))
        self.assertEqual(self.end(), ("answered", "mine"))
        self.assertEqual(ending(self.home, OTHER, self.now), ("answered", "for someone else"))

    def test_an_id_that_a_person_pasted_brings_nobodys_round(self):
        # The gateway looks for the id it made up for THIS request. Someone who quotes it, in their own words or a tool's, isn't it.
        self.write(asks(OTHER, after=f" what was [OpenBot pilot request {MINE}]{' ' * 300}?"), says("a private answer"))
        self.write({"role": "user", "content": "x" * 300 + f"[OpenBot pilot request {MINE}]"}, says("a private answer"))
        self.write({"role": "assistant", "content": f"[OpenBot pilot request {MINE}]", "finish_reason": "stop"}, {"role": "tool", "content": f"[OpenBot pilot request {MINE}]"}, says("a private answer"))
        self.assertIsNone(self.end())

    def test_nothing_from_before_the_request_was_sent(self):
        self.write(asks(), says("an old one"), at=self.now - 60)
        self.assertIsNone(self.end())

    def test_a_message_typed_into_the_running_round_does_not_end_it(self):
        self.write(asks(), TOOL, RESULT, {"role": "user", "content": "also this", "display_kind": "steer"}, says("both done"))
        self.assertEqual(self.end(), ("answered", "both done"))

    def test_another_layout_is_not_read_and_says_what_is_missing_once_per_file(self):
        for column in sorted(hermes_record.COLUMNS - {"id"}):
            with self.subTest(column=column), tempfile.TemporaryDirectory() as tmp:
                with sqlite3.connect(Path(tmp) / "state.db") as db: db.execute(LAYOUT.replace(f" {column} ", f" x_{column} "))
                db.close()
                for _ in range(2):
                    with self.assertRaisesRegex(Unavailable, f"another layout, without: {column}$"): ending(Path(tmp), MINE, self.now)
        # Hermes was updated meanwhile: asked again, because the layout has changed.
        self.write(asks(), says("before"))
        self.assertEqual(self.end(), ("answered", "before"))
        self.db.execute("ALTER TABLE messages RENAME COLUMN finish_reason TO why_it_ended")
        with self.assertRaisesRegex(Unavailable, "finish_reason"): self.end()

    def test_no_record_or_not_this_users_own_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Unavailable): ending(Path(tmp), MINE, self.now)
            self.assertEqual(os.listdir(tmp), [])                                           # never made by looking
            (Path(tmp) / "state.db").symlink_to(self.home / "state.db")
            with self.assertRaises(Unavailable): ending(Path(tmp), MINE, self.now)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "state.db").write_bytes(b"this is no database " * 100)
            with self.assertRaises(Unavailable): ending(Path(tmp), MINE, self.now)

    def test_looking_never_holds_up_or_changes_hermes(self):
        self.write(asks()); before = (self.home / "state.db").read_bytes()
        stop, waits, looked = threading.Event(), [], []

        def look():
            while not stop.is_set():
                try: looked.append(ending(self.home, MINE, self.now))
                except Unavailable as exc: looked.append(str(exc))
        threads = [threading.Thread(target=look) for _ in range(4)]
        for t in threads: t.start()
        try:
            for i in range(300):
                t0 = time.monotonic(); self.write({"role": "tool", "content": "y" * 2000}); waits.append(time.monotonic() - t0)
                if i % 50 == 0: self.db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            self.write(says("done"))
        finally:
            time.sleep(0.05); stop.set(); [t.join() for t in threads]
        self.assertLess(max(waits), 0.5)
        self.assertEqual((self.end(), looked[-1]), (("answered", "done"), ("answered", "done")))
        self.assertEqual({x for x in looked if x is not None and not isinstance(x, tuple)}, set())
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(before[:16], (self.home / "state.db").read_bytes()[:16])

    def test_a_writer_that_holds_the_record_gives_no_answer_yet_within_half_a_second(self):
        self.write(asks(), says("done"))
        self.db.execute("PRAGMA journal_mode = DELETE"); self.db.execute("BEGIN EXCLUSIVE")
        t0 = time.monotonic()
        with self.assertRaises(Unavailable): self.end()
        self.assertLess(time.monotonic() - t0, 1)
        self.db.execute("ROLLBACK")
        self.assertEqual(self.end(), ("answered", "done"))

    def test_a_large_record_is_looked_through_quickly_and_only_its_newest_part(self):
        self.db.execute("BEGIN")
        self.db.executemany("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('old', 'user', ?, ?)", [("z" * 500, self.now)] * 60_000)
        self.db.execute("COMMIT")
        self.write(asks(), says("done"))
        t0 = time.monotonic(); self.assertEqual(self.end(), ("answered", "done")); self.assertLess(time.monotonic() - t0, 0.4)


class WithoutMarkersTests(unittest.TestCase):
    """A finished answer whose agent forgot this request's markers. The letters are the conditions it was allowed under."""
    write, end = HermesRecordTests.write, HermesRecordTests.end

    def setUp(self):
        HermesRecordTests.setUp(self)
        self.db.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        self.layout(35)

    def layout(self, number):
        self.db.execute("DELETE FROM schema_version"); self.db.execute("INSERT INTO schema_version VALUES (?)", (number,))

    def expect(self, want, *rows):
        """`want`: the words that may be delivered; None when they may not, whatever else is said about the round."""
        with self.subTest(rows=rows):
            self.db.execute("DELETE FROM messages"); self.write(*rows)
            got = self.end()
            self.assertEqual(got[1] if got and got[0] == "unmarked" else None, want)

    def test_the_answer_that_ended_this_requests_round(self):
        self.expect("Revenue rose.", asks(), says("Revenue rose."))
        self.expect("Revenue rose.", asks(), {**TOOL, "content": "I'll look."}, RESULT, says("Revenue rose."))
        self.expect("I've started it. More in an hour.", asks(), says("I've started it. More in an hour."))         # an interim note as well
        self.expect("mine", asks(OTHER), says("for someone else"), asks(), says("mine"))
        self.expect("mine", asks(OTHER), TOOL, closes(INCOMPLETE), asks(), says("mine"))

    def test_a_never_another_persons_round(self):
        quoted = asks(OTHER, after=f" what did you say to [OpenBot pilot request {MINE}]?")
        self.expect(None, quoted, says("a private answer"))
        self.expect(None, {"role": "user", "content": f"x [OpenBot pilot request {OTHER}] [OpenBot pilot request {MINE}]"}, says("a private answer"))
        self.expect(None, asks(OTHER), says("a private answer"))
        self.expect("mine", quoted, says("a private answer"), asks(), says("mine"))
        self.expect("mine", asks(), says("mine"))
        self.write(asks(OTHER), says("a private answer"), session="s2")                                         # in another conversation, later
        self.assertEqual(self.end(), ("unmarked", "mine"))

    def test_a_not_even_when_hermes_compressed_the_conversation_in_the_middle(self):
        # As Hermes 1.0.6 wrote it: behind the round's beginning a summary, as a person's message without a mark, and then copies. The copy of this request
        # stands right in front of the answer to the one before, or of Hermes's closing line for it, which has lost its mark in the copy.
        summary, now = {"role": "user", "content": "[CONTEXT COMPACTION] Earlier turns were compacted into this summary."}, time.time()
        marked = lambda marker, text: says(f"OPENBOT_BEGIN_{marker}\n{text}\nOPENBOT_END_{marker}")
        for earlier in (marked(OTHER, "a private answer"), says("a private answer"), {"role": "assistant", "content": NOT_PROCESSED}, closes(NOT_PROCESSED)):
            for later in ([], [marked(MINE, "mine")], [says("mine")]):
                with self.subTest(earlier=earlier, later=later):
                    self.db.execute("DELETE FROM messages"); self.write(asks(), TOOL, RESULT, summary, asks(), earlier, *later, at=now)
                    self.assertIsNone(self.end())

    def test_b_exactly_one_persons_message(self):
        steer = {"role": "user", "content": "also the costs", "display_kind": "steer"}
        more = {"role": "user", "content": "also the costs"}
        self.expect(None, asks(), TOOL, RESULT, steer, says("Both."))                                            # typed into it
        for piece in ({"role": "assistant", "content": "Reven"}, {"role": "assistant", "content": "", "display_kind": "hidden"}):
            self.expect(None, asks(), piece, more, says("Both."))                                               # "redirected" into it
            self.expect(None, asks(OTHER), piece, asks(), says("Both."))                                        # and this one into another's
        self.expect(None, asks(OTHER), TOOL, RESULT, asks(), says("Both."))
        self.expect(None, asks(OTHER), asks(), says("Both."))
        self.expect(None, asks(), says("Mine."), more)                                                         # queued behind it, or the next one
        self.expect(None, asks(), says("Mine."), more, says("The costs."))

    def test_c_never_text_between_steps(self):
        self.expect(None, asks(), {**TOOL, "content": "Revenue rose, I think."})
        self.expect(None, asks(), {**TOOL, "content": "Revenue rose, I think."}, RESULT)
        self.expect(None, asks(), says("Revenue rose, I think."), TOOL)                                         # Hermes sent it on after an answer
        self.expect(None, asks(), says("Revenue rose, I think."), TOOL, RESULT)
        self.expect("Costs rose.", asks(), says("Revenue rose, I think."), TOOL, RESULT, says("Costs rose."))
        for text in (*AT_A_MARKER, f"OPENBOT_BEGIN_{MINE}\nRevenue rose.\nOPENBOT_END_{MINE}"):                    # nor may words for the person be passed over
            self.expect(None, asks(), {**TOOL, "content": text}, RESULT, says("Done."))
        self.expect("Done.", asks(), {**TOOL, "content": f"OPENBOT_BEGIN_{MINE}\nOPENBOT_END_{MINE}"}, RESULT, says("Done."))
        self.expect(None, asks(), says("Revenue ro", finish_reason="length"))
        self.expect(None, asks(), says("Revenue ro", finish_reason="interrupted"))
        self.expect(None, asks(), says("Revenue rose.", display_kind="hidden"))

    def test_d_never_an_error_or_hermess_own_line(self):
        self.expect(None, asks(), {"role": "assistant", "content": "API call failed: someone@example.test"})       # Hermes's own text has no finish_reason
        for line in (NOT_PROCESSED, INCOMPLETE, "An automated delivery was interrupted and was not run again."):
            self.expect(None, asks(), closes(line))
            self.expect(None, asks(), {"role": "assistant", "content": line})                                    # as older versions wrote it
            self.expect(None, asks(), says(line))
            self.expect(None, asks(), says(f"  {line} Sorry."))
        self.expect(None, asks(), closes(INCOMPLETE), says("Revenue rose."))

    def test_e_what_is_left_of_a_marker_is_taken_off(self):
        begin, end = f"OPENBOT_BEGIN_{MINE}", f"OPENBOT_END_{MINE}"
        for text in (f"{begin}\nRevenue rose.", f"Revenue rose.\n{end}", f"{begin} Revenue rose.", f"Revenue rose. {end}", f"`{begin}`\n\nRevenue rose.\n\n**OPENBOT_END**", "OPENBOT_BEGIN_A1B2\nRevenue rose.",
                     f"{end}\nRevenue rose.\n{begin}", f"[OpenBot pilot request {MINE}]\nRevenue rose.", "Revenue rose.\n<your response>", f"openbot_begin_{MINE.lower()}\nRevenue rose.\nopenbot_end_{MINE.lower()}",
                     f"A note.\nOPENBOT_BEGIN_{OTHER}\nRevenue rose.\nOPENBOT_END_{OTHER}\nDone."):
            self.expect("Revenue rose.", asks(), says(text))
        self.expect("Revenue rose.\n\n    code\n\nCosts fell.  \nDone.", asks(), says(f"Revenue rose.\n\n    code\n\nCosts fell.  \nDone.\n{end}"))
        for text in ("", "  \n", begin, f"{end}\n{begin}", "<your response>", f"OPENBOT_BEGIN_{OTHER}\nOPENBOT_END_{OTHER}", f"Revenue rose.\n{begin}\n{end}"): self.expect(None, asks(), says(text))

    def test_f_an_older_or_unreadable_record_is_as_before(self):
        rows = asks(), says("Revenue rose.")
        for number in (34, 30, 0, None, "x"):
            with self.subTest(number=number):
                self.db.execute("DROP TABLE schema_version"); self.db.execute("CREATE TABLE schema_version (version)"); self.layout(number)
                self.expect(None, *rows)
        self.db.execute("DROP TABLE schema_version"); self.expect(None, *rows)
        self.db.execute("CREATE TABLE schema_version (version)"); self.layout(36); self.expect("Revenue rose.", *rows)
        self.db.execute("ALTER TABLE messages RENAME COLUMN display_kind TO kind")
        with self.assertRaises(Unavailable): self.end()

    def test_with_markers_nothing_changes(self):
        for text in (f"OPENBOT_BEGIN_{MINE}\nRevenue rose.\nOPENBOT_END_{MINE}", f"Revenue rose.\nOPENBOT_BEGIN_{MINE}\nOPENBOT_END_{MINE}"):
            self.db.execute("DELETE FROM messages"); self.write(asks(), says(text))
            self.assertEqual(self.end(), ("answered", text))


class HomeTests(unittest.TestCase):
    def proc(self, **environments):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        for pid, env in environments.items():
            (Path(tmp.name) / pid[1:]).mkdir(); (Path(tmp.name) / pid[1:] / "environ").write_bytes(env)
        return Path(tmp.name)

    def test_the_home_its_own_processes_name(self):
        info = {"foreground_processes": [{"pid": 1, "argv": ["python3"]}, {"pid": 2, "argv": ["node"]}, {"pid": 9}]}
        self.assertEqual(home_of(info, self.proc(p1=b"HOME=/home/x\0", p2=b"A=1\0HERMES_HOME=/h/one\0B=2")), Path("/h/one"))
        for bad in ({"p1": b"HOME=/home/x\0"}, {"p1": b"HERMES_HOME=/h/one\0", "p2": b"HERMES_HOME=/h/two\0"}, {"p1": b"HERMES_HOME=relative\0"}, {"p1": b"HERMES_HOME=\0"}, {}):
            with self.subTest(bad=bad), self.assertRaises(Unavailable): home_of(info, self.proc(**bad))
        for info in ({}, {"foreground_processes": None}, {"foreground_processes": ["x", {"pid": "1"}]}):
            with self.subTest(info=info), self.assertRaises(Unavailable): home_of(info, self.proc(p1=b"HERMES_HOME=/h/one\0"))


if __name__ == "__main__":
    unittest.main()

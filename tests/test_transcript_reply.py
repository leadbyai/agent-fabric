"""The reply fallback: a Claude Code agent's reply read from its own session transcript."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import transcript_reply as tr  # noqa: E402

ID = "0123456789ABCDEF"
OTHER = "FEDCBA9876543210"


def prompt(marker=ID, text="Please check the build."):
    return {"type": "user", "isSidechain": False, "origin": {"kind": "human"},
            "message": {"role": "user", "content": f"[OpenBot pilot request {marker}]\n{text}\n\n"
                        f"enclose your final response between these exact lines:\n"
                        f"OPENBOT_BEGIN_{marker}\n<your response>\nOPENBOT_END_{marker}\n"}}


def says(text):
    return {"type": "assistant", "isSidechain": False,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def calls(tool, ident="toolu_1"):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ident, "name": tool,
                                                          "input": {}}]}}


def result(ident="toolu_1", content="ok"):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ident,
                                                     "content": content}]}}


END = {"type": "system", "subtype": "turn_duration", "isMeta": False}


def marked(text, marker=ID):
    return f"OPENBOT_BEGIN_{marker}\n{text}\nOPENBOT_END_{marker}"


class Replies(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "session.jsonl"

    def write(self, *entries):
        self.path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")

    def test_the_marked_reply_without_its_markers(self):
        self.write(prompt(), says("Checking."), calls("Bash"), result(), says(marked("All green.")), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False), "All green.")

    def test_a_reply_with_another_requests_marker_is_still_found(self):
        self.write(prompt(), says(marked("Done, the profile is set up.", OTHER)), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False), "Done, the profile is set up.")

    def test_a_wrong_id_pair_delivers_only_its_inside(self):
        text = ("Internal note: checked the other host first.\n" + marked("The profile is ready.", OTHER) +
                "\nAfterwards: remember to tidy the scratch folder.")
        self.write(prompt(), says(text), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False), "The profile is ready.")

    def test_no_markers_at_all_delivers_the_whole_final_text(self):
        self.write(prompt(), says("Line one.\n\n- item a\n- item b"), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False), "Line one.\n\n- item a\n- item b")

    def test_a_message_queued_mid_turn_does_not_end_the_turn(self):
        # A message sent while the agent works is stored as a queue operation and an attachment, not a
        # person's entry, so the turn goes on and its final text is the reply.
        queued = [{"type": "queue-operation", "operation": "enqueue", "content": "one more thing"},
                  {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "one more thing"}}]
        self.write(prompt(), says("Interim: starting the checks."), *queued, calls("Bash"), result(),
                   says(marked("Final: all checks pass.")), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False), "Final: all checks pass.")

    def test_a_reply_with_no_markers_after_a_question_answered_mid_turn(self):
        self.write(prompt(), calls("AskUserQuestion", "toolu_q"), result("toolu_q", "User answered: yes"),
                   says("Recorded your approval; it is in place now."), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False),
                         "Recorded your approval; it is in place now.")

    def test_an_image_bearing_prompt(self):
        image_note = {"type": "user", "isMeta": True,
                      "message": {"content": "[Image: original 1440x2915, displayed at 988x2000.]"}}
        self.write(prompt(text="Here is a screenshot."), calls("Read"), result(content=[{"type": "image"}]),
                   image_note, says("Looking at the layout."), calls("Bash", "toolu_2"), result("toolu_2"),
                   says(marked("The header scrolls because the composer grows.")), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=False),
                         "The header scrolls because the composer grows.")

    def test_two_requests_back_to_back_each_get_their_own_reply(self):
        self.write(prompt(ID, "first"), says(marked("First answer.", ID)), END,
                   prompt(OTHER, "second"), says(marked("Second answer.", OTHER)), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=True), "First answer.")
        self.assertEqual(tr.reply_for(self.path, OTHER, pane_idle=True), "Second answer.")

    def test_never_mid_turn(self):
        self.write(prompt(), says("Still working on it."))
        self.assertIsNone(tr.reply_for(self.path, ID, pane_idle=False))
        # Idle with no end record: unmarked text is never taken from a turn that may still be running.
        self.assertIsNone(tr.reply_for(self.path, ID, pane_idle=True))
        # A marked reply is, once the pane is idle (the turn was interrupted after the reply).
        self.write(prompt(), says(marked("The answer.")), says("Tidying up."))
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=True), ("The answer.", "transcript"))

    def test_sources(self):
        # Marked present: the marked reply wins and is recorded as "transcript".
        self.write(prompt(), says(marked("Marked answer.")), END)
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False), ("Marked answer.", "transcript"))
        # No pair, finished turn: the final text, recorded as "transcript_unmarked".
        self.write(prompt(), says("Working."), calls("Bash"), result(), says("Final summary."), END)
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False),
                         ("Final summary.", "transcript_unmarked"))
        # The next person's entry also ends the turn.
        self.write(prompt(), says("Final summary."), {"type": "user", "message": {"content": "next"}})
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False),
                         ("Final summary.", "transcript_unmarked"))
        # Still running: stays waiting, idle or not.
        self.write(prompt(), says("Working."), calls("Bash"), result())
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=False))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True))

    def test_a_mid_turn_compaction_is_not_a_turn_end(self):
        boundary = {"type": "system", "subtype": "compact_boundary"}
        summary = {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
                   "message": {"content": "This session is being continued from a previous conversation..."}}
        # Compacted mid-turn and still working afterwards: nothing is taken, idle or not.
        self.write(prompt(), says("Checking the hub."), calls("Bash"), result(), boundary, summary,
                   says("Still going."), calls("Bash", "toolu_2"))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=False))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True))
        # The marked reply after the compaction, then the turn end: that reply, not the earlier text.
        self.write(prompt(), says("Checking the hub."), calls("Bash"), result(), boundary, summary,
                   says(marked("The hub is connected.")), END)
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False),
                         ("The hub is connected.", "transcript"))
        # Unmarked: the final text after the compaction, never the pre-compaction progress line.
        self.write(prompt(), says("Checking the hub."), boundary, summary, says("All connected."), END)
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False),
                         ("All connected.", "transcript_unmarked"))

    def test_a_marked_reply_mid_turn_wins_over_a_later_unmarked_summary(self):
        self.write(prompt(), says(marked("The real answer.")), calls("Bash"), result(),
                   says("Summary of other work."), END)
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False), ("The real answer.", "transcript"))

    def test_a_later_turn_is_never_taken_for_the_reply(self):
        notification = {"type": "user", "isMeta": True, "message": {"content": "background task finished"}}
        self.write(prompt(), says(marked("The answer.")), END, notification, says("Background note."), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=True), "The answer.")

    def test_a_later_message_quoting_the_id_is_not_the_request(self):
        quote = {"type": "user", "message": {"content": f"Why did [OpenBot pilot request {ID}] fail?"}}
        self.write(prompt(), says(marked("Original answer.")), END, quote, says("Investigating."), END)
        self.assertEqual(tr.reply_for(self.path, ID, pane_idle=True), "Original answer.")

    def test_no_request_no_reply(self):
        self.write(prompt(OTHER), says("Other."), END)
        self.assertIsNone(tr.reply_for(self.path, ID, pane_idle=True))

    def test_a_giant_reply_is_cut_like_a_marked_one(self):
        self.write(prompt(), says(marked("\n".join(f"line {n}" for n in range(1000)))), END)
        reply = tr.reply_for(self.path, ID, pane_idle=False)
        self.assertTrue(reply.endswith(tr.CUT_NOTE))
        self.assertEqual(len(reply[: -len(tr.CUT_NOTE)].splitlines()), tr.MAX_REPLY_LINES)
        self.write(prompt(), says("x" * (tr.MAX_REPLY_CHARS * 2)), END)
        self.assertLessEqual(len(tr.reply_for(self.path, ID, pane_idle=False)),
                             tr.MAX_REPLY_CHARS + len(tr.CUT_NOTE))

    def test_unreadable_transcript_is_unavailable(self):
        with self.assertRaises(tr.Unavailable):
            tr.reply_for(Path(self.tmp.name) / "missing.jsonl", ID, pane_idle=True)


class SettledTurnEnd(unittest.TestCase):
    """With the pane seen settled idle after the submission, the model's own end of turn ends the turn."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "session.jsonl"

    def write(self, *entries):
        self.path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")

    @staticmethod
    def ends(text, stop="end_turn"):
        entry = says(text)
        entry["message"]["stop_reason"] = stop
        return entry

    def test_an_end_of_turn_text_without_a_turn_end_record(self):
        self.write(prompt(), calls("Bash"), result(), self.ends("All checks pass."))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True))
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False, settled=True),
                         ("All checks pass.", "transcript_unmarked"))
        self.assertFalse(tr.turn_running(self.path, ID))

    def test_interim_text_before_a_tool_call_is_never_the_reply(self):
        self.write(prompt(), self.ends("Let me check the logs.", "tool_use"), calls("Bash"))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True, settled=True))
        self.assertTrue(tr.turn_running(self.path, ID))
        # Text ending in tool_use with the call still to be written is not the end either.
        self.write(prompt(), self.ends("Let me check the logs.", "tool_use"))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True, settled=True))
        self.assertTrue(tr.turn_running(self.path, ID))

    def test_a_marked_reply_still_wins(self):
        self.write(prompt(), self.ends(marked("The marked answer.")))
        self.assertEqual(tr.reply_and_source(self.path, ID, pane_idle=False, settled=True),
                         ("The marked answer.", "transcript"))

    def test_text_before_the_request_is_never_taken(self):
        earlier = {"type": "user", "message": {"content": "An earlier question"}}
        self.write(earlier, self.ends("The earlier answer."), END, prompt())
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True, settled=True))
        self.assertTrue(tr.turn_running(self.path, ID))
        # Another request's turn is not this one's either.
        self.write(prompt(OTHER), self.ends("Answer for the other request."))
        self.assertIsNone(tr.reply_and_source(self.path, ID, pane_idle=True, settled=True))
        self.assertIsNone(tr.turn_running(self.path, ID))  # not found: unknown, never "ended"

    def test_an_ended_turn_is_not_running(self):
        self.write(prompt(), says("Working."), calls("Bash"), result(), END)
        self.assertFalse(tr.turn_running(self.path, ID))


class Location(unittest.TestCase):
    """The pane's own transcript, found from its own process and never by searching."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.proc = root / "proc"
        self.config = root / "config"
        self.cwd = "/work/my.project"
        self.sid = "11111111-2222-3333-4444-555555555555"
        (self.proc / "4242").mkdir(parents=True)
        (self.proc / "4242" / "environ").write_bytes(
            b"PATH=/usr/bin\0HOME=/home/agent\0CLAUDE_CONFIG_DIR=" + str(self.config).encode() + b"\0")
        (self.config / "sessions").mkdir(parents=True)
        (self.config / "sessions" / "4242.json").write_text(
            json.dumps({"pid": 4242, "sessionId": self.sid, "cwd": self.cwd}))
        self.expected = self.config / "projects" / "-work-my-project" / f"{self.sid}.jsonl"
        self.expected.parent.mkdir(parents=True)
        self.expected.write_text("")
        self.info = {"foreground_processes": [{"argv": ["claude", "--flag"], "name": "claude", "pid": 4242,
                                               "cwd": self.cwd}]}

    def test_from_the_process_config_dir_and_session_record(self):
        self.assertEqual(tr.transcript_path(self.info, proc=self.proc), self.expected)
        self.assertEqual(tr.transcript_path(self.info, self.sid, proc=self.proc), self.expected)

    def test_the_project_name_is_claude_codes(self):
        self.assertEqual(tr.project_dir_name("/home/a/projects/x.y_z"), "-home-a-projects-x-y-z")

    def test_not_a_claude_pane(self):
        codex = {"foreground_processes": [{"argv": ["codex"], "name": "codex", "pid": 4242, "cwd": self.cwd}]}
        with self.assertRaises(tr.Unavailable):
            tr.transcript_path(codex, proc=self.proc)

    def test_a_session_id_that_disagrees_with_herdrs_is_refused(self):
        with self.assertRaises(tr.Unavailable):
            tr.transcript_path(self.info, "99999999-2222-3333-4444-555555555555", proc=self.proc)

    def test_missing_or_symlinked_transcript(self):
        self.expected.unlink()
        with self.assertRaises(tr.Unavailable):
            tr.transcript_path(self.info, proc=self.proc)
        other = Path(self.tmp.name) / "elsewhere.jsonl"
        other.write_text("")
        os.symlink(other, self.expected)
        with self.assertRaises(tr.Unavailable):
            tr.transcript_path(self.info, proc=self.proc)

    def test_default_config_dir_is_home_dot_claude(self):
        (self.proc / "4242" / "environ").write_bytes(b"HOME=" + str(Path(self.tmp.name) / "home").encode() + b"\0")
        home_config = Path(self.tmp.name) / "home" / ".claude"
        (home_config / "sessions").mkdir(parents=True)
        (home_config / "sessions" / "4242.json").write_text(json.dumps({"pid": 4242, "sessionId": self.sid}))
        target = home_config / "projects" / "-work-my-project" / f"{self.sid}.jsonl"
        target.parent.mkdir(parents=True)
        target.write_text("")
        self.assertEqual(tr.transcript_path(self.info, proc=self.proc), target)

    def test_unreadable_process(self):
        with self.assertRaises(tr.Unavailable):
            tr.transcript_path({"foreground_processes": [{"argv": ["claude"], "pid": 999, "cwd": "/x"}]},
                               proc=self.proc)


class AskingCall(unittest.TestCase):
    """Which tool call an MCP server's confirmation is about. Row shapes as Claude Code 2.1.358 writes them:
    "call-started" at once, the message with the call and its result often only when the call has ended."""

    SQL = "mcp__example__execute_sql"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "session.jsonl"
        self.helper = Path(self.tmp.name) / "session" / "subagents" / "agent-1.jsonl"

    def started(self, ident="toolu_1", name=SQL, query="DROP TABLE a;"):
        return {"type": "call-started", "toolUseId": ident, "name": name, "input": {"query": query}}

    def asks(self, ident="toolu_1", name=SQL, query="DROP TABLE a;"):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ident, "name": name,
                                                              "input": {"query": query}}]}}

    def asking(self, *entries, server="example"):
        self.path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
        return tr.asking_call(self.path, server)

    def test_the_one_call_that_was_sent(self):
        found = {"id": "toolu_1", "tool": "execute_sql", "input": {"query": "DROP TABLE a;"}}
        self.assertEqual(self.asking(prompt(), self.started()), (found, ("toolu_1",)))
        self.assertEqual(self.asking(prompt(), self.started(), self.asks()), (found, ("toolu_1",)))
        # After an earlier call of the same turn has ended.
        self.assertEqual(self.asking(prompt(), self.started("toolu_0", query="SELECT 1"), self.asks("toolu_0", query="SELECT 1"),
                                     result("toolu_0"), self.started())[0], found)

    def test_the_name_of_a_server_in_its_tools_names(self):
        for server, name in (("claude.ai Example Tools", "mcp__claude_ai_Example_Tools__run"),
                             ("claude.ai Example (EU)", "mcp__claude_ai_Example_EU__run"),
                             ("plugin:pack:db", "mcp__plugin_pack_db__run"), ("my-db", "mcp__my-db__run")):
            with self.subTest(server=server):
                self.assertEqual(self.asking(prompt(), self.started(name=name), server=server)[0]["tool"], "run")

    def test_anything_less_certain_is_no_call(self):
        rewritten = {"type": "attachment", "attachment": {
            "type": "hook_success", "hookName": f"PreToolUse:{self.SQL}", "hookEvent": "PreToolUse",
            "stdout": '{"hookSpecificOutput": {"updatedInput": {"query": "SELECT 2"}}}'}}
        moved = result("toolu_0", [{"type": "text", "text": 'MCP tool "execute_sql" is taking long and goes on in '
                                                            'the background as task b1.'}])
        for name, entries in {
            "nothing open": [prompt(), self.started(), self.asks(), result()],
            "not recorded as sent": [prompt(), self.asks()],
            "two sent": [prompt(), self.started(), self.started("toolu_2", query="DROP TABLE b;")],
            "two asked for, one sent": [prompt(), self.started(), self.asks(), self.asks("toolu_2")],
            "another tool open too": [prompt(), self.started(), self.asks("toolu_2", "Bash")],
            "another server": [prompt(), self.started(name="mcp__example_two__execute_sql")],
            "not an MCP tool": [prompt(), self.started(name="Bash")],
            "an earlier turn's call": [prompt(), self.started(), prompt(OTHER)],
            "recorded in two ways": [prompt(), self.started(), self.asks(query="SELECT 1")],
            "one goes on in the background": [prompt(), self.started("toolu_0"), moved, prompt(OTHER), self.started()],
            "a hook changes this tool's calls": [prompt(), rewritten, self.started()],
        }.items():
            with self.subTest(name):
                call = self.asking(*entries)[0]
                self.assertIsNone(call["input"] if name == "recorded in two ways" else call)

    def test_a_helpers_open_call_to_the_same_server(self):
        self.helper.parent.mkdir(parents=True)
        for entries, found in (([self.asks("toolu_9")], False), ([self.asks("toolu_9"), result("toolu_9")], True),
                               ([self.asks("toolu_9", "mcp__other__run")], True)):
            with self.subTest(entries=len(entries), found=found):
                self.helper.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
                self.assertEqual(self.asking(prompt(), self.started())[0] is not None, found)

    def test_a_missing_transcript_is_unavailable(self):
        with self.assertRaises(tr.Unavailable):
            tr.asking_call(self.path, "example")


if __name__ == "__main__":
    unittest.main()

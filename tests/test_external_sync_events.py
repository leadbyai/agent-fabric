import unittest

from external_sync_events import (
    TranscriptState,
    classify_claude_records,
    redact_content,
)


SID = "test-session"


def user(uid, text, *, source="typed", origin="human", **other):
    return {
        "type": "user",
        "uuid": uid,
        "timestamp": "2026-11-13T12:00:00Z",
        "sessionId": SID,
        "origin": {"kind": origin},
        "promptSource": source,
        "message": {"content": text},
        **other,
    }


def assistant(uid, blocks, **other):
    return {
        "type": "assistant",
        "uuid": uid,
        "timestamp": "2026-11-13T12:00:01Z",
        "sessionId": SID,
        "message": {"content": blocks},
        **other,
    }


class ClassifierTests(unittest.TestCase):
    def events(self, records, state=None):
        return list(classify_claude_records(records, session_id=SID, state=state or TranscriptState()))

    def test_human_prompt_and_agent_text(self):
        events = self.events([
            user("u1", "What is the status?"),
            assistant("a1", [{"type": "text", "text": "On track."}]),
        ])
        self.assertEqual([e.content for e in events], ["What is the status?", "On track."])
        self.assertEqual([e.sender for e in events], ["Terminal", "Agent"])
        self.assertTrue(all(e.id.startswith("afx-") for e in events))

    def test_a_pasted_turn_shows_the_text_without_the_wrapper_tags(self):
        events = self.events([
            user("u1", '<pasted_content id="16da">\nReview phase 1.\nThen report.\n</pasted_content>'),
            user("u2", 'Before <pasted_content id="a1">inline</pasted_content> after'),
            user("u3", "Talk about the <pasted_content> tag in prose"),
        ])
        self.assertEqual([e.content for e in events],
                         ["Review phase 1.\nThen report.", "Before inline after", "Talk about the <pasted_content> tag in prose"])

    def test_the_default_terminal_sender_names_no_one(self):
        # A terminal turn cannot be shown to be any particular person (another agent can type into a pane),
        # so the default label is neutral; a binding may set a specific name (terminalSender).
        events = self.events([user("u1", "Status?")])
        self.assertEqual(events[0].sender, "Terminal")

    def test_ids_are_repeatable_and_part_index_separates_blocks(self):
        records = [assistant("a1", [{"type": "text", "text": "One"}, {"type": "text", "text": "Two"}])]
        first, second = self.events(records), self.events(records)
        self.assertEqual(first, second)
        self.assertNotEqual(first[0].id, first[1].id)

    def test_openbot_turn_and_reply_never_echo(self):
        state = TranscriptState()
        records = [
            user("u1", "[OpenBot pilot request ABCDEF012345]\nOPENBOT_BEGIN_ABCDEF012345"),
            assistant("a1", [{"type": "text", "text": "Already shown in OpenBot"}]),
        ]
        self.assertEqual(self.events(records, state), [])
        self.assertTrue(state.suppress_openbot_turn)
        next_events = self.events([user("u2", "New terminal question")], state)
        self.assertFalse(state.suppress_openbot_turn)
        self.assertEqual([e.content for e in next_events], ["New terminal question"])

    def test_state_survives_batch_boundaries(self):
        state = TranscriptState()
        self.events([user("u1", "OPENBOT_BEGIN_DEADBEEF12345678")], state)
        self.assertEqual(self.events([assistant("a1", [{"type": "text", "text": "Echo"}])], state), [])

    def test_raw_tool_results_and_thinking_are_excluded(self):
        events = self.events([
            {**user("u1", "secret"), "message": {"content": [{"type": "tool_result", "content": "SECRET"}]}},
            assistant("a1", [
                {"type": "thinking", "thinking": "PRIVATE"},
                {"type": "tool_use", "name": "Bash", "input": {"command": "echo secret"}},
                {"type": "text", "text": "Completed"},
            ]),
        ])
        self.assertEqual([e.content for e in events], ["Ran shell command", "Completed"])

    def test_a_terminal_turn_keeps_its_tool_summaries(self):
        events = self.events([
            user("u1", "Ask the reviewer"),
            assistant("a1", [{"type": "tool_use", "name": "SendMessage",
                              "input": {"message": "private outbound body"}}], parentUuid="u1"),
        ])
        self.assertEqual([e.content for e in events], ["Ask the reviewer", "Sent a message to another agent"])
        self.assertNotIn("private outbound body", repr(events))

    def test_turns_no_person_started_are_never_mirrored(self):
        """Another session's message, a background event or a reminder, and the agent's reply to it."""
        starts = [
            user("p1", "Another Claude session sent a message:\n<cross-session-message from=\"x\">hi</cross-session-message>",
                 origin="peer", source="system", isMeta=True),
            # The same wrapper, even when the record claims a typed human origin.
            user("p2", "Another Claude session sent a message:\n<cross-session-message from=\"x\">hi</cross-session-message>"),
            user("p3", "<cross-session-message from=\"x\">hi</cross-session-message>"),
            user("p4", "<task-notification>\n<task-id>b1</task-id>\n</task-notification>",
                 origin="task-notification", source="system"),
            user("p5", "[SYSTEM NOTIFICATION - NOT USER INPUT]\nTask finished"),
            user("p6", "<system-reminder>\nA reminder\n</system-reminder>"),
            user("p7", "This session is being continued from a previous conversation that ran out of context.",
                 origin=None, source=None),
            user("p8", "a meta prompt", isMeta=True),
            user("p9", "no origin at all", origin=None),
            user("p10", "not typed", source="system"),
            user("p11", "a summary", isCompactSummary=True),
        ]
        for start in starts:
            with self.subTest(start["uuid"]):
                state = TranscriptState()
                events = self.events([
                    start,
                    assistant("a1", [{"type": "text", "text": "Reply to the peer"},
                                     {"type": "tool_use", "name": "SendMessage", "input": {}}],
                              parentUuid=start["uuid"]),
                    {"type": "user", "uuid": "t1", "parentUuid": "a1", "timestamp": "2026-11-13T12:00:02Z",
                     "sessionId": SID, "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
                    assistant("a2", [{"type": "text", "text": "Still the peer's turn"}], parentUuid="t1"),
                    # A reply with no local parent link falls back to the carried turn state.
                    assistant("a3", [{"type": "text", "text": "And this"}]),
                ], state)
                self.assertEqual(events, [])
                self.assertTrue(state.suppress_openbot_turn)

    def test_a_person_turn_after_a_peer_turn_imports_unchanged(self):
        state = TranscriptState()
        peer = self.events([
            user("p1", "Another Claude session sent a message: hi", origin="peer", source="system", isMeta=True),
            assistant("a1", [{"type": "text", "text": "Reply to the peer"}], parentUuid="p1"),
        ], state)
        self.assertEqual(peer, [])
        # The next batch: a person types, across the batch boundary.
        events = self.events([
            user("u1", "What is the status?", parentUuid="a1"),
            assistant("a2", [{"type": "text", "text": "On track."}], parentUuid="u1"),
        ], state)
        self.assertEqual([(e.kind, e.sender, e.content) for e in events],
                         [("human", "Terminal", "What is the status?"), ("assistant", "Agent", "On track.")])
        self.assertFalse(state.suppress_openbot_turn)

    def test_a_peer_message_mid_turn_stops_the_rest_of_that_turn(self):
        events = self.events([
            user("u1", "Check the logs"),
            assistant("a1", [{"type": "text", "text": "Looking."}], parentUuid="u1"),
            user("p1", "Another Claude session sent a message: also do X", origin="peer", source="system",
                 isMeta=True, parentUuid="a1"),
            assistant("a2", [{"type": "text", "text": "Answering the peer"}], parentUuid="p1"),
        ])
        self.assertEqual([e.content for e in events], ["Check the logs", "Looking."])

    def test_a_person_prompt_with_an_attached_reminder_still_counts(self):
        events = self.events([user("u1", "<system-reminder>note</system-reminder>\nWhat changed today?")])
        self.assertEqual([e.kind for e in events], ["human"])

    def test_other_session_and_unidentified_records_fail_closed(self):
        events = self.events([
            {**user("u1", "wrong"), "sessionId": "other"},
            {**user("u2", "no-id"), "uuid": None},
            {**user("u3", "no-time"), "timestamp": None},
        ])
        self.assertEqual(events, [])

    def test_redaction(self):
        content = "hello Bearer secret-123 KEY_TOKEN=not-safe ghp_abcdefgh1234567890"
        cleaned = redact_content(content)
        self.assertNotIn("secret-123", cleaned)
        self.assertNotIn("not-safe", cleaned)
        self.assertNotIn("ghp_", cleaned)
        self.assertEqual(cleaned.count("[redacted]"), 3)

    def test_truncation_respects_byte_limit_and_utf8(self):
        content = "😃" * 2000
        cleaned = redact_content(content, max_bytes=128)
        self.assertLessEqual(len(cleaned.encode("utf-8")), 128)
        self.assertTrue(cleaned.endswith("(truncated)"))


if __name__ == "__main__":
    unittest.main()

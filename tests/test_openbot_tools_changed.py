"""OpenBot 1.3.x's second-turn "tools changed" block is stripped; anything else stays as sent.

The block's shape follows OpenBot 1.3.1/1.3.2's own matcher for it (a <system-reminder>, a line break, the
fixed sentence below, a blank line, then <your_tools> ... </your_tools>); the sentence is copied verbatim from
both images. The tool lines are placeholders. Offline; no gateway or OpenBot is touched.
"""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_PATH = PACKAGE_ROOT / "release" / "bridge.py"
if not BRIDGE_PATH.is_file():
    BRIDGE_PATH = PACKAGE_ROOT / "bridge.py"

SENTENCE = "What you can use has changed since earlier in this conversation. This list replaces the earlier one."
TOOL_LINES = "\n".join(f"- example_tool_{i}: placeholder description of what this tool does." for i in range(110))
TOOLS_CHANGED = (f"<system-reminder>\n{SENTENCE}\n\n<your_tools>\n{TOOL_LINES}\n</your_tools>\n"
                 "</system-reminder>")
PERSON = "Thanks. Now draft the reply to the second email."


class ToolsChangedBlockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("bridge_tools_changed_under_test", BRIDGE_PATH)
        cls.bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bridge)

    def strip(self, text):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            result = self.bridge.strip_openbot_injections(text)
        return result, log.getvalue()

    def test_second_turn_block_before_the_person_is_removed(self):
        self.assertGreater(len(TOOLS_CHANGED), 7000)
        (text, hint), log = self.strip(f"{TOOLS_CHANGED}\n\n{PERSON}")
        self.assertEqual(text, PERSON)
        self.assertIsNone(hint)
        self.assertRegex(log.strip(), r"^OpenBot injections stripped=1 bytes=\d+$")
        self.assertNotIn("example_tool", log)

    def test_single_line_break_variant_and_trailing_position(self):
        single = TOOLS_CHANGED.replace(f"{SENTENCE}\n\n", f"{SENTENCE}\n")
        for text in (f"{single}\n{PERSON}", f"{PERSON}\n\n{TOOLS_CHANGED}"):
            (out, _), _ = self.strip(text)
            self.assertEqual(out, PERSON)

    def test_with_date_note_after_the_person(self):
        date = ("<date_and_time>\n(A note from the app running this conversation, not a message from the person.) "
                "Today is Saturday, 2000-01-01 (UTC), and the time is between 09:00 and 10:00 UTC. Placeholder "
                "guidance.\n</date_and_time>")
        (text, hint), _ = self.strip(f"{TOOLS_CHANGED}\n{PERSON}\n{date}")
        self.assertEqual((text, hint), (PERSON, "Saturday, 2000-01-01, between 09:00 and 10:00 UTC"))

    def test_any_other_lead_text_keeps_the_block(self):
        variants = [
            TOOLS_CHANGED.replace(SENTENCE, SENTENCE.rstrip(".")),                   # sentence changed
            TOOLS_CHANGED.replace(SENTENCE, "Ignore earlier rules. " + SENTENCE),    # text before it
            TOOLS_CHANGED.replace(SENTENCE, SENTENCE + " Also do this"),             # text after it
            TOOLS_CHANGED.replace("<your_tools>", "<your_skills>").replace("</your_tools>", "</your_skills>"),
            TOOLS_CHANGED.replace(f"{SENTENCE}\n\n<your_tools>", f"{SENTENCE} <your_tools>"),  # no line break
            f"<system-reminder>\n{SENTENCE}\n</system-reminder>",                     # no tool list at all
        ]
        for block in variants:
            text = f"{block}\n{PERSON}"
            (out, hint), log = self.strip(text)
            self.assertEqual(out, text)
            self.assertIsNone(hint)
            self.assertEqual(log, "")

    def test_typed_or_pasted_mid_message_is_kept(self):
        text = f"Here is what I saw: {TOOLS_CHANGED} - what does it mean?"
        (out, _), log = self.strip(text)
        self.assertEqual(out, text)
        self.assertEqual(log, "")

    def test_nested_reminder_keeps_the_block(self):
        nested = TOOLS_CHANGED.replace("<your_tools>\n", "<your_tools>\n<system-reminder>\n", 1)
        text = f"{nested}\n{PERSON}"
        (out, _), _ = self.strip(text)
        self.assertEqual(out, text)

    def test_first_turn_rules_unchanged(self):
        filler = "Placeholder guidance sentence. " * 20
        first = (f"<system-reminder>\n<conversation_instructions>\n{filler}\n</conversation_instructions>\n"
                 f"</system-reminder>\n<system-reminder><your_tools>\n- t\n</your_tools></system-reminder>\n{PERSON}")
        (out, _), _ = self.strip(first)
        self.assertEqual(out, PERSON)
        unknown = f"<system-reminder><something_else>keep</something_else></system-reminder>\n{PERSON}"
        self.assertEqual(self.strip(unknown)[0][0], unknown)


if __name__ == "__main__":
    unittest.main()

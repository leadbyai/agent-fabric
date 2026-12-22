"""OpenBot 1.3.x first-turn blocks are stripped; everything a person typed is kept.

Synthetic fixtures only: the same shape as OpenBot's first turn (an extra user message holding its
working rules; instruction and tool blocks before the person's text; its multi-line date note after it), with
placeholder wording. Offline; no gateway or OpenBot is touched.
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

FILLER = "Placeholder guidance sentence for the synthetic fixture. " * 40
RULES = f"<system-reminder><openbot_working_rules>\n{FILLER}\n</openbot_working_rules></system-reminder>"
INSTRUCTIONS = (f"<system-reminder>\n<conversation_instructions>\n{FILLER}\n</conversation_instructions>\n"
                "</system-reminder>")
TOOLS = f"<system-reminder><your_tools>\n- example_tool_one: placeholder.\n{FILLER}\n</your_tools></system-reminder>"
DATE = ("<date_and_time>\n(A note from the app running this conversation, not a message from the person.) "
        "Today is Saturday, 2000-01-01 (UTC), and the time is between 09:00 and 10:00 UTC. Use this placeholder date "
        "for anything relative to now.\n\nThat time is when this run began. For the exact time now, call "
        "openbot_current_time.\n</date_and_time>")
DATE_HINT = "Saturday, 2000-01-01, between 09:00 and 10:00 UTC"
PERSON = "Please summarise the attached plan in three bullets."


def first_turn_body(person=PERSON, as_parts=False):
    last = f"{INSTRUCTIONS}\n\n{TOOLS}\n\n{person}\n\n{DATE}"
    content = [{"type": "text", "text": last}] if as_parts else last
    return {"messages": [{"role": "user", "content": RULES}, {"role": "user", "content": content}]}


class OpenBotInjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("bridge_injections_under_test", BRIDGE_PATH)
        cls.bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bridge)

    def strip(self, text):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            result = self.bridge.strip_openbot_injections(text)
        return result, log.getvalue()

    def test_synthetic_first_turn_keeps_only_the_person_and_the_date_hint(self):
        self.assertGreater(len(INSTRUCTIONS) + len(TOOLS), 4000)
        for as_parts in (False, True):
            with contextlib.redirect_stderr(io.StringIO()):
                text, files = self.bridge.parse_user_message(first_turn_body(as_parts=as_parts))
            self.assertEqual(text, f"{PERSON}\n(Sent {DATE_HINT})")
            self.assertEqual(files, [])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.bridge.last_user_text(first_turn_body()),
                             f"{PERSON}\n(Sent {DATE_HINT})")

    def test_log_line_names_counts_never_content(self):
        (_, _), log = self.strip(f"{INSTRUCTIONS}\n{PERSON}\n{DATE}")
        self.assertRegex(log.strip(), r"^OpenBot injections stripped=2 bytes=\d+$")
        self.assertNotIn("Placeholder", log)
        self.assertNotIn(PERSON, log)

    def test_later_turn_and_plain_message_unchanged(self):
        for text in (PERSON, "Line one\n\nLine two", "<b>bold</b> is fine", ""):
            (out, hint), log = self.strip(text)
            self.assertEqual((out, hint, log), (text, None, ""))
        body = {"messages": [{"role": "user", "content": PERSON}]}
        self.assertEqual(self.bridge.parse_user_message(body), (PERSON, []))

    def test_pasted_reminder_in_the_middle_is_kept(self):
        text = f"Look at this:\n{TOOLS}\nwhat does it mean?"
        (out, hint), log = self.strip(text)
        self.assertEqual((out, hint, log), (text, None, ""))

    def test_unknown_first_tag_is_kept_even_at_the_start_or_end(self):
        for block in ("<system-reminder><my_notes>keep me</my_notes></system-reminder>",
                      "<system-reminder>plain words, no tag</system-reminder>"):
            for text in (f"{block}\n{PERSON}", f"{PERSON}\n{block}"):
                (out, hint), _ = self.strip(text)
                self.assertEqual((out, hint), (text, None))

    def test_unclosed_block_is_kept(self):
        text = f"<system-reminder><your_tools>\n{PERSON}"
        (out, hint), _ = self.strip(text)
        self.assertEqual((out, hint), (text, None))

    def test_only_injections_is_an_empty_message_as_today(self):
        body = {"messages": [{"role": "user", "content": f"{INSTRUCTIONS}\n{TOOLS}\n{DATE}"}]}
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
            self.bridge.parse_user_message(body)
        empty = {"messages": [{"role": "user", "content": "   "}]}
        with self.assertRaises(ValueError):
            self.bridge.parse_user_message(empty)

    def test_trailing_allow_listed_block_and_date_note_are_removed(self):
        (out, hint), _ = self.strip(f"{PERSON}\n{TOOLS}\n{DATE}")
        self.assertEqual((out, hint), (PERSON, DATE_HINT))

    def test_date_note_not_at_the_end_is_kept(self):
        text = f"{DATE} is when it was sent, says {PERSON}"
        (out, hint), _ = self.strip(text)
        self.assertEqual((out, hint), (text, None))


if __name__ == "__main__":
    unittest.main()

"""OpenBot 1.3.x's closing date note is removed in its real multi-line shape; lookalikes stay as sent.

The note's shape follows OpenBot 1.3.x (a fixed head line, the date and hour, then optionally the clock-tool line,
<your_skills>, and on routine runs <run_mode>/<routine_checklist>). All wording after the fixed parts is placeholder.
Offline; no gateway or OpenBot is touched.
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

HEAD = "<date_and_time>\n(A note from the app running this conversation, not a message from the person.) "
TAIL = "\n</date_and_time>"
ZONED = ("Today is Saturday, 2000-01-01 in the person's time zone, Etc/GMT+6 (UTC-06:00), and the time there is "
         "between 23:00 and midnight. Use this placeholder date and time for anything relative to now, and this time "
         "zone for any time of day the person gives. Placeholder guidance sentence one. Placeholder guidance two.")
UTC = "Today is Saturday, 2000-01-01 (UTC), and the time is between 04:00 and 05:00 UTC. Placeholder guidance."
CLOCK = "That time is when this run began. For the exact time now, call openbot_current_time."
SKILLS = "<your_skills>\nplaceholder skill one\nplaceholder skill two\n</your_skills>"
RUN_MODE = "<run_mode>\nplaceholder run mode\n</run_mode>"
CHECKLIST = "<routine_checklist>\n- placeholder step\n</routine_checklist>"
PERSON = "Please summarise the plan in three bullets."
ZONED_HINT = "Saturday, 2000-01-01, between 23:00 and midnight, Etc/GMT+6 (UTC-06:00)"


def note(first=ZONED, *more):
    return HEAD + "\n\n".join((first,) + more) + TAIL


class DateNoteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("bridge_date_note_under_test", BRIDGE_PATH)
        cls.bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bridge)

    def strip(self, text):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            result = self.bridge.strip_openbot_injections(text)
        return result, log.getvalue()

    def test_real_shape_is_removed_and_gives_the_hint(self):
        full = note(ZONED, CLOCK)
        self.assertGreater(len(full), 500)
        self.assertEqual(full.count("\n"), 4)
        for sep in ("\n\n", "\n"):
            (text, hint), log = self.strip(f"{PERSON}{sep}{full}")
            self.assertEqual((text, hint), (PERSON, ZONED_HINT))
            self.assertRegex(log.strip(), r"^OpenBot injections stripped=1 bytes=\d+$")
            self.assertNotIn("Placeholder", log)

    def test_utc_form_and_unknown_hour(self):
        self.assertEqual(self.strip(f"{PERSON}\n\n{note(UTC)}")[0],
                         (PERSON, "Saturday, 2000-01-01, between 04:00 and 05:00 UTC"))
        unknown = "Today is Saturday, 2000-01-01 (UTC), and the time is not known. Placeholder guidance."
        self.assertEqual(self.strip(f"{PERSON}\n\n{note(unknown)}")[0], (PERSON, "Saturday, 2000-01-01, not known UTC"))

    def test_skills_and_clock_line_go_routine_parts_stay(self):
        self.assertEqual(self.strip(f"{PERSON}\n\n{note(ZONED, CLOCK, SKILLS)}")[0], (PERSON, ZONED_HINT))
        (text, hint), _ = self.strip(f"{PERSON}\n\n{note(ZONED, CLOCK, RUN_MODE, CHECKLIST, SKILLS)}")
        self.assertEqual((text, hint), (f"{PERSON}\n\n{RUN_MODE}\n\n{CHECKLIST}", ZONED_HINT))

    def test_with_first_turn_blocks_before_the_person(self):
        tools = "<system-reminder><your_tools>\n- placeholder\n</your_tools></system-reminder>"
        body = {"messages": [{"role": "user", "content": f"{tools}\n\n{PERSON}\n\n{note(ZONED, CLOCK)}"}]}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.bridge.last_user_text(body), f"{PERSON}\n(Sent {ZONED_HINT})")
            parts = {"messages": [{"role": "user", "content": [{"type": "text", "text": p}
                                                                for p in (tools, PERSON, note(ZONED, CLOCK))]}]}
            self.assertEqual(self.bridge.last_user_text(parts), f"{PERSON}\n(Sent {ZONED_HINT})")

    def test_lookalikes_stay_as_sent(self):
        changed = ZONED.replace("Today is", "Today was")
        split = ZONED.replace(". Use", ".\nUse", 1)
        cases = {
            "pasted mid text": f"{note(ZONED, CLOCK)}\n\nwhat is this?",
            "one-line note typed by a person": f"{PERSON} <date_and_time>today</date_and_time>",
            "note without the fixed head line": f"{PERSON}\n\n<date_and_time>\nToday is Saturday\n</date_and_time>",
            "unclosed": f"{PERSON}\n\n{note(ZONED, CLOCK)[:-3]}",
            "glued to a word": PERSON + note(ZONED, CLOCK),
            "date line changed": f"{PERSON}\n\n{note(changed)}",
            "extra line inside the date paragraph": f"{PERSON}\n\n{note(split)}",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(self.strip(text), ((text, None), ""))


if __name__ == "__main__":
    unittest.main()

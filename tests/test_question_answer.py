"""question_answer.py: reading Claude Code dialogs, matching a chat message, and driving the dialog.

Offline: the pane is a small fake that redraws the real-shaped screens in tests/fixtures/screens the
way Claude Code does (the cursor glyph moves, the text row shows typed words, Enter closes it)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import question_answer as qa  # noqa: E402

SCREENS = ROOT / "tests" / "fixtures" / "screens"
QUESTION = (SCREENS / "claude-question.txt").read_text()
PERMISSION = (SCREENS / "claude-permission.txt").read_text()
# Captured live from Claude Code 2.1.346 in a throwaway Herdr pane (Herdr 0.9.5, `pane read --source
# visible`), trimmed to start at the prompt that raised the dialog, with the working folder path replaced
# by a neutral one of the same length so the wrapping is unchanged.
PERMISSION_LIVE = (SCREENS / "claude-permission-live.txt").read_text()
QUESTION_LIVE = (SCREENS / "claude-question-live.txt").read_text()
RULE = "─" * 119
# A long multi-line Bash command (over 240 characters) whose risky part comes last.
LONG_COMMAND = [
    "   cd /srv/project && git fetch --all --prune && git checkout release-candidate && \\",
    "     python3 -m pip install --quiet --requirement requirements.txt && \\",
    "     python3 manage.py collectstatic --noinput --clear && python3 manage.py migrate && \\",
    "     rm -rf /srv/project/data/archive",
]


def long_command_dialog(*, top_on_screen: bool = True) -> str:
    """The permission fixture with LONG_COMMAND. Without its top (a short pane scrolled it away), the
    screen starts part-way through the command, as Herdr's visible read does."""
    lines = PERMISSION.splitlines()
    at = next(i for i, line in enumerate(lines) if line.strip() == "rm -rf build/")
    lines[at:at + 1] = LONG_COMMAND
    if not top_on_screen:
        lines = lines[next(i for i, line in enumerate(lines) if "python3 -m pip" in line):]
    return "\n".join(lines) + "\n"


class FakeDialog:
    """A Claude Code dialog drawn from a fixture. Rows are the fixture's own option lines."""

    def __init__(self, fixture: str, *, then: str | None = None, styled_extra: str = ""):
        self.lines = fixture.splitlines()
        self.rows = [i for i, line in enumerate(self.lines) if qa.OPTION_ROW.match(line)]
        self.cursor = 0
        self.typed = ""
        self.closed = False
        self.chosen = None
        self.then = then              # the screen after Enter (None: the dialog is gone)
        self.styled_extra = styled_extra
        self.keys_sent: list[str] = []
        self.texts: list[str] = []
        self.on_screen = None         # a hook run on every screen read (to change it mid-answer)

    def _row(self, index: int, line: str) -> str:
        match = qa.OPTION_ROW.match(line)
        indent = line[: line.index(match.group("number"))].replace("❯", " ").replace("›", " ")
        label = match.group("label")
        if self.typed and qa.FREE_TEXT_LABEL.match(label):
            label = self.typed
        body = f"{match.group('number')}. {label}"
        if index == self.cursor:
            return indent[:-2] + "❯ " + body if len(indent) >= 2 else "❯ " + body
        return indent + body

    def screen(self) -> str:
        if self.on_screen:
            self.on_screen(self)
        if self.closed:
            return self.then if self.then is not None else "● Thanks, carrying on.\n\n" + RULE + "\n❯ \n" + RULE + "\n"
        out = list(self.lines)
        for index, at in enumerate(self.rows):
            out[at] = self._row(index, self.lines[at])
        return "\n".join(out) + "\n"

    def styled(self) -> str:
        return self.screen() + self.styled_extra

    def keys(self, *names: str) -> None:
        for name in names:
            self.keys_sent.append(name)
            if name == "Down":
                self.cursor = min(self.cursor + 1, len(self.rows) - 1)
            elif name == "Up":
                self.cursor = max(self.cursor - 1, 0)
            elif name == "Enter":
                self.closed, self.chosen = True, self.cursor + 1

    def text(self, text: str) -> None:
        self.texts.append(text)
        label = qa.OPTION_ROW.match(self.lines[self.rows[self.cursor]]).group("label")
        if qa.FREE_TEXT_LABEL.match(label):
            self.typed += text


def driver():
    return qa.Driver(sleep=lambda s: None)


class ParseTests(unittest.TestCase):
    def test_question_dialog(self):
        q = qa.parse(QUESTION)
        self.assertTrue(q.text.startswith("Rollout: Which rollout should we use"))
        self.assertEqual([o.label for o in q.options],
                         ["Staged rollout (Recommended)", "All at once", "Not yet", "Type something.", "Chat about this"])
        self.assertEqual(q.cursor, 0)
        self.assertEqual([o.free_text for o in q.options], [False, False, False, True, False])
        self.assertFalse(any(o.persistent for o in q.options))
        self.assertRegex(q.fingerprint, r"\A[0-9a-f]{64}\Z")

    def test_permission_dialog_marks_the_keep_asking_option(self):
        q = qa.parse(PERMISSION)
        self.assertIn("rm -rf build/", q.text)
        self.assertTrue(q.text.endswith("Do you want to proceed?"))
        self.assertEqual([o.persistent for o in q.options], [False, True, False])
        self.assertEqual(q.options[2].label, "No, and tell Claude what to do differently")  # "(esc)" hint dropped

    def test_persistent_labels(self):
        for label in ("Yes, and don't ask again for this tool in this project", "Yes, allow all edits during this session",
                      "Yes, and always allow access to docs.example from this project", "Yes, for this session",
                      "Yes, and remember this directory", "Yes, and switch to auto mode", "No, and don't ask again",
                      "Yes, use auto mode next time too"):
            with self.subTest(label=label):
                self.assertTrue(qa.PERSISTENT.search(label))
        for label in ("Yes", "No, and tell Claude what to do differently", "All at once", "Staged rollout (Recommended)"):
            with self.subTest(label=label):
                self.assertFalse(qa.PERSISTENT.search(label))

    def test_wrapped_persistent_label_is_still_caught(self):
        narrow = PERMISSION.replace("   2. Yes, and don't ask again for rm commands in /srv/project",
                                    "   2. Yes, and don't ask\n      again for rm commands in /srv/project")
        self.assertTrue(qa.parse(narrow).options[1].persistent)

    def test_no_dialog_on_ordinary_screens(self):
        for name in ("claude-running.txt", "claude-finished.txt", "claude-idle-background.txt", "claude-reading.txt",
                     "claude-signed-out.txt", "codex-finished.txt"):
            with self.subTest(screen=name):
                self.assertIsNone(qa.parse((SCREENS / name).read_text()))

    def test_a_numbered_list_without_the_footer_is_not_a_dialog(self):
        self.assertIsNone(qa.parse("● Two ways:\n❯ 1. First\n  2. Second\n\n" + RULE + "\n❯ \n" + RULE + "\n"))

    def test_fingerprint_ignores_the_cursor_but_not_the_options(self):
        moved = QUESTION.replace("❯ 1. Staged", "  1. Staged").replace("  2. All at once", "❯ 2. All at once")
        self.assertEqual(qa.parse(moved).fingerprint, qa.parse(QUESTION).fingerprint)
        self.assertEqual(qa.parse(moved).cursor, 1)
        other = QUESTION.replace("All at once", "Everything today")
        self.assertNotEqual(qa.parse(other).fingerprint, qa.parse(QUESTION).fingerprint)

    def test_held_line_shows_question_options_and_how_to_reply(self):
        line = qa.held_line("Demo", qa.parse(QUESTION))
        self.assertTrue(line.startswith("Demo is asking (reply 1, 2, 3 or 5 to answer or \"answer: <your words>\"):"))
        for part in ("Which rollout", "1) Staged rollout (Recommended)", "2) All at once", "3) Not yet",
                     "5) Chat about this"):
            self.assertIn(part, line)
        line = qa.held_line("Demo", qa.parse(PERMISSION))
        self.assertIn("(reply 1 or 3 to answer)", line)
        self.assertIn("2) Yes, and don't ask again for rm commands in /srv/project [only on its screen]", line)

    def test_held_line_redacts_secrets_in_the_question(self):
        screen = PERMISSION.replace("rm -rf build/", "curl -H 'Authorization: Bearer abcdefghijklmnop123' x")
        self.assertNotIn("abcdefghijklmnop123", qa.held_line("Demo", qa.parse(screen)))


class ShownInFullTests(unittest.TestCase):
    def test_long_command_is_shown_whole(self):
        q = qa.parse(long_command_dialog())
        self.assertIsNone(qa.problem(q))
        self.assertGreater(len(q.text), 240)
        line = qa.held_line("Demo", q)
        self.assertIn("rm -rf /srv/project/data/archive", line)   # the risky end is not cut
        self.assertIn("cd /srv/project && git fetch", line)
        self.assertNotIn("…", line)

    def test_dialog_without_its_top_is_never_fingerprinted_or_offered(self):
        q = qa.parse(long_command_dialog(top_on_screen=False))
        self.assertFalse(q.complete)
        self.assertEqual(q.fingerprint, "")
        self.assertEqual(qa.problem(q), "the whole question isn't on its screen")
        with self.assertRaises(ValueError):
            qa.held_line("Demo", q)
        self.assertIn("Answer it on its own screen", qa.cannot_answer_line("Demo", q))

    def test_context_scan_running_out_is_incomplete(self):
        filler = ["   echo step %d && \\" % n for n in range(qa.MAX_CONTEXT_LINES + 5)]
        lines = PERMISSION.splitlines()
        at = next(i for i, line in enumerate(lines) if line.strip() == "rm -rf build/")
        lines[at:at + 1] = filler
        q = qa.parse("\n".join(lines))
        self.assertFalse(q.complete)
        self.assertTrue(qa.problem(q))

    def test_question_too_long_to_show_in_full(self):
        words = " ".join(f"step{n}" for n in range(400))  # over MAX_QUESTION once joined
        screen = PERMISSION.replace("Remove the old build output", words)
        q = qa.parse(screen)
        self.assertTrue(q.complete)
        self.assertEqual(qa.problem(q), "the question is too long to show here in full")

    def test_label_too_long_to_show_in_full(self):
        screen = QUESTION.replace("All at once", "All at once " + "and then some more " * 20)
        q = qa.parse(screen)
        self.assertEqual(qa.problem(q), "an option is too long to show here in full")

    def test_every_description_is_shown_under_its_option(self):
        line = qa.held_line("Demo", qa.parse(QUESTION))
        rows = line.split("\n")
        self.assertTrue(rows[0].startswith("Demo is asking (reply 1, 2, 3 or 5 to answer"))
        self.assertEqual(rows[1:], [
            "1) Staged rollout (Recommended)",
            "   Turn it on for one assistant first, then the rest a day later.",
            "2) All at once",
            "   Every assistant gets it today.",
            "3) Not yet",
            "   Keep today's behaviour.",
            '4) Type something. [send "answer: <your words>"]',
            "5) Chat about this",
        ])

    def test_wrapped_description_is_shown_whole(self):
        screen = QUESTION.replace("     Every assistant gets it today.",
                                  "     Every assistant gets it today, including the ones\n     that were added last week.")
        line = qa.held_line("Demo", qa.parse(screen))
        self.assertIn("2) All at once\n   Every assistant gets it today, including the ones that were added last week.", line)

    def test_description_too_long_to_show_in_full(self):
        long = "\n".join("     and then step %d of the rollout happens" % n for n in range(12))
        screen = QUESTION.replace("     Every assistant gets it today.", long)
        q = qa.parse(screen)
        self.assertTrue(q.complete)
        self.assertGreater(len(q.options[1].detail), qa.MAX_DETAIL)
        self.assertEqual(qa.problem(q), "an option's description is too long to show here in full")
        with self.assertRaises(ValueError):
            qa.held_line("Demo", q)

    def test_driver_refuses_a_dialog_it_could_not_show(self):
        pane = FakeDialog(long_command_dialog(top_on_screen=False))
        q = qa.parse(pane.screen())
        with self.assertRaises(ValueError):
            driver().answer(pane, q, q.options[0])
        self.assertEqual(pane.keys_sent, [])


class LiveCaptureTests(unittest.TestCase):
    """The dialogs as Claude Code 2.1.346 really draws them."""

    def test_live_approval_parses_whole(self):
        q = qa.parse(PERMISSION_LIVE)
        self.assertTrue(q.complete)
        self.assertIsNone(qa.problem(q))
        # The dashed lines around the command are breaks, not text.
        self.assertEqual(q.text, "Bash command Write hello to a text file — echo hello > hello.txt — Do you want to proceed?")
        self.assertEqual([o.label for o in q.options][0::3], ["Yes", "No"])
        self.assertEqual([o.persistent for o in q.options], [False, True, True, False])
        self.assertEqual(q.fingerprint, qa.parse(PERMISSION_LIVE).fingerprint)
        line = qa.held_line("Demo", q)
        self.assertTrue(line.startswith("Demo is asking (reply 1 or 4 to answer): Bash command"), line)
        self.assertNotIn("╌", line)

    def test_live_approval_refuses_always_allow_and_auto_mode(self):
        q = qa.parse(PERMISSION_LIVE)
        for text in ("2", "3", "Yes, and switch to auto mode · auto mode handles these prompts for you", "answer: 3"):
            with self.subTest(text=text):
                self.assertEqual(qa.match(q, text).kind, "persistent")
        self.assertEqual(qa.match(q, "1").option.number, 1)
        self.assertEqual(qa.match(q, "no").option.number, 4)
        self.assertEqual(qa.match(q, "answer: only once").kind, "no_free_text")

    def test_live_approval_yes_once_is_just_enter(self):
        pane = FakeDialog(PERMISSION_LIVE)
        q = qa.parse(pane.screen())
        self.assertIsNone(driver().answer(pane, q, q.options[0]))
        self.assertEqual(pane.keys_sent, ["Enter"])

    def test_live_question_parses_whole_with_header(self):
        q = qa.parse(QUESTION_LIVE)
        self.assertTrue(q.complete)
        self.assertEqual(q.text, "Fruit: Which fruit should I write into fruit.txt?")
        self.assertEqual([o.label for o in q.options], ["Apple", "Banana", "Cherry", "Type something else"])
        self.assertEqual(q.options[1].detail, "A soft, sweet tropical fruit.")
        self.assertEqual([o.free_text for o in q.options], [False, False, False, True])
        # Its header is the dialog's top: whole even when the rule above it has scrolled away.
        no_rule = "\n".join(line for line in QUESTION_LIVE.splitlines() if not line.startswith("─"))
        self.assertTrue(qa.parse(no_rule).complete)

    def test_live_question_option_and_own_words(self):
        q = qa.parse(QUESTION_LIVE)
        self.assertEqual(qa.match(q, "banana").option.number, 2)
        self.assertEqual(qa.match(q, "4").kind, "needs_words")
        found = qa.match(q, "answer: Pear")
        self.assertEqual((found.kind, found.option.number, found.words), ("free_text", 4, "Pear"))
        pane = FakeDialog(QUESTION_LIVE)
        driver().answer(pane, q, found.option, found.words)
        self.assertEqual((pane.keys_sent, pane.texts, pane.chosen), (["Down"] * 3 + ["Enter"], ["Pear"], 4))

    def test_words_starting_with_a_dash_are_refused(self):
        # Herdr 0.9.5 reads a leading "-" as an option and takes no "--" separator (seen live).
        self.assertEqual(qa.match(qa.parse(QUESTION_LIVE), "answer: -rf").kind, "bad_words")

    def test_a_failed_send_puts_the_cursor_back(self):
        # Seen live: Herdr refused the text command; the cursor was left on the text row. It now goes back.
        pane = FakeDialog(QUESTION_LIVE)
        q = qa.parse(pane.screen())

        def refuse(text):
            raise RuntimeError("Herdr command failed (exit=1): pane_not_found")

        pane.text = refuse
        with self.assertRaises(qa.Failed):
            driver().answer(pane, q, q.options[3], "Pear")
        self.assertEqual(pane.cursor, 0)
        self.assertNotIn("Enter", pane.keys_sent)


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.q = qa.parse(QUESTION)
        self.p = qa.parse(PERMISSION)

    def test_exact_number_and_whole_label(self):
        for text, number in (("2", 2), (" 3 ", 3), ("all at once", 2), ("  ALL AT ONCE ", 2),
                             ("Staged rollout (Recommended)", 1), ("staged rollout", 1), ("5", 5)):
            with self.subTest(text=text):
                found = qa.match(self.q, text)
                self.assertEqual((found.kind, found.option.number), ("option", number))

    def test_anything_else_is_not_an_answer(self):
        for text in ("2.", "option 2", "2 please", "All", "all at once!", "yes", "6", "0", "", "Go with 2",
                     "Type something", "I think all at once"):
            with self.subTest(text=text):
                self.assertIsNone(qa.match(self.q, text))

    def test_persistent_option_is_refused_by_number_and_label(self):
        self.assertEqual(qa.match(self.p, "2").kind, "persistent")
        self.assertEqual(qa.match(self.p, "yes, and don't ask again for rm commands in /srv/project").kind, "persistent")
        self.assertEqual(qa.match(self.p, "answer: 2").kind, "persistent")
        self.assertEqual(qa.match(self.p, "1").kind, "option")

    def test_own_words_only_in_the_explicit_form_and_only_when_offered(self):
        found = qa.match(self.q, "answer: Staged, but start with the test assistant")
        self.assertEqual((found.kind, found.option.number, found.words),
                         ("free_text", 4, "Staged, but start with the test assistant"))
        self.assertEqual(qa.match(self.q, "ANSWER : all at once").option.number, 2)  # picks the option
        self.assertIsNone(qa.match(self.q, "Staged, but start with the test assistant"))
        self.assertEqual(qa.match(self.q, "4").kind, "needs_words")
        self.assertEqual(qa.match(self.p, "answer: only the build folder").kind, "no_free_text")
        self.assertEqual(qa.match(self.q, "answer:").kind, "empty")
        self.assertEqual(qa.match(self.q, "answer: two\nlines").kind, "bad_words")
        self.assertEqual(qa.match(self.q, "answer: " + "x" * (qa.MAX_FREE_TEXT + 1)).kind, "bad_words")

    def test_free_text_audit_keeps_no_words(self):
        kept = qa.free_text_audit("start with the test assistant")
        self.assertEqual(kept["chars"], 29)
        self.assertNotIn("assistant", str(kept))


class DriverTests(unittest.TestCase):
    def test_selects_the_option_and_confirms_the_dialog_closed(self):
        pane = FakeDialog(QUESTION)
        q = qa.parse(pane.screen())
        self.assertIsNone(driver().answer(pane, q, q.options[1]))
        self.assertEqual(pane.keys_sent, ["Down", "Enter"])
        self.assertEqual(pane.chosen, 2)
        self.assertEqual(pane.texts, [])

    def test_option_one_is_just_enter(self):
        pane = FakeDialog(PERMISSION)
        q = qa.parse(pane.screen())
        driver().answer(pane, q, q.options[0])
        self.assertEqual(pane.keys_sent, ["Enter"])

    def test_a_next_question_is_returned(self):
        pane = FakeDialog(QUESTION, then=PERMISSION)
        q = qa.parse(pane.screen())
        after = driver().answer(pane, q, q.options[2])
        self.assertEqual(after.fingerprint, qa.parse(PERMISSION).fingerprint)

    def test_changed_question_types_nothing(self):
        pane = FakeDialog(QUESTION)
        q = qa.parse(PERMISSION)  # what was shown is not what is on screen
        with self.assertRaises(qa.Changed) as caught:
            driver().answer(pane, q, q.options[0])
        self.assertEqual(caught.exception.question.fingerprint, qa.parse(QUESTION).fingerprint)
        self.assertEqual((pane.keys_sent, pane.texts), ([], []))

    def test_cursor_moved_on_its_own_screen_types_nothing(self):
        pane = FakeDialog(QUESTION)
        q = qa.parse(pane.screen())
        pane.cursor = 2
        with self.assertRaises(qa.Busy):
            driver().answer(pane, q, q.options[1])
        self.assertEqual(pane.keys_sent, [])

    def test_prompt_draft_types_nothing(self):
        draft = RULE + "\n❯ half a sentence\n" + RULE + "\n"
        pane = FakeDialog(QUESTION, styled_extra=draft)
        q = qa.parse(pane.screen())
        with self.assertRaises(qa.Busy):
            driver().answer(pane, q, q.options[1])
        self.assertEqual(pane.keys_sent, [])
        # An empty prompt (only a dim hint) is not a draft.
        pane = FakeDialog(QUESTION, styled_extra=RULE + "\n❯ \x1b[2mTry \"fix lint\"\x1b[0m\n" + RULE + "\n")
        driver().answer(pane, q, q.options[1])
        self.assertEqual(pane.chosen, 2)

    def test_change_while_moving_stops_and_puts_the_cursor_back(self):
        pane = FakeDialog(QUESTION)
        q = qa.parse(pane.screen())
        reads = {"n": 0}

        def swap_after_first_move(dialog):
            if "Down" in dialog.keys_sent and reads["n"] == 0:
                reads["n"] = 1
                dialog.lines = [line.replace("Not yet", "Later") for line in dialog.lines]

        pane.on_screen = swap_after_first_move
        with self.assertRaises(qa.Failed) as caught:
            driver().answer(pane, q, q.options[2])
        self.assertFalse(caught.exception.submitted)
        self.assertNotIn("Enter", pane.keys_sent)

    def test_persistent_option_is_never_driven(self):
        pane = FakeDialog(PERMISSION)
        q = qa.parse(pane.screen())
        with self.assertRaises(ValueError):
            driver().answer(pane, q, q.options[1])
        self.assertEqual(pane.keys_sent, [])

    def test_own_words_go_into_the_text_row_then_enter(self):
        pane = FakeDialog(QUESTION)
        q = qa.parse(pane.screen())
        driver().answer(pane, q, q.options[3], "start with the test assistant")
        self.assertEqual(pane.keys_sent, ["Down", "Down", "Down", "Enter"])
        self.assertEqual(pane.texts, ["start with the test assistant"])
        self.assertEqual(pane.chosen, 4)

    def test_own_words_are_refused_for_an_option_row(self):
        pane = FakeDialog(QUESTION)
        q = qa.parse(pane.screen())
        with self.assertRaises(ValueError):
            driver().answer(pane, q, q.options[1], "words")
        with self.assertRaises(ValueError):
            driver().answer(pane, q, q.options[3])
        self.assertEqual((pane.keys_sent, pane.texts), ([], []))

    def test_unconfirmed_when_the_dialog_stays(self):
        pane = FakeDialog(QUESTION)
        pane.keys = lambda *names: pane.keys_sent.extend(names)  # keys go nowhere
        q = qa.parse(pane.screen())
        clock = iter(range(0, 1000, 1))
        with self.assertRaises(qa.Failed) as caught:
            qa.Driver(sleep=lambda s: None, clock=lambda: next(clock)).answer(pane, q, q.options[0])
        self.assertTrue(caught.exception.submitted)


if __name__ == "__main__":
    unittest.main()

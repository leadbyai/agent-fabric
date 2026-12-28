"""question_answer.py: reading Claude Code dialogs, matching a chat message, and driving the dialog.

Offline: the pane is a small fake that redraws the real-shaped screens in tests/fixtures/screens the
way Claude Code does (the cursor glyph moves, the text row shows typed words, Enter closes it)."""

import re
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
# An MCP server's confirmation, captured live from Claude Code 2.1.358 the same way (a test server whose tools
# only ask), and what the same dialog looks like as a form, with a link, cut, and over unsent text.
CONFIRM = (SCREENS / "claude-mcp-confirm-live.txt").read_text()
CONFIRM_ROW = "    Accept  ❯ Decline\n"
CONFIRM_ON_ACCEPT = CONFIRM.replace(CONFIRM_ROW, "  ❯ Accept    Decline\n")
CONFIRM_FORM = CONFIRM.replace(CONFIRM_ROW, "    Reason*:  not set\n\n" + CONFIRM_ROW)
CONFIRM_LINK = (CONFIRM.replace("requests your input", "wants to open a URL").replace("↑/↓ to navigate", "←/→ to switch")
                .replace(CONFIRM_ROW, "  ❯ Accept    Decline\n"))
CONFIRM_CUT = CONFIRM.replace(CONFIRM_ROW, "@").replace("\n\n@", "\n  … (+2 more lines)\n\n" + CONFIRM_ROW)
CONFIRM_OVER_DRAFT = CONFIRM.replace(
    "  ↑/↓ to navigate · esc to cancel\n",
    "\n  Send or clear your message to answer · ctrl+s to stash · esc to decline\n\n" + RULE + "\n❯ half a sentence\n" + RULE + "\n")
CALL = {"id": "toolu_1", "tool": "execute_sql",
        "input": {"project_id": "abcdefghijklmnopqrst", "query": "DELETE FROM test_rows WHERE id < 100; DROP TABLE old_rows;"}}
# That call as the chat shows it: no row wider than a phone, "↪" where a row goes on.
SHOWN_CALL = ("The tool call it is about (execute_sql):\n```\nproject_id: abcdefghijklmnopqr\n↪ st\n"
              "query: DELETE FROM test_rows \n↪ WHERE id < 100; DROP TABLE \n↪ old_rows;\n```\n")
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


class FakeConfirm(FakeDialog):
    """An MCP server's Accept / Decline as Claude Code 2.1.358 behaves (seen live): Up and Down both go to
    the other choice. `lag`: how many screen reads still show the old cursor after a key."""

    def __init__(self, fixture: str = CONFIRM, *, lag: int = 0, **kwargs):
        super().__init__(fixture, **kwargs)
        self.cursor = 0 if "❯ Accept" in fixture else 1
        self.lag, self.stale, self.drawn = lag, 0, self.cursor

    def screen(self) -> str:
        if self.on_screen:
            self.on_screen(self)
        if self.closed:
            return self.then if self.then is not None else "● Thanks, carrying on.\n\n" + RULE + "\n❯ \n" + RULE + "\n"
        if self.stale:
            self.stale -= 1
        else:
            self.drawn = self.cursor
        row = "  ❯ Accept    Decline" if self.drawn == 0 else "    Accept  ❯ Decline"
        return "\n".join(row if qa.CONFIRM_ROW.match(line) else line for line in self.lines) + "\n"

    def keys(self, *names: str) -> None:
        for name in names:
            self.keys_sent.append(name)
            if name in ("Up", "Down"):
                self.cursor, self.stale = 1 - self.cursor, self.lag
            elif name == "Enter":
                self.closed, self.chosen = True, self.cursor + 1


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


class ConfirmTests(unittest.TestCase):
    """An MCP server's Accept / Decline confirmation."""

    def shown(self, screen=CONFIRM, call=CALL):
        return qa.with_call(qa.parse(screen), call, (call["id"],) if call else ())

    def answer(self, pane, question, number, calls=lambda: CALL):
        def with_call(current):
            call = calls()
            return qa.with_call(current, call, (call["id"],) if call else ())
        clock = iter(range(0, 1000))
        return qa.Driver(sleep=lambda s: None, clock=lambda: next(clock), with_call=with_call).answer(
            pane, question, question.options[number - 1])

    # ------------------------------------------------------------ reading it

    def test_read_with_the_cursor_on_either_side(self):
        for screen, cursor in ((CONFIRM, 1), (CONFIRM_ON_ACCEPT, 0)):
            with self.subTest(cursor=cursor):
                q = qa.parse(screen)
                self.assertEqual((q.server, q.cursor, q.home), ("confirmtest", cursor, cursor))
                self.assertEqual([(o.number, o.label) for o in q.options], [(1, "Accept"), (2, "Decline")])
                self.assertTrue(q.text.endswith("other objects. Run it on project abcdefghijklmnopqrst?"), q.text)
        self.assertEqual(qa.parse(CONFIRM).fingerprint, qa.parse(CONFIRM_ON_ACCEPT).fingerprint)

    def test_forms_links_cut_messages_and_unsent_text_are_not_offered(self):
        field_in_use = (CONFIRM_FORM.replace("    Reason*:  not set", "  ❯ Reason*:  Type something…")
                        .replace(CONFIRM_ROW, "    Accept    Decline\n").replace("navigate ·", "navigate · backspace to unset ·"))
        paragraphs = CONFIRM.replace("  It may permanently", "\n  It may permanently")
        for name, screen in (("form", CONFIRM_FORM), ("a field in use", field_in_use),
                             ("choice", CONFIRM_FORM.replace("Reason*:  not set", "size*:  not set")),
                             ("a field named Accept", CONFIRM_FORM.replace("Reason*", "Accept")),
                             ("link", CONFIRM_LINK), ("cut", CONFIRM_CUT), ("unsent text", CONFIRM_OVER_DRAFT),
                             ("paragraphs", paragraphs), ("no rule", CONFIRM.replace(RULE + "\n", "")),
                             ("no cursor", CONFIRM.replace(CONFIRM_ROW, "    Accept    Decline\n")),
                             ("text under it", CONFIRM + "  ? for shortcuts\n")):
            with self.subTest(name):
                self.assertNotEqual(screen, CONFIRM)
                self.assertIsNone(qa.parse(screen))

    def test_a_forged_header_in_the_message_does_not_hide_the_real_one(self):
        forged = CONFIRM.replace("  It may permanently remove data, tables, schemas or other objects.\n",
                                 "  " + RULE[:60] + "\n  MCP server “other” requests your input\n")
        self.assertIsNone(qa.parse(forged))

    def test_accept_in_ordinary_text_is_not_a_question(self):
        for screen in ("● Press Accept or Decline:\n\n    Accept  ❯ Decline\n\n" + RULE + "\n❯ \n" + RULE + "\n",
                       "● Accept  ❯ Decline\n\n  ↑/↓ to navigate · esc to cancel\n",
                       CONFIRM + "\n● Declined.\n\n" + RULE + "\n❯ \n" + RULE + "\n",
                       RULE + "\n Trust this folder?\n\n ❯ No, exit\n   Yes, I trust this folder\n\n"
                       " enter to confirm · esc to cancel\n"):
            with self.subTest(screen=screen[:40]):
                self.assertIsNone(qa.parse(screen))

    def test_a_numbered_list_above_a_form_is_never_taken_for_its_options(self):
        listed = "❯ 1. Delete the old rows\n  2. Say what it returned\n\n"
        self.assertIsNone(qa.parse(listed + CONFIRM_FORM))
        self.assertIsNone(qa.parse(listed + CONFIRM_LINK))
        self.assertEqual(qa.parse(listed + CONFIRM).server, "confirmtest")

    def test_accept_that_would_keep_a_permission_is_never_offered(self):
        q = self.shown(CONFIRM.replace("Run it on project abcdefghijklmnopqrst?", "Always allow this from now on?"))
        self.assertTrue(q.options[0].persistent)
        self.assertEqual((qa.match(q, "1").kind, qa.match(q, "2").kind), ("persistent", "option"))
        self.assertFalse(self.shown().options[0].persistent)  # "may permanently remove data" keeps nothing

    # ------------------------------------------------------------ what the person sees

    def test_shown_with_the_whole_call(self):
        self.assertEqual(qa.held_line("Demo", self.shown()), (
            "Demo is asking (reply 1–2 to answer): MCP server “confirmtest” requests your input: This SQL includes "
            "destructive operations (DROP, DELETE, TRUNCATE or UPDATE without WHERE). It may permanently remove data, "
            "tables, schemas or other objects. Run it on project abcdefghijklmnopqrst?\n\n" + SHOWN_CALL + "1) Accept\n2) Decline"))

    def test_line_breaks_lists_and_backticks_in_the_call(self):
        q = self.shown(call={**CALL, "input": {"query": "SELECT 1; -- one\r\nDROP TABLE `a`;\n```", "tables": ["a", {"b": 2}],
                                               "force": True, "note": ""}})
        self.assertIn('\n````\nquery:\n  SELECT 1; -- one\n  DROP TABLE `a`;\n  ```\ntables:\n  1: a\n  2:\n'
                      '    b: 2\nforce: true\nnote: ""\n````\n', qa.held_line("Demo", q))

    def test_a_call_with_a_secret_is_never_shown_with_a_gap(self):
        for given in ({"query": "SET x = 'Bearer abcdefghijklmnop123';"}, {"password": "two words"},
                      {"options": {"api_key": "k1"}}, {"query": "SELECT '" + "a1B2" * 10 + "';"},
                      {"query": "SET token=reset_all_of_the_customer_rows_now;"}):
            with self.subTest(given=given):
                q = self.shown(call={**CALL, "input": given})
                self.assertEqual((q.call, q.call_problem, q.options[0].answerable), ("", qa.CALL_SECRET, False))
                line = qa.held_line("Demo", q)
                for value in ("abcdefghijklmnop123", "two words", "k1", "a1B2", "reset_all_of"):
                    self.assertNotIn(value, line)

    def test_long_names_ids_and_rulers_are_shown_as_they_are(self):
        query = ("-- " + "-" * 40 + "\nDELETE FROM old_orders_archive_of_the_last_season_2026\n"
                 "WHERE id = '123e4567-e89b-42d3-a456-426614174000'; -- was: a…b")
        q = self.shown(call={**CALL, "input": {"query": query}})
        self.assertIn(query.replace("\n", ""), re.sub(r"\n(?:↪ |  )", "", qa.held_line("Demo", q)))
        self.assertTrue(q.options[0].answerable)

    def rows(self, query):
        """The rows of each block shown for this query, or why the call is not shown."""
        q = self.shown(call={**CALL, "input": {"query": query}})
        self.assertEqual(q.options[0].answerable, bool(q.call))
        return [block.split("\n") for block in re.findall(r"(?s)```\n(.*?)\n```", q.call)] or q.call_problem

    def test_no_row_is_wider_than_a_phone_and_none_is_lost(self):
        for query in ("SELECT 1; " + "x " * 1500 + "DROP TABLE clients;", "a.b" * 900, "漢字" * 200 + "; DROP TABLE t;",
                      ("SELECT 1;" + " " * 39 + ".") * 4 + "DROP TABLE clients;"):
            with self.subTest(query=query[:20]):
                rows = [row for block in self.rows(query) for row in block]
                self.assertLessEqual(max(sum(2 if ord(c) > 0x3000 else 1 for c in row) for row in rows), 30)
                self.assertEqual("query: " + query, "".join(row.removeprefix("↪ ") for row in rows))
        self.assertEqual(self.rows("a\tb"), [["query: a    b"]])          # a tab counts as it is drawn

    def test_a_long_call_is_shown_in_blocks_that_need_no_scrolling(self):
        # OpenBot's code block shows about 20 rows and scrolls the rest inside itself.
        query = "\n".join(f"DELETE FROM t WHERE id = {n};" for n in range(40))
        blocks = self.rows(query)
        self.assertEqual([len(block) for block in blocks], [18, 18, 5])
        self.assertEqual(blocks[2][-1], "  DELETE FROM t WHERE id = 39;")
        line = qa.held_line("Demo", self.shown(call={**CALL, "input": {"query": query}}))
        self.assertIn("(execute_sql), in 3 parts:\n\nPart 1 of 3:\n```\nquery:\n", line)
        self.assertIn("\n```\n\nPart 3 of 3:\n```\n", line)

    def test_nothing_can_push_the_rest_of_a_call_out_of_sight(self):
        for name, between, why in (
                ("tabs", "\t" * 39, qa.CALL_UNCLEAR), ("spaces", " " * 200, qa.CALL_UNCLEAR),
                ("line breaks", "\n" * 700, qa.CALL_UNCLEAR), ("three blank rows", "\n\n\n\n", qa.CALL_UNCLEAR),
                ("empty comments", "\n--" * 400, qa.CALL_TOO_LONG), ("Hangul filler", "\u3164" * 200, qa.CALL_UNCLEAR),
                ("blank Braille", "\u2800" * 200, qa.CALL_UNCLEAR), ("variation selector", "\ufe0f", qa.CALL_UNCLEAR),
                ("combining mark", "a\u0336", qa.CALL_UNCLEAR), ("no-break space", "\u00a0", qa.CALL_UNCLEAR),
                ("wide sign", "\U0001242b", qa.CALL_UNCLEAR), ("right to left", "\u05d0", qa.CALL_UNCLEAR),
                ("our own fold mark", "↪", qa.CALL_UNCLEAR), ("carriage return", "\r", qa.CALL_UNCLEAR)):
            with self.subTest(name):
                self.assertEqual(self.rows("SELECT 1;" + between + "DROP TABLE clients;"), why)
        self.assertEqual(self.rows("SELECT 1;\n\n\nDROP TABLE clients;")[0][-1], "  DROP TABLE clients;")

    def test_without_the_whole_call_only_decline_is_offered(self):
        long = {**CALL, "input": {"query": "DELETE FROM t; " * 300}}
        hidden = {**CALL, "input": {"query": "SELECT 1;‮ DROP TABLE t;"}}
        gap = {**CALL, "input": {"query": "SELECT 1;" + " " * 200 + "DROP TABLE t;"}}
        for call, why in ((None, qa.CALL_UNKNOWN), (long, qa.CALL_TOO_LONG), (hidden, qa.CALL_UNCLEAR),
                          (gap, qa.CALL_UNCLEAR), ({**CALL, "input": None}, qa.CALL_UNKNOWN)):
            with self.subTest(why=why):
                q = self.shown(call=call)
                line = qa.held_line("Demo", q)
                self.assertIn("(reply 2 to answer)", line)
                self.assertIn(f"\n\nThe tool call it is about can't be shown here: {why}. Read it on Demo's own screen "
                              "(ctrl+o there shows calls in full), or decline and ask Demo for it.\n"
                              "1) Accept [only on its screen]\n2) Decline", line)
                self.assertEqual((qa.match(q, "1").kind, qa.match(q, "accept").kind, qa.match(q, "2").kind),
                                 ("unseen", "unseen", "option"))
                pane = FakeConfirm()
                with self.assertRaises(qa.Unseen):
                    self.answer(pane, q, 1, lambda: call)
                self.assertEqual(pane.keys_sent, [])
                self.assertIsNone(self.answer(pane, q, 2, lambda: call))
                self.assertEqual((pane.keys_sent, pane.chosen), (["Enter"], 2))

    def test_the_call_is_part_of_the_fingerprint(self):
        shown = {self.shown(call=call).fingerprint for call in (
            CALL, None, {**CALL, "id": "toolu_2"}, {**CALL, "input": {**CALL["input"], "query": "DROP TABLE b;"}})}
        self.assertEqual(len(shown), 4)
        q = qa.parse(QUESTION)
        self.assertEqual(qa.with_call(q, CALL), q)  # any other question is left as it is

    # ------------------------------------------------------------ driving it

    def test_accept_and_decline_from_either_side(self):
        for screen, number, keys in ((CONFIRM, 1, ["Up", "Enter"]), (CONFIRM, 2, ["Enter"]),
                                     (CONFIRM_ON_ACCEPT, 1, ["Enter"]), (CONFIRM_ON_ACCEPT, 2, ["Down", "Enter"])):
            with self.subTest(keys=keys, number=number):
                pane = FakeConfirm(screen, lag=3)  # a lagging screen never makes it press a second key
                self.assertIsNone(self.answer(pane, self.shown(screen), number))
                self.assertEqual((pane.keys_sent, pane.chosen), (keys, number))

    def test_a_changed_call_is_never_approved(self):
        other = {**CALL, "id": "toolu_2", "input": {"query": "DROP TABLE everything;"}}
        for call in (other, None):
            with self.subTest(call=call):
                pane = FakeConfirm()
                with self.assertRaises(qa.Changed) as caught:
                    self.answer(pane, self.shown(), 1, lambda: call)
                self.assertEqual(caught.exception.question.fingerprint, self.shown(call=call).fingerprint)
                self.assertEqual(pane.keys_sent, [])

    def test_a_cursor_moved_since_it_was_shown_types_nothing(self):
        for screen in (CONFIRM, CONFIRM_ON_ACCEPT):
            pane = FakeConfirm(screen)
            pane.cursor = 1 - pane.cursor
            for number in (1, 2):
                with self.assertRaises(qa.Busy):
                    self.answer(pane, self.shown(screen), number)
            self.assertEqual(pane.keys_sent, [])

    def test_a_call_that_changes_part_way_puts_the_cursor_back(self):
        pane = FakeConfirm()
        with self.assertRaises(qa.Failed) as caught:
            self.answer(pane, self.shown(), 1, lambda: None if pane.keys_sent else CALL)
        self.assertFalse(caught.exception.submitted)
        self.assertEqual((pane.keys_sent, pane.cursor), (["Up", "Down"], 1))  # never left on Accept

    def test_a_key_that_does_nothing_is_not_repeated(self):
        pane = FakeConfirm()
        pane.keys = lambda *names: pane.keys_sent.extend(names)
        with self.assertRaises(qa.Failed):
            self.answer(pane, self.shown(), 1)
        self.assertEqual(pane.keys_sent, ["Up"])

    def test_the_same_question_again_for_the_next_call(self):
        # Two calls made together: the next one asks in the same words before the first result is written.
        pane = FakeConfirm(then=CONFIRM)
        sent = lambda: ("toolu_1", "toolu_2") if pane.closed else ("toolu_1",)  # noqa: E731
        drive = qa.Driver(sleep=lambda s: None, with_call=lambda q: qa.with_call(
            q, None if pane.closed else CALL, sent()))
        q = self.shown()
        after = drive.answer(pane, q, q.options[0])
        self.assertEqual((after.server, after.options[0].answerable), ("confirmtest", False))

    def test_an_answered_dialog_that_is_still_drawn_is_not_the_next_question(self):
        # Its call has a result already, the screen is a moment behind: wait for the dialog to go.
        pane = FakeConfirm(then=CONFIRM)
        reads = []
        pane.on_screen = lambda dialog: reads.append(1) if dialog.closed else None

        def screen(real=pane.screen):
            return real() if len(reads) < 3 else "● Done.\n"

        pane.screen = screen
        self.assertIsNone(self.answer(pane, self.shown(), 1, lambda: None if pane.closed else CALL))
        self.assertEqual(len(reads), 3)


if __name__ == "__main__":
    unittest.main()

"""Answer a question that a Claude Code agent is waiting on, from the Bot owner's OpenBot chat.

Off unless the gateway is started with OPENBOT_BRIDGE_ANSWER_QUESTIONS=1 and the route is listed in
OPENBOT_BRIDGE_ANSWER_ROUTES (docs/answer-questions.md). This module reads the dialog from the pane's
visible screen, matches a chat message against it, and drives the dialog's own keys. It never runs
Herdr itself: terminal I/O is passed in (`Pane`), as in model_control.py, so it is testable offline.

What counts as an answer (nothing else is ever typed into a dialog):

- A message that is exactly one of the offered option numbers ("2"), or exactly one option's whole
  label, case-insensitive and trimmed ("all at once"). A trailing "(Recommended)" may be left out.
- Own words, only when the dialog itself offers a type-your-own option ("Type something.", "Other"),
  and only in the explicit form `answer: <your words>` (one line, at most MAX_FREE_TEXT characters).
  `answer: 2` or `answer: All at once` picks that option, as if sent bare.

Never chosen from here: an option that keeps a permission beyond this one request ("Yes, and don't
ask again…", "always allow", "for this session", auto mode, remember…). Those are refused by label
(and by the option's wrapped detail lines, so a label cut by the pane's width is still caught).

Shown in full or not at all: the person sees the whole question (redacted, up to MAX_QUESTION
characters), every option's whole label and, under it, its whole description. A dialog whose top is
not on the screen, or whose question, any label or any description would have to be cut, is never
fingerprinted or offered: the chat is told to answer it on the agent's own screen, and nothing is typed into it.

Fail closed: keys are sent only while the dialog's cursor still rests on option 1 (nobody is using it
on the agent's own screen), its fingerprint (question + options) is unchanged since it was shown, and
the prompt below has no unsent draft. Every move is re-read and checked; a changed screen ends the
attempt with the cursor put back where it was. Enter is pressed only on the verified target row, and
the answer is reported only once the dialog has gone from the screen.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol

import activity_line
import model_control

MAX_FREE_TEXT = 500
# What the person approves must be shown to them in full. A dialog whose question or any option label is
# longer than these (after redaction), or whose top was not found on screen, is never answerable from
# the chat: it is refused with "answer it on its own screen", never cut and offered.
MAX_QUESTION = 1500
MAX_LABEL = 300
MAX_DETAIL = 300  # an option's description lines, joined
# How far above option 1 the dialog's top (its rule or "☐ header") is looked for. Running out first means
# the dialog is not wholly on screen (a long command scrolled its top away): never fingerprinted.
MAX_CONTEXT_LINES = 60
MAX_MOVES = 24
POLL_SECONDS = 0.2
SETTLE_SECONDS = 6.0

# The explicit form for own words. Case-insensitive; spaces around the colon are allowed.
EXPLICIT = re.compile(r"(?is)\A\s*answer\s*:\s*(.*?)\s*\Z")
# A dialog row: "❯ 1. Yes", "  2. All at once", optionally inside a "│ … │" frame.
OPTION_ROW = re.compile(r"^\s*(?:[│┃|]\s*)?(?P<cursor>[❯›])?\s*(?P<number>\d{1,2})\.\s+(?P<label>\S.*?)\s*[│┃|]?\s*$")
# Claude Code's dialog footer ("Enter to select · ↑/↓ to navigate · Esc to cancel"). Without it the
# screen is not recognised as a dialog (a numbered list in a reply is not one).
FOOTER = re.compile(r"(?i)\b(?:esc to cancel|enter to select)\b")
CHROME = re.compile(r"^\s*[─━═╭╰]{1}[─━═]{7,}")
# The dialog's header: "☐ Rollout" (older Claude Code) or "Ask · Fruit" (2.1.346, captured live).
HEADER = re.compile(r"^\s*(?:[☐☒✔]\s+|Ask · )(.+)$")
# The dashed lines Claude Code 2.1.346 draws around a command inside an approval (captured live): a
# paragraph break inside the dialog, not text and not its top.
DASHED = re.compile(r"^\s*[╌┄┈╍]{8,}\s*$")
# A key hint drawn after a label: "No, and tell Claude what to do differently (esc)".
KEY_HINT = re.compile(r"\s*\((?:esc|tab|shift\+tab|ctrl\+[a-z])\)\s*$", re.IGNORECASE)
RECOMMENDED = re.compile(r"\s*\(recommended\)\s*$", re.IGNORECASE)
FREE_TEXT_LABEL = re.compile(r"(?i)\A(?:type something(?: else)?|type your own(?: answer)?|other|something else)\.?\Z")
# Options that keep a permission past this one request. Broad on purpose: a refusal costs the person
# a trip to the agent's screen; a wrong "yes" changes what the agent may do unasked.
PERSISTENT = re.compile(
    r"(?i)(?:\bdon['’]?t\b[^.]*\bagain\b|\bdo not\b[^.]*\bagain\b|\bnever ask\b|\balways\b|\bremember\b|"
    r"\b(?:for|during) (?:this|the) session\b|\bsession only\b|\bauto[- ]?mode\b|\bauto[- ]?accept|"
    r"\bnext time\b|\bfrom now on\b|\ballow all\b|\bbypass\b|\bunattended\b|\bpermanent)")
CONTROL = re.compile(r"[\x00-\x1f\x7f  ]")


@dataclass(frozen=True)
class Option:
    number: int
    label: str          # as drawn, without a trailing key hint
    detail: str         # the option's description lines, joined
    persistent: bool    # keeps a permission past this request: never chosen from OpenBot
    free_text: bool     # the dialog's own type-your-own row

    @property
    def answerable(self) -> bool:
        return not self.persistent and not self.free_text


@dataclass(frozen=True)
class Question:
    text: str                    # the question as drawn (unredacted; used for the fingerprint)
    options: tuple[Option, ...]
    cursor: int                  # index of the row the dialog's cursor is on
    fingerprint: str             # sha256 of question + options (not the cursor); "" when not complete
    complete: bool = True        # the dialog's top (rule or header) was found above the question

    @property
    def free_text_option(self) -> Option | None:
        return next((o for o in self.options if o.free_text and not o.persistent), None)


class Pane(Protocol):
    def screen(self) -> str: ...
    def styled(self) -> str: ...
    def keys(self, *names: str) -> None: ...   # Herdr key names: Up, Down, Enter
    def text(self, text: str) -> None: ...     # literal text, no Enter


class Changed(Exception):
    """The dialog is not the one that was shown (or is gone). Nothing was typed. `.question` is the
    dialog now on screen, or None."""

    def __init__(self, question: Question | None):
        super().__init__("The question changed")
        self.question = question


class Busy(Exception):
    """Someone is using the dialog or the prompt on the agent's own screen. Nothing was typed."""


class Failed(RuntimeError):
    """The attempt stopped part-way. `.submitted` says whether Enter was pressed."""

    def __init__(self, message: str, submitted: bool = False):
        super().__init__(message)
        self.submitted = submitted


# ---------------------------------------------------------------- reading the dialog


def _plain(screen: str) -> list[str]:
    return [activity_line.ANSI.sub("", line).rstrip().replace("\u00a0", " ") for line in screen.splitlines()]


def _strip_frame(line: str) -> str:
    return line.strip().strip("│┃|").strip()


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def fingerprint(text: str, options: list[tuple[str, str]]) -> str:
    data = json.dumps([_collapse(text), [[_collapse(a), _collapse(b)] for a, b in options]],
                      ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def parse(screen: str) -> Question | None:
    """The dialog at the bottom of a Claude Code screen, or None when none is recognised.

    Recognised: numbered rows 1..N in order, exactly one of them carrying the cursor, followed by the
    dialog footer, with only blank lines, rules and the options' description lines in between."""
    lines = _plain(screen)
    footer = next((i for i in range(len(lines) - 1, -1, -1) if FOOTER.search(lines[i])), None)
    if footer is None:
        return None
    start = next((i for i in range(footer - 1, -1, -1)
                  if (m := OPTION_ROW.match(lines[i])) and m.group("number") == "1"), None)
    if start is None:
        return None
    rows: list[dict] = []
    for line in lines[start:footer]:
        match = OPTION_ROW.match(line)
        if match:
            if int(match.group("number")) != len(rows) + 1:
                return None
            rows.append({"label": KEY_HINT.sub("", match.group("label")).strip(),
                         "cursor": bool(match.group("cursor")), "detail": []})
            continue
        stripped = _strip_frame(line)
        if not stripped or CHROME.match(line) or DASHED.match(line):
            continue
        if FOOTER.search(line):
            break
        rows[-1]["detail"].append(stripped)
    cursors = [i for i, row in enumerate(rows) if row["cursor"]]
    if len(rows) < 2 or len(cursors) != 1:
        return None
    header, prose, paragraph, complete = None, [], [], False
    for line in reversed(lines[max(0, start - MAX_CONTEXT_LINES):start]):
        if CHROME.match(line):
            complete = True
            break
        found = HEADER.match(line)
        if found:
            header = found.group(1).strip()
            complete = True
            break
        stripped = "" if DASHED.match(line) else _strip_frame(line)
        if stripped:
            paragraph.insert(0, stripped)
        elif paragraph:
            prose.insert(0, " ".join(paragraph))
            paragraph = []
    if paragraph:
        prose.insert(0, " ".join(paragraph))
    text = " — ".join(prose) or header or ""
    if header and prose:
        text = f"{header}: {text}"
    if not text:
        return None
    options = []
    for number, row in enumerate(rows, start=1):
        label, detail = row["label"], " ".join(row["detail"])
        options.append(Option(
            number=number, label=label, detail=detail,
            persistent=bool(PERSISTENT.search(f"{label} {detail}")),
            free_text=bool(FREE_TEXT_LABEL.match(label))))
    return Question(text=_collapse(text), options=tuple(options), cursor=cursors[0],
                    fingerprint=fingerprint(text, [(o.label, o.detail) for o in options]) if complete else "",
                    complete=complete)


# ---------------------------------------------------------------- what the person sees


def shown_text(text: str) -> str:
    """Text as the person sees it: whitespace collapsed and secrets redacted. Never cut: a dialog whose
    text would not fit is refused instead (problem())."""
    return activity_line.redact(_collapse(text))


def problem(question: Question) -> str | None:
    """Why this dialog can't be answered from the chat (the person could not see all of it), or None."""
    if not question.complete or not question.fingerprint:
        return "the whole question isn't on its screen"
    if len(shown_text(question.text)) > MAX_QUESTION:
        return "the question is too long to show here in full"
    if any(len(shown_text(option.label)) > MAX_LABEL for option in question.options):
        return "an option is too long to show here in full"
    if any(len(shown_text(option.detail)) > MAX_DETAIL for option in question.options):
        return "an option's description is too long to show here in full"
    return None


def numbers_phrase(numbers: list[int]) -> str:
    if not numbers:
        return ""
    if len(numbers) > 1 and numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f"{numbers[0]}–{numbers[-1]}"
    return ", ".join(str(n) for n in numbers[:-1]) + (" or " if len(numbers) > 1 else "") + str(numbers[-1])


def reply_hint(question: Question) -> str:
    numbers = [o.number for o in question.options if o.answerable]
    parts = []
    if numbers:
        parts.append(f"reply {numbers_phrase(numbers)} to answer")
    if question.free_text_option is not None:
        parts.append('or "answer: <your words>"' if numbers else 'reply "answer: <your words>"')
    return " ".join(parts) if parts else "answer it on its own screen"


def held_line(title: str, question: Question) -> str:
    """The question in full: key words first (a progress line may be cut to one row), then the whole
    question, and one row per option with its whole label (marked where it can't be chosen from the
    chat) and, under it, its whole description. Everything fingerprinted is shown. Only for a dialog
    with no problem(); callers show cannot_answer_line() otherwise."""
    if problem(question):
        raise ValueError("A dialog that can't be shown in full is never offered")
    rows = []
    for option in question.options:
        row = f"{option.number}) {shown_text(option.label)}"
        if option.persistent:
            row += " [only on its screen]"
        elif option.free_text:
            row += ' [send "answer: <your words>"]'
        if option.detail:
            row += f"\n   {shown_text(option.detail)}"
        rows.append(row)
    return (f"{title} is asking ({reply_hint(question)}): {shown_text(question.text)}\n"
            + "\n".join(rows))


def cannot_answer_line(title: str, question: Question) -> str:
    return (f"{title} is waiting on a question that can't be answered from here: {problem(question)}. "
            "Answer it on its own screen.")


def display_label(option: Option) -> str:
    return shown_text(option.label)


# ---------------------------------------------------------------- matching a message


@dataclass(frozen=True)
class Match:
    kind: str                    # "option", "free_text", "persistent", "needs_words", "no_free_text",
                                 # "empty", "bad_words"
    option: Option | None = None
    words: str | None = None


def explicit_words(message: str) -> str | None:
    """The words after the explicit `answer:` form, or None when the message is not in that form."""
    found = EXPLICIT.match(message)
    return found.group(1) if found else None


def _option_for(question: Question, text: str) -> Option | None:
    text = text.strip()
    if re.fullmatch(r"\d{1,2}", text):
        number = int(text)
        return next((o for o in question.options if o.number == number), None)
    wanted = _collapse(text).casefold()
    if not wanted:
        return None
    for option in question.options:
        label = _collapse(option.label).casefold()
        if wanted == label or wanted == _collapse(RECOMMENDED.sub("", option.label)).casefold():
            return option
    return None


def _resolve(option: Option) -> Match:
    if option.persistent:
        return Match("persistent", option)
    if option.free_text:
        return Match("needs_words", option)
    return Match("option", option)


def match(question: Question, message: str) -> Match | None:
    """How a message answers the question, or None when it is not an answer at all (a bare message
    that is not exactly an option number or label: it stays a normal message)."""
    words = explicit_words(message)
    if words is None:
        option = _option_for(question, message)
        return _resolve(option) if option is not None else None
    option = _option_for(question, words)
    if option is not None:
        return _resolve(option)
    if not words:
        return Match("empty")
    target = question.free_text_option
    if target is None:
        return Match("no_free_text")
    if CONTROL.search(words) or len(words) > MAX_FREE_TEXT or words.startswith("-"):
        # A leading "-" would reach Herdr's command line as an option (it takes no "--" separator).
        return Match("bad_words")
    return Match("free_text", target, words)


def free_text_audit(words: str) -> dict:
    """What the journal and ledger may keep of own words: never the words."""
    return {"chars": len(words), "sha256": hashlib.sha256(words.encode("utf-8")).hexdigest()}


# ---------------------------------------------------------------- driving the dialog


def prompt_has_draft(styled: str) -> bool:
    """Unsent text in the Claude Code prompt below the dialog, when the prompt is drawn at all."""
    return model_control.composer_state("claude", styled) == "draft"


class Driver:
    def __init__(self, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.sleep, self.clock = sleep, clock

    def check(self, pane: Pane, expected: Question) -> Question:
        """The checks made immediately before any key: the same dialog, untouched, no draft."""
        current = parse(pane.screen())
        if current is None or current.fingerprint != expected.fingerprint:
            raise Changed(current)
        if current.cursor != 0:
            raise Busy("someone is using the question")
        if prompt_has_draft(pane.styled()):
            raise Busy("there is unsent text at the prompt")
        return current

    def _read_same(self, pane: Pane, expected: Question, *, allow_label_change: int | None = None) -> Question:
        current = parse(pane.screen())
        if current is None:
            raise Changed(None)
        if current.fingerprint != expected.fingerprint:
            if allow_label_change is None or len(current.options) != len(expected.options) or any(
                    (a.label, a.detail) != (b.label, b.detail)
                    for i, (a, b) in enumerate(zip(current.options, expected.options)) if i != allow_label_change):
                raise Changed(current)
        return current

    def _move(self, pane: Pane, expected: Question, target: int) -> None:
        for _ in range(MAX_MOVES):
            current = self._read_same(pane, expected)
            if current.cursor == target:
                return
            pane.keys("Down" if target > current.cursor else "Up")
            self.sleep(POLL_SECONDS / 2)
        raise Failed("the cursor could not be moved to that option")

    def _restore(self, pane: Pane, expected: Question) -> None:
        """Put the cursor back on option 1 when nothing else changed; leave anything else alone."""
        try:
            self._move(pane, expected, 0)
        except (Changed, Failed, RuntimeError, OSError):
            pass

    def _wait_for_words(self, pane: Pane, expected: Question, target: int, words: str) -> None:
        """The typed words show in the dialog's text row, and nothing else in the dialog changed."""
        probe = _collapse(words)[:20].casefold()
        deadline = self.clock() + SETTLE_SECONDS
        while True:
            screen = pane.screen()
            found = parse(screen)
            if found is None:
                raise Changed(None)
            self._read_same(pane, expected, allow_label_change=target)
            if found.cursor == target and probe in _collapse(" ".join(_plain(screen))).casefold():
                return
            if self.clock() >= deadline:
                raise Failed("your words did not show in the question; they may still be typed there")
            self.sleep(POLL_SECONDS)

    def _closed(self, expected: Question) -> Callable[[str], object]:
        def test(screen: str):
            current = parse(screen)
            if current is None:
                return "closed"
            if current.fingerprint != expected.fingerprint and not (
                    expected.free_text_option and len(current.options) == len(expected.options)
                    and current.cursor == expected.free_text_option.number - 1):
                return current
            return None
        return test

    def answer(self, pane: Pane, expected: Question, option: Option, words: str | None = None) -> Question | None:
        """Select `option` (or type `words` into the dialog's own text row) and press Enter once.

        Returns the next dialog when the agent asks another question, else None. Raises Changed or
        Busy before any key, Failed after."""
        if problem(expected):
            raise ValueError("A dialog that can't be shown in full is never answered from here")
        if option.persistent:
            raise ValueError("A persistent-permission option is never chosen from here")
        if option.free_text != (words is not None):
            raise ValueError("Own words go only into the dialog's own text row")
        self.check(pane, expected)
        target = option.number - 1
        moved = False
        try:
            if target:
                moved = True
                self._move(pane, expected, target)
            current = self._read_same(pane, expected)
            if current.cursor != target:
                raise Failed("the dialog moved before the answer")
            if words is not None:
                pane.text(words)
                self._wait_for_words(pane, expected, target, words)
        except (Changed, Failed, RuntimeError, OSError) as exc:
            if moved:
                # Back to option 1, one checked key at a time: _restore re-reads the dialog before every
                # key and stops at the first difference, so words that did get typed are left alone.
                self._restore(pane, expected)
            if isinstance(exc, Failed):
                raise
            if isinstance(exc, Changed):
                raise Failed("the question changed while the answer was being selected") from exc
            raise Failed("the agent's screen could not be read or driven") from exc
        pane.keys("Enter")
        deadline = self.clock() + SETTLE_SECONDS
        test = self._closed(expected)
        while True:
            try:
                result = test(pane.screen())
            except (RuntimeError, OSError):
                result = None
            if result is not None:
                return None if result == "closed" else result
            if self.clock() >= deadline:
                raise Failed("the question still shows after the answer was sent", submitted=True)
            self.sleep(POLL_SECONDS)

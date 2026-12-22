#!/usr/bin/env python3
"""Exact-text patch for an installed bridge.py: OpenBot 1.3.x's "tools changed" block and its real date note.

On a new Bot's second turn OpenBot 1.3.x sends one <system-reminder> whose text starts with a single fixed
sentence and then <your_tools>. The installed strip only accepts blocks whose FIRST thing is a known tag, so
this block reaches the agent. This patch accepts that one sentence, matched exactly, in front of <your_tools>;
any other text keeps the block, and every other rule (start/end only, whole blocks, nothing typed mid-message)
is unchanged.

It also replaces the one-line date-note rule with OpenBot 1.3.x's real closing note (a fixed head line, the date and
hour, then optionally the clock-tool line, <your_skills>, <run_mode>, <routine_checklist>). The note is removed only in
exactly that shape at the very end; the clock line and skills go, a routine's run mode and checklist stay, and the
date becomes the "(Sent ...)" hint. Each edit is applied only if it is not there yet.

Usage: python3 -I strip_tools_changed_patch.py <adapter dir> [--check | --undo]
The first of the four steps for an installed Hermes adapter (ops/safe-patch/README.md): only known files, whole or not at
all, a real copy of the old one beside it. Exit 0: done, undone or already patched. 1: refused, nothing changed. 2: usage.
"""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "safe-patch"))
import safe_patch

OLD = '''def _openbot_block(inner: str) -> bool:
    match = _FIRST_TAG.match(inner)
    return bool(match) and match.group(1) in OPENBOT_INJECTED_TAGS and _REMINDER_OPEN not in inner
'''
NEW = '''# OpenBot 1.3.x also sends, on a new Bot's second turn, a tool list that starts with this one sentence before
# <your_tools>. Only this exact sentence, then a line break, then <your_tools>, is accepted ahead of the tag;
# any other text in front keeps the block.
OPENBOT_TOOLS_CHANGED = ("What you can use has changed since earlier in this conversation. "
                         "This list replaces the earlier one.")
_TOOLS_CHANGED = re.compile(r"\\s*" + re.escape(OPENBOT_TOOLS_CHANGED) + r"\\n{1,2}<your_tools>\\n")


def _openbot_block(inner: str) -> bool:
    if _REMINDER_OPEN in inner:
        return False
    if _TOOLS_CHANGED.match(inner):
        return True
    match = _FIRST_TAG.match(inner)
    return bool(match) and match.group(1) in OPENBOT_INJECTED_TAGS
'''
DATE_OLD_RE = '_DATE_NOTE = re.compile(r"\\s*<date_and_time>([^<>\\n]{1,200})</date_and_time>\\s*\\Z")\n'
DATE_NEW_RE = '# OpenBot\'s closing date note (first turn, and again whenever its text changes): a fixed head line, the date and\n# hour, then optionally its clock-tool line, <your_skills>, and on routine runs <run_mode>/<routine_checklist>. It is\n# removed only in exactly that shape at the very end. The clock line and skills go; a routine\'s run mode and\n# checklist stay (the routine needs them); the date becomes the "(Sent ...)" hint.\n_NOTE_HEAD = "<date_and_time>\\n(A note from the app running this conversation, not a message from the person.) "\n_NOTE_TAIL = "\\n</date_and_time>"\n_NOTE_DATE = re.compile(\n    r"Today is ([A-Z][a-z]+day), (\\d{4}-\\d\\d-\\d\\d) (?:in the person\'s time zone, ([\\w/+-]{1,64}) \\((UTC[+-]\\d\\d:\\d\\d)\\), "\n    r"and the time there is|\\(UTC\\), and the time is) (between \\d\\d:00 and (?:\\d\\d:00|midnight)|not known)(?: UTC)?\\. ")\n_NOTE_CLOCK = "That time is when this run began. For the exact time now, call openbot_current_time."\n_NOTE_SKILLS = re.compile(r"<your_skills>\\n.*?\\n</your_skills>", re.S)\n\n\ndef _strip_date_note(text: str) -> tuple[str, str | None]:\n    """(text without OpenBot\'s closing note, date hint or None)."""\n    body = text.rstrip()\n    start = body.rfind(_NOTE_HEAD)\n    if start < 0 or not body.endswith(_NOTE_TAIL) or (start and body[start - 1] != "\\n"):\n        return text, None\n    note = body[start + len(_NOTE_HEAD):-len(_NOTE_TAIL)]\n    first, _, more = note.partition("\\n\\n")\n    when = _NOTE_DATE.match(first)\n    if not when or "\\n" in first:\n        return text, None\n    day, date, zone, offset, hour = when.groups()\n    more = _NOTE_SKILLS.sub("", more).replace(_NOTE_CLOCK, "", 1)\n    more = re.sub(r"\\n{3,}", "\\n\\n", more).strip()\n    hint = f"{day}, {date}, {hour}, {zone} ({offset})" if zone else f"{day}, {date}, {hour} UTC"\n    return body[:start].rstrip() + (f"\\n\\n{more}" if more else ""), hint\n'
DATE_OLD_USE = '    note = _DATE_NOTE.search(rest)\n    if note:\n        date_hint, rest, blocks = note.group(1).strip(), rest[:note.start()], blocks + 1\n'
DATE_NEW_USE = '    rest, date_hint = _strip_date_note(rest)\n    if date_hint:\n        blocks += 1\n'
EDITS = [(OLD, NEW), (DATE_OLD_RE, DATE_NEW_RE), (DATE_OLD_USE, DATE_NEW_USE)]
MARKS = ("OPENBOT_TOOLS_CHANGED = (", "_NOTE_HEAD = ", "_strip_date_note(rest)")


def edit(text: str) -> str:
    for (old, new), mark in zip(EDITS, MARKS):
        if mark in text:
            continue
        if text.count(old) != 1:
            raise safe_patch.Refused(f"bridge.py: an anchor was found {text.count(old)} times (expected 1)")
        text = text.replace(old, new)
    return text


def make(name: str, old: bytes | None) -> bytes:
    return edit(old.decode()).encode()


if __name__ == "__main__":
    sys.exit(safe_patch.main(sys.argv, "strip", make, __doc__))

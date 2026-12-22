#!/usr/bin/env python3
"""Exact-text patch: let the first-turn strip also remove OpenBot 1.3.x's "tools changed" block.

On a new Bot's second turn OpenBot 1.3.x sends one <system-reminder> whose text starts with a single fixed
sentence and then <your_tools>. The installed strip only accepts blocks whose FIRST thing is a known tag, so
this block reaches the agent. This patch accepts that one sentence, matched exactly, in front of <your_tools>;
any other text keeps the block, and every other rule (start/end only, whole blocks, nothing typed mid-message)
is unchanged.

Usage: strip_tools_changed_patch.py <dir holding bridge.py> [--check]
Exit 0 on success (or "already" with --check), 1 on any missing/doubled anchor (nothing written).
"""
import hashlib
import sys
from pathlib import Path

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
MARK = "OPENBOT_TOOLS_CHANGED = ("


def main(argv):
    if len(argv) < 2:
        print(__doc__); return 2
    path, check = Path(argv[1]) / "bridge.py", "--check" in argv[2:]
    src = path.read_text()
    if MARK in src:
        print(f"{path}: already patched"); return 0 if check else 1
    if src.count(OLD) != 1:
        print(f"{path}: STOP: strip anchor found {src.count(OLD)} times (expected 1)"); return 1
    out = src.replace(OLD, NEW)
    compile(out, str(path), "exec")
    before, after = (hashlib.sha256(s.encode()).hexdigest()[:8] for s in (src, out))
    if check:
        print(f"{path}: ok {before} -> {after}"); return 0
    path.write_text(out)
    print(f"{path}: patched {before} -> {after}"); return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

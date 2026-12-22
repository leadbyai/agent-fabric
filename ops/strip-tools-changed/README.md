# First-turn strip, part 2: the tools-changed block and the real date note

**Why.** OpenBot 1.3.x sends, on a new Bot's **second** turn, one `<system-reminder>` that starts with a fixed
sentence and then the Bot's tool list:

```
<system-reminder>
What you can use has changed since earlier in this conversation. This list replaces the earlier one.

<your_tools>
...
</your_tools>
</system-reminder>
```

The first-turn strip (#119–#125) removes a block only when its first thing is a known tag, so this block (about
7 KB) reached the agent once per new Bot, on 1.3.1 and 1.3.2. The shape above is what OpenBot's own code builds
and matches (one or two line breaks after the sentence); the sentence is identical in both images.

**The date note.** The first strip accepted only a one-line `<date_and_time>` note of at most 200 characters. OpenBot
1.3.x's real note is multi-line (about 550-610 characters): a fixed head line, the date and hour, then optionally its
clock-tool line, `<your_skills>`, and on routine runs `<run_mode>`/`<routine_checklist>`. On real captured turns no
note was removed and no "(Sent ...)" hint was made. The note is now removed only in exactly that shape at the very
end: the clock line and skills go, a routine's run mode and checklist stay, the date becomes the hint. Lookalikes a
person might type stay as sent.

**What changes.** `_openbot_block` (Python) and `openbotBlock` (Claude SDK bridge) also accept that exact
sentence, then one or two line breaks, then `<your_tools>`. Any other text in front keeps the block. Every other
rule stays: whole blocks at the very start or end only, nothing typed mid-message, no nested reminder, unknown tags
kept, counts-only log. No-op on OpenBot 1.0.2.

**Where.** One commit per line, each with tests:

| Line | Branch | Base |
|---|---|---|
| Herdr gateway, c6bbd1d | `fix/strip-tools-changed-c6bbd1d` | `feat/herdr-browser-activity-on-c6bbd1d` |
| Herdr gateway, 0bc49eaa | `fix/strip-tools-changed-0bc49eaa` | `base/herdr-gateway-0bc49eaa` |
| Herdr gateway, 0bc49eaa + send_file | `fix/strip-tools-changed-sendfile-0bc49eaa` | the 0bc49eaa send_file branch (#127) |
| Herdr gateway, f54c942 | `fix/strip-tools-changed-f54c942` | `base/herdr-gateway-f54c942` |
| Hermes adapters, 7b8deb6 | `fix/strip-tools-changed-hermes-7b8deb6` | `base/hermes-on-7b8deb6` |
| Hermes adapters, 579840c | `fix/strip-tools-changed-hermes-579840c` | `base/hermes-on-579840c` |
| Claude SDK bridge 0.2.5 | `fix/strip-tools-changed-sdk-f9dd3b8` | `base/claude-sdk-live-f9dd3b8` |
| Claude SDK bridge 0.2.6 (send_file) | `fix/strip-tools-changed-sdk-sendfile-f9dd3b8` | the 0.2.6 send_file branch (#128) |

**Installed Hermes adapters** run patched snapshots, so this folder carries an exact-text patch:
`strip_tools_changed_patch.py <adapter dir> [--check | --undo]` edits only `_openbot_block` and the date-note rule in
`bridge.py`. It takes only the known installed files and is the first of four steps: `ops/safe-patch/README.md` says how
it writes, how `--undo` works, and which hashes stand after it. The Herdr gateways and the SDK bridge get the change with a
whole new version instead, and this tool refuses them.
`test_strip_tools_changed_patch.py` proves that, on each strip line in history, the edits produce exactly the
reviewed `bridge.py` of that line's fix commit, and that the installed adapters get the same strip code.

**With send_file.** Neither restarts anything. A line that gets both in one window takes this step first, then
`ops/send-file-narrow/send_file_patch.py`, and then one restart.

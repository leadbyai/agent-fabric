# A Hermes agent's own record (Herdr gateway)

**Why.** The gateway reads an agent's answer from its screen. For a Hermes agent in a pane that can fail for good although its
round is over:
- **The finished answer never showed on the pane.** It stands complete in Hermes's own record.
- **The round failed,** because its model refused it, say. Hermes closes such a round with a line of its own, without the
  markers the gateway waits for.

Either way the person waited for the whole `OPENBOT_BRIDGE_RECOVERY_SECONDS`, and then read that the agent had got the message
and its reply couldn't be fetched. For a round that failed that is misleading.

**What changes.** Where the gateway finds no reply on the pane of a Hermes agent, it also looks at that agent's own record:

| What the record says about this request's round | What the person gets |
|---|---|
| a finished answer with this request's markers | the answer, at once, with its files |
| a finished answer that provably has no words, and the agent left files | the files alone, as `ops/files-without-words` does it for Claude Code |
| closed by Hermes, and nothing was done | an error at once: `Hermes did not process this request, nothing was done. …` |
| closed by Hermes, and something may have been done | an error at once: `Hermes run did not complete (TurnIncomplete). …` |
| anything else, or no record that can be read | as before, byte for byte |

The pane still comes first. An answer that shows there is taken from there, and the record isn't opened. There is one answer
either way: the run ends with the first one found.

## How it knows

- **The right record.** The process in the pane names its home (`HERMES_HOME`), and only `state.db` there is read. Nothing is
  searched for. It must be a real file of the user the gateway runs as.
- **The right round.** The person's message must begin with this request's id, which the gateway made up for this request alone,
  and must be newer than the request. An id that somebody quoted stands behind that message's own id, and doesn't count.
- **Closed by Hermes, not by the agent.** Hermes marks its own closing row (`display_kind = failed_turn`). The mark decides, not
  the words: an agent can write the same line in an ordinary answer. "Nothing was done" is only said when nothing at all stands
  between the person's message and that row.
- **No words, only with proof.** The round is finished, and since its last tool call the agent wrote this request's marker pair
  with nothing in it, and nothing else; in the whole round every marker, with whatever id, belongs to an empty pair.
- **Never Hermes's own words.** They can name an account. Only the two sentences above go out, also in the log.

## The switch: an answer without markers

`OPENBOT_BRIDGE_HERMES_WITHOUT_MARKERS=1` in the settings of that gateway's service, then a restart. Without it, or with any
other value, it is off. The files are the same either way.

When it's on, a finished answer whose agent forgot the markers is delivered, but only when all of this holds:
- The round began with this request, and holds exactly one message of a person: nobody typed or queued anything else into it, it
  wasn't put into another round itself, and nothing follows it.
- It is the answer that ended the round. Hermes can send its agent on after an answer that looks finished, and leaves no note of
  that. So the pane must be idle, and the same answer must still be the last word at the next look, two seconds later. With
  `OPENBOT_BRIDGE_RECOVERY_SECONDS=0` there is no next look, and the switch does nothing.
- No words stand at a marker earlier in the round: they were meant for the person and mustn't be passed over.
- Hermes noted no failure in the round, and the text isn't one of its own closing lines.
- The record has the layout this was checked with (35, Hermes 1.0.6) or a newer one.

What is left of a marker is taken off. An interim note ("I've started it, more later") counts as an answer. An error that a
model's provider sends as an ordinary answer can't be told from one.

## What it can't do to Hermes

It opens the file read-only, for one look of at most half a second, and closes it again. Hermes keeps it in SQLite's WAL form,
where a reader never holds up the writer. A record that is locked, broken, missing, or laid out differently (the needed columns
are checked first) is noted once per request in the gateway's log, and everything goes on as before.

`OPENBOT_BRIDGE_TRANSCRIPT_FALLBACK=0` switches this off together with the look into Claude Code's transcript, and with
`HERDR_MACHINE` it is off as well: the record is then on another machine.

**Known limits.**
- A finished answer without this request's markers is as before, unless its switch is on (below).
- An answer with nothing between the markers is as before when there are no files, or when words stand beside the empty pair or in
  an earlier one: they must not be lost without an error. The switch doesn't change that.
- Hermes marks its closing row since its version 0.21.5 (v2026.9.24). Rounds that an older one closes are as before.
- Some rounds that fail get no closing row from Hermes, for example when its context is full. They are as before.
- It can only end a round that the pane shows as ended. While Herdr says "working", the gateway waits as before.

## The tool

`python3 -I ops/hermes-record/hermes_record_patch.py <dir holding bridge.py> [--check | --undo]`

It changes `bridge.py` and adds `hermes_record.py`, through `ops/safe-patch`: known files only, whole or not at all, with a real
copy and a tested way back. It restarts nothing. **It goes last, after `ops/files-without-words`.** To see on a machine that it's
in: `hermes_record.py` is there, and `bridge.py` has a line that starts `import hermes_record`.

| Form | `bridge.py` before (after `ops/files-without-words`) | after |
|---|---|---|
| c6bbd1d before its update | `42d432bed663df9effe028b84a43007428f5120ccf63d9454eaf1224c1812777` | `80d1692a219b7fb48071dc584b2b921be26c0119db18fca2e8e62d42857ed855` |
| c6bbd1d with #144 and #145 | `58389d2a4c3769bd83391c992321a96ffad80f445d43a9eea774abeec3542673` | `8d5a6b15c9c59ebcd484b067f9b3e23417415175dedd7026709cdb1020092ee8` |
| 0bc49eaa before its update | `b2d6e98a423a942b5a063d8f0ff581850adb8548f59de4b828a1e607d05026d5` | `b7acc73c6cf42ccad6370714c338560990e955c8f910f3af8a3c10abdd107f90` |
| 0bc49eaa with #142 and #146 | `2b18da42383ce1db6d0791ade1537a3316af28847c60889713dbe86f823ea1ec` | `459a66d7da4d1103a80f0f33fe7e8eab07a3adb5d708e95346e01acca282043a` |
| f54c942 before its update | `c74cb52e4cb2189965e35e91945f979939cac470dc3d5ffcd00df19ad03cc45b` | `a2b984ad13896362d4bfc2ea5185309bef94459e516af4e9559d15471c523e9a` |
| f54c942 with #141 and #147 | `f10ab31d82d100c1507077fc71a15859c08464f3615486e61ddc56ee99581e9d` | `e610270ceecc1b4cf25e5de9a7dd5adda0da8ea33e86e2d6d5469ee1119428db` |
| 4d13534 | `33ecb4710c292d3461f0afd27b874da1e7386d94d51b39b5df9bab5ece02a343` | `8a77b1d335a39722a6fe6ad15b5c4b26db48f098fba7edf62e620717a19fdeba` |
| 20a4409 | `74638b3477e0598d00370e4487fd197aec9e1159ab5e903c20e5654d95ccd6f4` | `35928de0d97260c60d3f1e97766d2aad3498079f3a7dca9282e6f1a98dd76659` |

**Tests,** from the repository root:
- `python3 -I ops/hermes-record/test_hermes_record.py`: the reader, on made-up records.
- `python3 -I ops/hermes-record/test_hermes_record_patch.py` (needs the git history): the real gateway code of all eight forms on
  its own fake Herdr, before and after, and the tool.

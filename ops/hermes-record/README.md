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
  with nothing in it, and nothing else; in the whole round every marker belongs to an empty pair with one id at both ends.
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
| c6bbd1d before its update | `bc12a9b48c6b6d83445f388b8ff998a5e2d3576cdb4b40da4bbf485c91239775` | `d98215431e3af7fa3521613c318e3a42b74953dfbf491e81b78adc3298779932` |
| c6bbd1d with #144 and #145 | `5745149dc3ede57c8d35982a6ee839f2d63d668be5fbae7fc720ae887aece28b` | `8af24ffbdd27401cf582488bbb12f9bac0f79dce2c0ed1333463e47211f1b5c1` |
| 0bc49eaa before its update | `f75b7d47ea199242498c54b6448481cadcee312267b268a4f3809438ce71aaf2` | `13fca035f99a23ee5682b0d29ed3d1ffd3538dcda5cbcb46a1d28b110cbe8f9d` |
| 0bc49eaa with #142 and #146 | `97d19871e9bbb34e5d5b125241b6e9457b0d7e1ff469f0bce1168a24f1010388` | `ed6b1955526331375355e8b98627ec3c71e98ed6feba02b9b3a40f371efd9737` |
| f54c942 before its update | `239b4061ec09e15563d3211bdac40dc209e646003856017d37d445bc8699c905` | `11ed8ac1011bd2a1ee315d8ce3d8f4cdb01298dd4eb13aadcd88f03bc72329fe` |
| f54c942 with #141 and #147 | `37988ebd2536c8b078cb5814a5c3eca18206ca887eacb307ab1b0d89a029dea4` | `39e36fd915e64593d18557722a3d8a3a0d4daa745e1f98e839295221fa242ace` |
| 4d13534 | `557fc67a0db8d7ba48a67bad4f056c955fd21377f3186604296399e84378150e` | `7417be7d68ceaf98b6f32d094030658a2026947b80d059e83c46e6527ef1e354` |
| 20a4409 | `7e8ea7c72f79a4fa943b501175bed10c7b944863be9c0502f9ac429424ea754f` | `c779e4ba7a8177618451784bf2343e4bcfdc8dd617f02baa23277396fe261486` |

**Tests,** from the repository root:
- `python3 -I ops/hermes-record/test_hermes_record.py`: the reader, on made-up records.
- `python3 -I ops/hermes-record/test_hermes_record_patch.py` (needs the git history): the real gateway code of all eight forms on
  its own fake Herdr, before and after, and the tool.

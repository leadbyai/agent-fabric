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
  with nothing in it, and nothing else; no other pair of this request has words in it.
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

| Line | `bridge.py` before (after `ops/files-without-words`) | after |
|---|---|---|
| c6bbd1d, installed | `b55674783e8cdb94765f516cd1ad5c9994f4c4535e1450addd73b0e10d6f29f7` | `06934c21aa694698b1e817e121c75e368d24821c51fbe98accb2c78f3ebfe01c` |
| c6bbd1d, pending (#144, #145) | `d90f82683016941c38a40f15de4516924e659822559eeab7c3acc7875c5698ae` | `9ea7c3be8c0f55ce897abb35f51ceaf7c8280f65d04130d2debb56aec23235ff` |
| 0bc49eaa, installed | `10b028d860dc410a5afee731dd48af02931e1da7e9666305f6b07292761f1484` | `a79d26ca29500fb3fd113ae881681e0c06d9c8673aa185abd6bf71e08db8d99c` |
| 0bc49eaa, pending (#142, #146) | `16866d79101c47806802ecec0551287f03219ecf6c4f8c6348d0d5ee786a5cbd` | `495ac79a102b3e48c4b060300fe7638ce02f5eea149ad1c14c3648e79e923ada` |
| f54c942, installed | `3f5c3aabf1f55b35b85a655d00cbd626681a3810f2ff45cf1bc15c1651f1c6c1` | `dae42352b7501bebf11095843871275981192d0d31cfedb015aed9f0056f4318` |
| f54c942, pending (#141, #147) | `52bef1e1424b273c058e43ab842fe32c5c0f68c021dbf2ff33ac67837381b5d0` | `8b6d507a574e1d0c2be3a92e479a7812d991cc201bb21c18c4308ed1f0237e8b` |
| 4d13534, installed | `39001704d952672d21a74f3a27063cf1bba644bd0e16993b9da3d90e7ffd7099` | `6b1891b97ff8c6fbdd0434b14050a5ba077e71757f39bbeca11e719a51df1b51` |
| 4d13534, pending (browser first) | `5c55994dc2ebd96a8725618f544d2be799b8cc49aaa0b2cb92d592accc8582b0` | `10acbec69f231a32a86d94fdab2f3c7ba143ae3f63fecb647a7ab5bd20d0a1e2` |
| 20a4409, installed | `9d7ce3204b0689ca35f5d5623fa7c5b307cf6f0369ccddd2cb88b6bd27c61e55` | `1c61c14c3e37c1cba530c03335872cfdd492f344f1a1d53546fc142a7bd0f257` |
| 20a4409, pending (browser first) | `a4c03b5410bc9d47e46d15fb5405db4de6987e53911daa43f10f0ab081529622` | `d2eefcdea176f5adcc91520b2f24d59373061d48029e865dbdda7b55cc3839d2` |

**Tests,** from the repository root:
- `python3 -I ops/hermes-record/test_hermes_record.py`: the reader, on made-up records.
- `python3 -I ops/hermes-record/test_hermes_record_patch.py` (needs the git history): the real gateway code of all ten forms on
  its own fake Herdr, before and after, and the tool.

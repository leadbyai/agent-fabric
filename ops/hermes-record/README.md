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
- **Never Hermes's own words.** They can name an account. Only the two sentences above go out, also in the log.

## What it can't do to Hermes

It opens the file read-only, for one look of at most half a second, and closes it again. Hermes keeps it in SQLite's WAL form,
where a reader never holds up the writer. A record that is locked, broken, missing, or laid out differently (the needed columns
are checked first) is noted once per request in the gateway's log, and everything goes on as before.

`OPENBOT_BRIDGE_TRANSCRIPT_FALLBACK=0` switches this off together with the look into Claude Code's transcript, and with
`HERDR_MACHINE` it is off as well: the record is then on another machine.

**Known limits.**
- An answer without this request's markers, or with nothing between them, is as before.
- Some rounds that fail get no closing row from Hermes, for example when its context is full. They are as before.
- It can only end a round that the pane shows as ended. While Herdr says "working", the gateway waits as before.

## The tool

`python3 -I ops/hermes-record/hermes_record_patch.py <dir holding bridge.py> [--check | --undo]`

It changes `bridge.py` and adds `hermes_record.py`, through `ops/safe-patch`: known files only, whole or not at all, with a real
copy and a tested way back. It restarts nothing. **It goes last, after `ops/files-without-words`.** To see on a machine that it's
in: `hermes_record.py` is there, and `bridge.py` has a line that starts `import hermes_record`.

| Line | `bridge.py` before (after `ops/files-without-words`) | after |
|---|---|---|
| c6bbd1d, installed | `b55674783e8cdb94765f516cd1ad5c9994f4c4535e1450addd73b0e10d6f29f7` | `a3720487cd3c5faf20664b5a19bc85f7bd49c333d120a40d928fe8f51d117233` |
| c6bbd1d, pending (#144, #145) | `d90f82683016941c38a40f15de4516924e659822559eeab7c3acc7875c5698ae` | `90e764cc0f30caba12e0f246e79972c7baee737839013649af35043dedb874cb` |
| 0bc49eaa, installed | `10b028d860dc410a5afee731dd48af02931e1da7e9666305f6b07292761f1484` | `1929af062ab71416de1b3a01a6ba6167a3a7521adef836fbda9e00d54a3275bc` |
| 0bc49eaa, pending (#142, #146) | `16866d79101c47806802ecec0551287f03219ecf6c4f8c6348d0d5ee786a5cbd` | `841b28a1b9b2d50c681767bbcb8308d27f51887dc9c627716f183842feac1e84` |
| f54c942, installed | `3f5c3aabf1f55b35b85a655d00cbd626681a3810f2ff45cf1bc15c1651f1c6c1` | `079e3cb7e6bac5f66c5106e2b8b962c95a53ab0f36acfb172b6c8cd0b7a3a9c5` |
| f54c942, pending (#141, #147) | `52bef1e1424b273c058e43ab842fe32c5c0f68c021dbf2ff33ac67837381b5d0` | `ba9fff68c23b265b37c42eb705d40b1cdff0c911013b3c7f734d85764ee78fcc` |
| 4d13534, installed | `39001704d952672d21a74f3a27063cf1bba644bd0e16993b9da3d90e7ffd7099` | `51a5d3b704028b56cb8366718feb37f119d8d3524ce94fce9f39511260828797` |
| 4d13534, pending (browser first) | `5c55994dc2ebd96a8725618f544d2be799b8cc49aaa0b2cb92d592accc8582b0` | `64df8a61f6b2bd8c8812d3cad70a4b3788af2b1ce214bbf03d5069c7e8579103` |
| 20a4409, installed | `9d7ce3204b0689ca35f5d5623fa7c5b307cf6f0369ccddd2cb88b6bd27c61e55` | `2f88621fd2b2ec0ccf57dc6233e26305b7071bb3232c0bcb2ccb5815fbbad16b` |
| 20a4409, pending (browser first) | `a4c03b5410bc9d47e46d15fb5405db4de6987e53911daa43f10f0ab081529622` | `a91312b2d008014760169441c22dc0721c38f9abe18a0966178b036d02693807` |

**Tests,** from the repository root:
- `python3 -I ops/hermes-record/test_hermes_record.py`: the reader, on made-up records.
- `python3 -I ops/hermes-record/test_hermes_record_patch.py` (needs the git history): the real gateway code of all ten forms on
  its own fake Herdr, before and after, and the tool.

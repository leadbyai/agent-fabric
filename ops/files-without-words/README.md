# Files without words (Herdr gateway)

**Why.** An agent that puts a picture or another file in its reply folder and writes nothing between its markers gave the
person an error, and the file was lost. `extract_reply()` refuses an empty reply before anyone looks at the folder. It
happens on every installed line, on OpenBot 1.0.2 and later.

**What changes.** Such a turn ends normally, with the files: as `send_file` calls where OpenBot offers the tool, otherwise the
picture inline and other files by upload. No sentence is made up, and no empty text message is sent.

**Only with proof that the agent said nothing.** Its own transcript must show all of this:
- the turn of this request has ended;
- since its last tool call the agent wrote this request's marker pair with nothing in it, and nothing else;
- no other pair of this request has words in it.

And the reply folder must hold a file this caller can be given. A folder, a link, an empty, hidden or unfinished file and the
gateway's own `browser.json` don't count; a client key only gets pictures. A browser screenshot does count: the gateway saves
one only when the agent asks for it, and tells the agent that it will be attached.

**Until that proof is there, everything stays as it was**, byte for byte: the gateway waits as long as before and then gives
the same error. So no words are lost without an error:
- **Words beside an empty pair** (just before it, after it, or in an earlier pair): the same error as before. The gateway's
  own rule is that text outside the markers isn't meant for the person, so it isn't sent either.
- **A transcript that comes a moment late:** the gateway goes on looking, and finds the words or the proof.
- What an agent says before its last tool call ("I'll make the chart now") was never part of an answer, and still isn't.

**It needs time to look: `OPENBOT_BRIDGE_RECOVERY_SECONDS` must not be 0.** For that many seconds after a turn has ended the
gateway goes on looking for its reply, every two seconds. `install.sh` sets 0 unless `--recovery-seconds` says otherwise, and
with 0 it looks only once: a transcript that comes a moment late then gives the same error as before, though the file is there.
Nothing gets worse, but the change helps less often. **Whoever installs this sets it, 600 is a good value,** and checks it on
gateways that are already there. The patch can't check it: it sees only this folder, and the value is in the service's settings.

**Known limit.** The gateway reads this transcript only for Claude Code agents on its own machine. For any other agent (Codex,
Hermes in a pane) and with `HERDR_MACHINE`, files without words still give the error.

## The tool

`files_without_words_patch.py <dir holding bridge.py> [--check | --undo]` changes `bridge.py` only, and restarts nothing.
- **It knows ten files and touches no other:** the hash of the whole `bridge.py` must be in the table, before and after, and
  `transcript_reply.py` beside it must be the one that belongs to it. A wrong option does nothing.
- **It keeps the old file first,** as `bridge.py.before-files-without-words.<start of its hash>`, and never overwrites a file
  that isn't that one.
- **It writes the new file completely under another name,** reads it back, and only then puts it in place, with the same owner
  and mode. On a full disk `bridge.py` stays as it was.
- **`--undo`** puts the old one back the same way, but only if `bridge.py` is still exactly as this patch left it.
- `--check` writes nothing. A second run says "already patched".
- **Cut off at any point,** it leaves the old file or the new one, whole, and the next run goes on from there. A spare
  `.bridge.py.….new` can stay behind then; it can be deleted.

It has its own way of writing, not `ops/safe-patch`, which came later and does the same for several files at once. What that
one has and this one doesn't: a line for each change in `patch-record.jsonl`, and a guard against two runs at the same time.

It can go in the same window, and the same restart, as the pending updates. **It goes last:** the update first, then
`ops/browser-first`, then this, because the other tools know the files only as they are without it. To go back, this one is
undone first. To see on a machine that it's in: `bridge.py` has a line that starts `def said_nothing(`.

| Line | `bridge.py` before | after |
|---|---|---|
| c6bbd1d, installed | `ccfd41ee2127be7ca3938114a619966ae44e0a44d7169057da9c10cb2869edc8` | `b55674783e8cdb94765f516cd1ad5c9994f4c4535e1450addd73b0e10d6f29f7` |
| c6bbd1d, pending (#144, #145) | `515a2259e6701c04afdb75d413c077e689a94a78d6317f8e2cad5fbf212e5168` | `d90f82683016941c38a40f15de4516924e659822559eeab7c3acc7875c5698ae` |
| 0bc49eaa, installed | `33ac12193d1264a17dc3b4ce99a17ba36d55093d8c17213e4a437507eb7ed5ee` | `10b028d860dc410a5afee731dd48af02931e1da7e9666305f6b07292761f1484` |
| 0bc49eaa, pending (#142, #146) | `1be80f9163d5fcb49bc4cb59337bc44c80468f190cd861be72de5adfd3b18cdc` | `16866d79101c47806802ecec0551287f03219ecf6c4f8c6348d0d5ee786a5cbd` |
| f54c942, installed | `4a9cef3544789c3f4b9667f737701f7e15d7af5f405c30db1c5a4e26c037e7f2` | `3f5c3aabf1f55b35b85a655d00cbd626681a3810f2ff45cf1bc15c1651f1c6c1` |
| f54c942, pending (#141, #147) | `32acb57e4d08596c6149f8038796957ed0baa3f532b689b589796e10a2801823` | `52bef1e1424b273c058e43ab842fe32c5c0f68c021dbf2ff33ac67837381b5d0` |
| 4d13534, installed | `9b340e160d9a08e388bac6302819258e6292d9b2802d015e95824528790e9ff2` | `39001704d952672d21a74f3a27063cf1bba644bd0e16993b9da3d90e7ffd7099` |
| 4d13534, pending (browser first) | `ef752d020a1dd5d117fedaca1404125226e0aa1e4e928e739ea4f44f7be37dd4` | `5c55994dc2ebd96a8725618f544d2be799b8cc49aaa0b2cb92d592accc8582b0` |
| 20a4409, installed | `7bde442c85b1e1891c247d806fde45a3858f87327f89a387c071340c20e811f5` | `9d7ce3204b0689ca35f5d5623fa7c5b307cf6f0369ccddd2cb88b6bd27c61e55` |
| 20a4409, pending (browser first) | `b1a9d345a05f84225ead2ef3d0289e5742afdeb563c6503bec79fa346e89f3a4` | `a4c03b5410bc9d47e46d15fb5405db4de6987e53911daa43f10f0ab081529622` |

The 20a4409 line has no `send_file` code, so its files go by upload only, which OpenBot 1.3.x doesn't have.

**Tests.** `python3 -I ops/files-without-words/test_files_without_words_patch.py`, from the repository root (needs the git
history). They run the real gateway code of all ten forms on its own fake Herdr, before and after, and the tool itself with
a file limit that stands for a full disk.

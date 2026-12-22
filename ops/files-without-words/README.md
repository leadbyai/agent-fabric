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

`python3 -I ops/files-without-words/files_without_words_patch.py <dir holding bridge.py> [--check | --undo]`

It changes `bridge.py` only, through `ops/safe-patch`: known files only, whole or not at all, a real copy of the old one and a
tested way back. It restarts nothing. `transcript_reply.py` beside it must be the known one, because the new code uses it.

**It goes last:** the gateway's own update first, then `ops/browser-first` on the two gateways that get it, then this. All can go
in one window, with one restart. `--undo` takes this one off first. To see on a machine that it's in: `bridge.py` has a line that
starts `def said_nothing(`.

If a stop comes right at the end, the command can report that it was stopped although the work is done. Run it once more: it says
"already patched", with exit 0.

| Form | `bridge.py` before | after |
|---|---|---|
| c6bbd1d before its update | `ccfd41ee2127be7ca3938114a619966ae44e0a44d7169057da9c10cb2869edc8` | `b55674783e8cdb94765f516cd1ad5c9994f4c4535e1450addd73b0e10d6f29f7` |
| c6bbd1d with #144 and #145 | `515a2259e6701c04afdb75d413c077e689a94a78d6317f8e2cad5fbf212e5168` | `d90f82683016941c38a40f15de4516924e659822559eeab7c3acc7875c5698ae` |
| 0bc49eaa before its update | `33ac12193d1264a17dc3b4ce99a17ba36d55093d8c17213e4a437507eb7ed5ee` | `10b028d860dc410a5afee731dd48af02931e1da7e9666305f6b07292761f1484` |
| 0bc49eaa with #142 and #146 | `1be80f9163d5fcb49bc4cb59337bc44c80468f190cd861be72de5adfd3b18cdc` | `16866d79101c47806802ecec0551287f03219ecf6c4f8c6348d0d5ee786a5cbd` |
| f54c942 before its update | `4a9cef3544789c3f4b9667f737701f7e15d7af5f405c30db1c5a4e26c037e7f2` | `3f5c3aabf1f55b35b85a655d00cbd626681a3810f2ff45cf1bc15c1651f1c6c1` |
| f54c942 with #141 and #147 | `32acb57e4d08596c6149f8038796957ed0baa3f532b689b589796e10a2801823` | `52bef1e1424b273c058e43ab842fe32c5c0f68c021dbf2ff33ac67837381b5d0` |
| 4d13534 | `ef752d020a1dd5d117fedaca1404125226e0aa1e4e928e739ea4f44f7be37dd4` | `5c55994dc2ebd96a8725618f544d2be799b8cc49aaa0b2cb92d592accc8582b0` |
| 20a4409 | `b1a9d345a05f84225ead2ef3d0289e5742afdeb563c6503bec79fa346e89f3a4` | `a4c03b5410bc9d47e46d15fb5405db4de6987e53911daa43f10f0ab081529622` |

For 4d13534 and 20a4409, "before" is with `browser-first`; without it this step is refused. The 20a4409 line has no `send_file`
code, so its files go by upload only, which OpenBot 1.3.x doesn't have.

**Tests.** `python3 -I ops/files-without-words/test_files_without_words_patch.py`, from the repository root (needs the git
history). They run the real gateway code of all eight forms on its own fake Herdr, before and after. How the tool writes is
tested in `ops/safe-patch`, there also with this step.

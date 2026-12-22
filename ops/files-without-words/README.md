# Files without words (Herdr gateway)

**Why.** An agent that puts a picture or another file in its reply folder and writes nothing between its markers gave the
person an error, and the file was lost. `extract_reply()` refuses an empty reply before anyone looks at the folder. It
happens on every installed line, on OpenBot 1.0.2 and later.

**What changes.** Such a turn ends normally, with the files: as `send_file` calls where OpenBot offers the tool, otherwise the
picture inline and other files by upload. No sentence is made up, and no empty text message is sent.

**Only with proof that the agent said nothing.** Its own transcript must show all of this:
- the turn of this request has ended;
- since its last tool call the agent wrote this request's marker pair with nothing in it, and nothing else;
- in the whole turn every marker, in capitals or small letters, belongs to an empty pair with one and the same id at both ends.

And the reply folder must hold a file this caller can be given. A folder, a link, an empty, hidden or unfinished file and the
gateway's own `browser.json` don't count; a client key only gets pictures. A browser screenshot does count: the gateway saves
one only when the agent asks for it, and tells the agent that it will be attached.

**Until that proof is there, everything stays as it was**, byte for byte: the gateway waits as long as before and then gives
the same error. So no words are lost without an error:
- **Words beside an empty pair,** just before it or after it: the same error as before. The gateway's own rule is that text
  outside the markers isn't meant for the person, so it isn't sent either.
- **Words at an earlier marker,** in a pair with this request's id, a wrong or a misspelt one, with two different ids, never
  closed or never opened: they were meant for the person, so again the same error as before.
- **A transcript that comes a moment late:** the gateway goes on looking, and finds the words or the proof.
- What an agent says before its last tool call ("I'll make the chart now") was never part of an answer, and still isn't.

**It needs time to look: `OPENBOT_BRIDGE_RECOVERY_SECONDS` must not be 0.** For that many seconds after a turn has ended the
gateway goes on looking for its reply, every two seconds. `install.sh` sets 0 unless `--recovery-seconds` says otherwise, and
with 0 it looks only once: a transcript that comes a moment late then gives the same error as before, though the file is there.
Nothing gets worse, but the change helps less often. **Whoever installs this sets it, 600 is a good value,** and checks it on
gateways that are already there. The patch can't check it: it sees only this folder, and the value is in the service's settings.

**Known limits.** In these cases files without words still give the old error:
- The gateway reads this transcript only for Claude Code agents on its own machine: not for any other agent (Codex, Hermes in a
  pane), and not with `HERDR_MACHINE`.
- It looks for the proof while the agent's pane is idle. When the pane is already busy again as the turn ends, with a message of
  somebody else for one, it doesn't.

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
| c6bbd1d before its update | `ccfd41ee2127be7ca3938114a619966ae44e0a44d7169057da9c10cb2869edc8` | `bc12a9b48c6b6d83445f388b8ff998a5e2d3576cdb4b40da4bbf485c91239775` |
| c6bbd1d with #144 and #145 | `515a2259e6701c04afdb75d413c077e689a94a78d6317f8e2cad5fbf212e5168` | `5745149dc3ede57c8d35982a6ee839f2d63d668be5fbae7fc720ae887aece28b` |
| 0bc49eaa before its update | `33ac12193d1264a17dc3b4ce99a17ba36d55093d8c17213e4a437507eb7ed5ee` | `f75b7d47ea199242498c54b6448481cadcee312267b268a4f3809438ce71aaf2` |
| 0bc49eaa with #142 and #146 | `1be80f9163d5fcb49bc4cb59337bc44c80468f190cd861be72de5adfd3b18cdc` | `97d19871e9bbb34e5d5b125241b6e9457b0d7e1ff469f0bce1168a24f1010388` |
| f54c942 before its update | `4a9cef3544789c3f4b9667f737701f7e15d7af5f405c30db1c5a4e26c037e7f2` | `239b4061ec09e15563d3211bdac40dc209e646003856017d37d445bc8699c905` |
| f54c942 with #141 and #147 | `32acb57e4d08596c6149f8038796957ed0baa3f532b689b589796e10a2801823` | `37988ebd2536c8b078cb5814a5c3eca18206ca887eacb307ab1b0d89a029dea4` |
| 4d13534 | `ef752d020a1dd5d117fedaca1404125226e0aa1e4e928e739ea4f44f7be37dd4` | `557fc67a0db8d7ba48a67bad4f056c955fd21377f3186604296399e84378150e` |
| 20a4409 | `b1a9d345a05f84225ead2ef3d0289e5742afdeb563c6503bec79fa346e89f3a4` | `7e8ea7c72f79a4fa943b501175bed10c7b944863be9c0502f9ac429424ea754f` |

**Compare `transcript_reply.py` before an install too:** it must be `7f53fcdc…` on the c6bbd1d, f54c942 and 4d13534 lines and
`9f7ea290…` on 0bc49eaa and 20a4409. On 4d13534 and 20a4409 `browser-first` and its `--undo` now look at it as well: with another
one, or none, they refuse, where they went ahead before this step was added.

For 4d13534 and 20a4409, "before" is with `browser-first`; without it this step is refused. The 20a4409 line has no `send_file`
code, so its files go by upload only, which OpenBot 1.3.x doesn't have.

**Tests.** `python3 -I ops/files-without-words/test_files_without_words_patch.py`, from the repository root (needs the git
history). They run the real gateway code of all eight forms on its own fake Herdr, before and after. How the tool writes is
tested in `ops/safe-patch`, there also with this step.

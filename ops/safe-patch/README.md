# One safe way to change installed files

Our patch tools change gateways and adapters that are installed, not checked out. Four of them wrote straight into the live files. On a full disk that left a file cut in half, and the backups beside them were sometimes hard links, which are cut together with the live file. `safe_patch.py` is now the only code that writes, and the four tools only bring their edits.

## What every tool does now

`python3 -I <tool>.py <dir> [--check | --undo]`

1. **It knows every file.** Before anything else, each file the tool touches or relies on is compared with the hashes in `safe_patch.LINES`. That also holds before it says "already patched". One byte more or less is refused, and the message names the file.
2. **It works out all new files first** and compares them with the hashes they must have.
3. **It keeps a real copy** of each old file beside it (`<file>.before-<step>.<hash>`), never a link, and reads it back.
4. **It writes every new file completely beside the old one**, and a second copy of each old one for the way back. All that needs room on the disk happens here. If anything fails, nothing has been touched yet.
5. **Only then it swaps**, by renaming. If a rename fails, all go back.
6. **It writes one line for each changed file** into `patch-record.jsonl` beside them: time, tool, patch or undo or restore, file, hash before and after. No address, no name.

`--check` does 1 and 2 and writes nothing. `--undo` goes the same way back from the copies, checked by the same hashes. An unknown option does nothing.

| Exit | Meaning |
|---|---|
| 0 | done, undone, or nothing to do |
| 1 | refused or failed, and every file is as it was |
| 2 | wrong options, nothing done |
| 3 | failed, and the way back failed too. It names the files; their copies are beside them |

**A run that is killed between two renames** leaves whole files, some old and some new. The same command goes on from there, and `--undo` goes back. The record then only has the lines of the second run. The spare files that the killed run left (`.<file>.<8 signs>.new`) are removed by whichever run comes next, but only by their full names, and only once every file is known to be a good one: until then a spare file may be needed. `--check` and `where` never remove anything.

**Ctrl-C, a stop or a closed terminal** in the middle waits until the work is done, which takes about a second. The command then says what was done and "asked to stop meanwhile: it was finished first", with exit 0.

It restarts nothing, and one run at a time works in a folder.

## The order

| Step | Tool | Files |
|---|---|---|
| `strip` | `ops/strip-tools-changed/strip_tools_changed_patch.py` | `bridge.py` |
| `send-file` | `ops/send-file-narrow/send_file_patch.py` | `agent_files.py`, `bridge.py`, `hermes_bridge.py` |
| `kept-files` | `ops/kept-files-narrow/kept_files_patch.py` | `kept_files.py` (new), `agent_files.py`, `hermes_bridge.py` |
| `browser-first` | `ops/browser-first/browser_first_patch.py` | `herdr_browser.py`, `openbot_browser_cli.py` (new), `hermes_bridge.py` |
| `files-without-words` | `ops/files-without-words/files_without_words_patch.py` | `bridge.py`; Herdr gateways only |
| `hermes-record` | `ops/hermes-record/hermes_record_patch.py` | `hermes_record.py` (new), `bridge.py`; Herdr gateways only |

The order is fixed, because each step's known hashes are those the step before it leaves. A step at the wrong place is refused and says what comes first; `--undo` works only on the last one. On a Hermes adapter `browser-first` is optional and last. On the two Herdr gateway versions it knows, it comes first, and the two after it need it.

The tools find `safe_patch.py` at `../safe-patch/`, so a bundle for another machine holds `ops/` as it is here, not one folder by itself.

## Which files stand after each step

All of these are in `safe_patch.LINES` in full, and the tests make every one of them again.

**Hermes adapters.** The installed files aren't commits: they are the hermes.7 snapshot (`1158a0b` or `cbfbd11`) with the 25 MiB limits and the first-turn strip put in place.

| | installed | after `strip` | after `send-file` | after `kept-files` | after `browser-first` |
|---|---|---|---|---|---|
| **579840c line** `bridge.py` | `ee9bd232` | `63706029` | `2079483f` | | |
| `hermes_bridge.py` | `1d8706c1` | | `4dd212ad` | `fa9bf4bc` | `c0953b96` |
| `hermes_bridge.py`, own picture path | `916026d6` | | `81089e24` | `e0a062a7` | `ca3fc6b3` |
| **7b8deb6 line** `bridge.py` | `e7b6241a` | `0024297f` | `dc6d7cc8` | | |
| `hermes_bridge.py` | `6585dec7` | | `9e2441ce` | `cbeec3a0` | `430f571d` |
| **all** `agent_files.py` | `7bae59cc` or `c7439ebc` | | `f4b7b27f` | `0bd7a54e` | |
| `kept_files.py` | | | | `3e7bdc81` | |
| `herdr_browser.py` | | | | | `1f597efb` |
| `openbot_browser_cli.py` | | | | | `f0959717` |

An empty cell: as before that step.

**Herdr gateways:** `4d13534` (`bridge.py` `9b340e16`, after `browser-first` `ef752d02`, after `files-without-words` `557fc67a`, after `hermes-record` `7417be7d`) and `20a4409` (`7bde442c`, `b1a9d345`, `7e8ea7c7`, `c779e4ba`), both with `herdr_browser.py` `49525874` → `1f597efb`. Every step there, `browser-first` too, also needs the known `transcript_reply.py`: `7f53fcdc` on 4d13534, `9f7ea290` on 20a4409.

**Herdr gateways that are replaced whole**, only the last two steps, before that update or, better, after it: six forms of the c6bbd1d, 0bc49eaa and f54c942 lines. Their hashes are in `ops/files-without-words/README.md` and `ops/hermes-record/README.md`.

**The updates that replace a gateway whole**, by an installer that brings a commit. The other tools aren't for these gateways and refuse them:

| Installed today | Its replacement | `bridge.py` | `agent_files.py` | `kept_files.py` |
|---|---|---|---|---|
| Herdr gateway, `bridge.py` `ccfd41ee` | `9ccf5443` (#145) | `515a2259` | `804594fc` → `ce99604e` | `3e7bdc81` |
| Herdr gateway, `bridge.py` `33ac1219` | `02bd7f26` (#146) | `1be80f91` | `c7439ebc` → `65db8636` | `3e7bdc81` |
| Claude SDK bridge, `claude_sdk_bridge.mjs` `09ec7b42` | `cb0d761b` (#141) | `a571106b` (`claude_sdk_bridge.mjs`), `inbound_files.mjs` `6ef48d6f` → `cf619ee5` | `d5559990` → `89275293` (`.mjs`) | `903aeb9a` (`.mjs`) |

## For installers

```
python3 -I safe_patch.py where   <dir>                     which line this is, after which step, and what is still to come
python3 -I safe_patch.py keep    <dir> <label> <file>...   real copies beside them, and their list: before-<label>.json
python3 -I safe_patch.py restore <dir> <label>             all of them as they were then, however broken they are now
```

- `keep` also notes a file that isn't there yet. `restore` then moves the one that came since aside (`<file>.removed-<label>.<hash>`) and doesn't delete it.
- `restore` compares every copy with its hash first. If one is missing or changed, it changes nothing.
- A label is used once. `keep` with the same label and other contents is refused.

## A new installed form

Add a row to `LINES` with the hashes after every step, and say in `source` where its files come from. The test makes the form again from this repository (`installed_forms.py`). A form that can't be here, because it holds one host's own path, has only its hashes here; its folder goes into `SAFE_PATCH_DIRS`.

## Tests

From the repository root:

```
python3 -I ops/safe-patch/test_safe_patch.py             # every form there and back, every refusal, a failure and a kill at every single call
ops/safe-patch/full_disk.sh                              # a disk that is really full, 4 KB by 4 KB, with --undo and restore (Docker)
python3 -I ops/strip-tools-changed/test_strip_tools_changed_patch.py    # and the other three tools' own tests: what their edits do
```

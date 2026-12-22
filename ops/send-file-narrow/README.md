# send_file-only patch for installed Hermes adapters (Lane D)

**Why.** On OpenBot 1.3.x the C23 file route (`/api/agent-fabric/attachments`) is gone, so a Hermes Bot can hand
the person a file only through OpenBot's own `send_file` tool. The reviewed builds (#54 on the 7b8deb6 line, #57 on
the 579840c line) are dual mode, but no live adapter has them: the hosts run hermes.7 snapshots patched in place
(25 MiB uploads, first-turn strip), and the base-branch heads also carry client keys (#83–#99), which need their
own go. This folder applies **only** the send_file change to what is installed.

**What it changes** (`send_file_patch.py <adapter dir> [--check]`):

| File | Change |
|---|---|
| `agent_files.py` | Replaced whole by the reviewed file (`agent_files.send_file.py`, sha256 `f4b7b27f…`, identical on both lines), only when the installed one is a known hermes.7 copy (`7bae59cc` with #53, `c7439ebc` without). |
| `hermes_bridge.py` | Exact-text edits: OpenBot's continuation run after our send_file calls is answered by the adapter (never sent to Hermes); on a server that offers send_file the reply folder's files go back as send_file tool calls before `RUN_FINISHED`; otherwise the 1.0.x file route, unchanged. Prompt states the mode's limits (#59/#60/#65). 579840c line: the media_root screenshot folder is not offered on a send_file server. |
| `bridge.py` | `MAX_BODY` 64 → 192 MiB (1.2+ replays each sent file's base64 in later turns). |

**Not included:** the over-limit "too many files" chat answer and the body-read hardening (#59/#64–#78). A body
over 192 MiB still gets a 413, as a 64 MiB one does today.

**Safety:** exact text only; any missing or doubled anchor refuses with exit 1 and writes nothing. `--check` writes
nothing. The bundled `agent_files.send_file.py` is sha-checked before use. A second run refuses ("already").

## Evidence (12-22)

**Applies to every live line** (read-only copies of the installed files, `--check`):

| Line | Hosts | hermes_bridge before → after | bridge before → after |
|---|---|---|---|
| 579840c (Alfred) | lbai-admin Alfred, 3WM prod ×3 (shared app), client1 | `1d8706c1` → `4dd212ad` | `ee9bd232` → `1e21d6a6` |
| dev1 copy | dev1, Beck | `916026d6` → `81089e24` | `ee9bd232` → `1e21d6a6` |
| 7b8deb6 | Sigmond, Signal, lbai-hiro, lbai-hermes-1, lbai-mira, iht | `6585dec7` → `9e2441ce` | `e7b6241a` → `a4e129ef` |

All ten copies: `ok`; `agent_files.py` → `f4b7b27f`.

**Same code as reviewed.** Applied to the hermes.7 commits in history, the result equals the reviewed send_file
code (`576eb07` on 7b8deb6, `5b906ef` on 579840c) except the left-out over-limit answer (413 kept) and the 25 MiB
`FILE_LIMITS` already installed (`test_send_file_patch.py`, 4/4).

**Behaviour.** The reviewed suites (`tests/test_hermes_bridge.py` + `tests/test_agent_files.py` of `5b906ef` /
`576eb07`) run against the PATCHED live copies (capped, isolated HOME):

| Copy | Ran | Fail | Failures, all expected |
|---|---|---|---|
| Alfred (579840c) | 98 | 4 | over-limit chat answer ×3 (left out), health 25 MiB (installed limit) |
| Sigmond (7b8deb6) | 91 | 2 | over-limit chat answer, health 25 MiB |
| dev1 copy | 98 | 7 | the same 4, plus 3 native-image tests that fail on the UNPATCHED dev1 copy too (its own image path) |

Unpatched, the same suites fail 33–36 tests (every send_file test). Every send_file and 1.0.x-route test passes
after the patch, on both modes: with `send_file` in the run's tools (1.3.x) and without (1.0.2).

**Not run:** an end-to-end turn on openbot-next 1.3.x. The protocol was proven end to end on 1.2.14 (docs
NEXT_1_2_3.md, `next-1-2-14-hermes-send-file.png`); the 1.3.1 server still defines `send_file` with
`{name, content, encoding: text|base64}`. openbot-next was busy with the 1.3.2 check; the e2e harness
(`openbot-next-hermes-pr`, `/af` mount) can run it with these patched files afterwards.

## Install

Per line, with Derek's go per line, by Main: KB `internal-ops/lbai-team/GATEWAY_INSTALL_SEND_FILE_HERMES.sh`
(`DRY_RUN=1` default; backup `.bak.<TS>-pre-send-file` beside each file; in-flight guard; restarts only that
line's adapter unit; offline check of the installed modules; rollback line printed). Order: Alfred, then the other
Hermes adapters; Beck is a client pilot and needs its own go.

Run the tests from the repository root: `python3 -I ops/send-file-narrow/test_send_file_patch.py`.

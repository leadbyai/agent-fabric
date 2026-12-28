# Answering an agent's question from OpenBot (Herdr gateway)

When a Claude Code agent stops on a question or an approval in its Herdr pane, Herdr marks it
`blocked`. Without this feature the gateway holds new messages and tells the person to answer on the
agent's own screen. With it, the Bot's owner can answer from their one-to-one OpenBot chat.

**Off by default.** Two settings, both required:

```ini
# systemd drop-in for the gateway unit, e.g. /etc/systemd/system/<unit>.service.d/answer.conf
[Service]
Environment=OPENBOT_BRIDGE_ANSWER_QUESTIONS=1
Environment=OPENBOT_BRIDGE_ANSWER_ROUTES=main/w1:p2,ops/*
```

- `OPENBOT_BRIDGE_ANSWER_QUESTIONS=1` switches the feature on (any other value: off).
- `OPENBOT_BRIDGE_ANSWER_ROUTES` lists the routes where it applies: `session/pane` or `session/*`,
  comma-separated. There is no gateway-wide `*`. The gateway refuses to start when the switch is on and
  the list is empty or malformed, or when `question_answer.py` is missing.
- Works with or without the bounded queue (`OPENBOT_BRIDGE_BUSY_WAIT_SECONDS`): without it, the
  question reply replaces the old "Agent is blocked" refusal.

With the switch off, or on a route that is not listed, the gateway behaves exactly as before.

## What the person sees and sends

OpenBot keeps a chat's next message out while a run in that chat is open (a per-thread lock, in 1.0.x
and 1.2). So the gateway does **not** hold a message for a blocked pane in an answering chat: the run
ends at once, the message is **not** sent to the agent, and the reply shows the question:

> Your message wasn't sent to Demo because it's waiting on this question.
>
> Demo is asking (reply 1, 2, 3 or 5 to answer or "answer: &lt;your words&gt;"): Rollout: Which rollout
> should we use for the new reply checks? The staged one is slower but easier to undo.<br>
> 1) Staged rollout (Recommended)<br>
> &nbsp;&nbsp;&nbsp;Turn it on for one assistant first, then the rest a day later.<br>
> 2) All at once<br>
> &nbsp;&nbsp;&nbsp;Every assistant gets it today.<br>
> 3) Not yet<br>
> &nbsp;&nbsp;&nbsp;Keep today's behaviour.<br>
> 4) Type something. [send "answer: &lt;your words&gt;"]<br>
> 5) Chat about this

The gateway remembers, for that chat, the fingerprint of the question it showed, for
`OPENBOT_BRIDGE_QUESTION_HOLD_SECONDS` (at least a minute). A later message in that chat that is not an
answer is held as before (that chat has already seen the question); a later message while a different
question is open ends its run with that question in the same way. A retried run gets the same reply.
Group chats, client keys and unlisted routes keep today's behaviour (held, generic line). A question asked
during a turn that is already running is shown in the progress line, as before.

The person's next message answers the question **only** if it is exactly:

- one of the option numbers (`2`), or
- one option's whole label, case-insensitive and trimmed (`all at once`). A trailing
  `(Recommended)` may be left out.

**Own words** need both of these:

- the dialog itself offers a type-your-own row ("Type something.", "Other"), and
- the explicit form **`answer: <your words>`** (case-insensitive, one line, at most 500 characters,
  not starting with `-`: Herdr would read that as an option).
  `answer: 2` or `answer: All at once` picks that option, as if sent bare.

Anything else (`go with 2`, `yes`, `2.`, a sentence) is an ordinary message: it stays held and goes to
the agent as a prompt once the question is answered, as before. It is never typed into a dialog.

The run's reply says what happened: `Answered: All at once` (or `Answered with your own words (29
characters).`), followed by "Send your earlier message again if it still applies.", or
`Not answered: <reason>. Nothing was typed.` A message handled as an answer is never sent to the agent
as a prompt.

## Questions asked during a running request

The common case: the agent asks while it works on a message that was already submitted. Without this,
that run holds (progress line only) and keeps OpenBot's thread lock, so nothing can answer it.

- In a chat that may answer (switch on, route listed, one-to-one, OpenBot's own credentials, Claude
  Code), and only for a dialog that is shown whole (no `problem()`) with at least one option the chat
  may choose, the run ends at once with: "<agent> needs an answer before it can finish your message.",
  then the full question with every option and description, then "Reply 1–N to answer" (and the
  `answer:` form when offered). Otherwise (switch off, route not listed, a group chat, a client key, a
  dialog that is cut, or one whose only options keep a permission) the run holds as before, with the
  line "<agent> has your message and is waiting for an answer on its own screen."
- The message was submitted once. Its ledger row is finished with that reply and
  `reply_source=question`, so a retried run replays it and nothing is sent again. The offer for that
  chat remembers the request's marker and agent session along with the fingerprint.
- A later matching message answers through the same guarded path, then waits for the **original**
  request's reply (its marker first, then its own turn in the agent's transcript, with the same settle
  and "unknown means wait" rules) and returns it: `Answered: <label>.` followed by that reply. The
  answering run's own row records `reply_source=answer`; the original row is never finished again.
- If the agent asks again while that run waits, the run ends the same way with the new question, and
  the new offer carries the same original request forward.
- **Answered on the agent's own screen instead, or the offer expired:** the gateway sends nothing more
  for that request. Its run already ended, the next message's run correlates only its own request, and
  this repository has no live-session import. The reply stays on the agent's own screen, and reaches
  OpenBot only where a separate live-session sync is set up for that Bot. The ending reply says so: "If
  you answer on its own screen instead, that reply won't come to this chat: it stays on <agent>'s own
  screen, and in its live session where one is set up."
- **Files come back with the answer.** The offer also records the original request's outbox, exactly
  as it was prepared (marker, working folder, dynamic route). The answering run attaches the files the
  agent saved there the way the original run would have: `send_file` calls on OpenBot 1.2+ when the
  answering request offers that tool, otherwise inline pictures plus OpenBot's file hand-back (the
  client-key branch is unchanged, and client keys can't answer anyway). Only that marker's own folder
  is read (a real directory, no symlink); no other marker's outbox, the answering run's included, is
  ever opened. A chained question carries the outbox forward with the marker.
- Follow-up: the OpenBot browser opened for the original request closes when that request's run ends.

## Shown in full, or not answerable

The person sees exactly what they approve: the whole question (on a tool approval, the whole command),
whitespace collapsed and secrets redacted as in the activity line, up to 1,500 characters, and every
option's whole label (up to 300 characters) with, under it, its whole description (up to 300
characters). Everything that is fingerprinted is shown. Nothing is cut. The gateway refuses to offer a dialog,
types nothing into it, and tells the chat to answer it on its own screen when:

- the dialog's top (its rule or `☐` header) was not found within 60 lines above option 1, so the
  dialog is not wholly on the screen (a long command can scroll its top away in a short pane);
- the question would have to be cut to show it (over 1,500 characters after redaction); or
- any option's label or description would have to be cut (over 300 characters each).

Such a dialog is never fingerprinted, so no later message can answer it. The message that ended the
run says: "<agent> is waiting on a question that can't be answered from here: <reason>. Answer it on
its own screen."

## An MCP server asks for confirmation

While a tool call runs, its MCP server may ask the person to confirm it. Claude Code draws that as
"MCP server “…” requests your input", the server's message, and an unnumbered Accept / Decline. It is
offered as `1) Accept` `2) Decline`, answered by number or label like any other question.

- **Only the pure confirmation.** A form (any field to fill in or choose), a link to open, a message with
  a blank or indented line (it can't be told from a form's field), and a message Claude Code cut (it drew
  three lines of a longer one, then "… (+2 more lines)") are not offered: the run holds, and the answer is
  given on the agent's own screen.
- **The tool call is shown with it.** A yes approves that call, so the question carries the tool's name and
  its whole input, line breaks kept, up to 4,000 characters. The call and its id are part of the
  fingerprint: an answer never reaches the same words about another call.
- **Nothing in it is out of sight.** OpenBot's code block neither wraps nor grows, so rows are folded to 30
  columns (what a phone 360 px wide shows; a folded row goes on after "↪"), and a call of more than 18 rows
  is shown in numbered parts. A call counts as one that can't be shown when it holds more than two blank rows
  in a row, more than 200 rows, or a character outside ordinary letters, signs and emoji (some draw as
  nothing, very wide, or from right to left).
- **It is never shown with a gap.** A call holding anything redaction would hide counts as one that can't be
  shown. UUIDs and long names of words joined by "_" are not taken for secrets here, because they say which
  row or table is meant. Another run of 32 or more characters is, a long camelCase name included.
- **When the call can't be shown, Accept is `[only on its screen]`** and only Decline can be chosen; the
  question says why and where to read the call. That is so when the call is too long, holds what looks like
  a secret or could hide part of itself (both above), or can't be tied to the question without doubt. It is tied only when the agent's transcript shows exactly one open call, recorded as sent
  (`call-started`: checked on Claude Code 2.1.353 and 2.1.358; 2.1.346 has no such record), to the server
  that asks, and no helper agent of that session has a call to that server open. With
  `OPENBOT_BRIDGE_TRANSCRIPT_FALLBACK=0`, or a pane on a remote machine, the transcript is not read.
- **Two calls made together:** the first one's question shows its call. The second one's may not, because
  Claude Code can write the first result only once both have ended; until then two calls are open.
- **A `PreToolUse` hook that rewrites a call's input** is a limit: while the question is open the
  transcript holds only the input the model wrote, so that is what the chat shows. Once a hook's change to
  a tool is in the transcript, Accept is no longer offered for that tool, but the first such call is not
  caught. Don't list a route whose agent has a hook that rewrites MCP calls.
- **Keys.** The cursor starts on Accept or Decline, so "untouched" means where it was when this chat was
  shown the question. Up and Down both go to the other choice. One key is sent, the screen is read until it
  shows the move, then one `Enter`; a refused or failed attempt puts the cursor back.

Checked live on Claude Code 2.1.358 with a local test server whose tools only ask: accepted and declined
through `question_answer.Driver`, two calls together and in a row, a helper agent's call, and refusals (the
cursor moved by hand; the call changed before and during the answer, simulated by the check's script). The
captured screen is `tests/fixtures/screens/claude-mcp-confirm-live.txt`.

## Safety rules

- **A progress line never counts as showing a question.** OpenBot cuts it to one short row. Only a reply
  that carries the whole question makes it answerable. A message held behind a question this chat was shown
  only renews its time limit, and the request the question belongs to is kept.
- **Only a question this chat was shown.** The question reply records, per chat (OpenBot thread), the
  fingerprint of the question it showed: sha256 of the parsed question text and options (labels and
  descriptions, not the cursor). An answer counts only while that fingerprint is unchanged. `answer:`
  sent before the chat has seen the question shows it first and types nothing.
- **Checked in one step, immediately before any key**, under a per-pane lock: Herdr reports the pane
  `blocked` and the same agent session; the dialog on screen has the same fingerprint; its cursor still
  rests on option 1, or for an Accept / Decline where it was when shown (nobody is using it on the
  agent's own screen); and the prompt has no unsent draft
  (read with styling, as `model_control.py` does, so a dim placeholder is not a draft). If anything
  changed, nothing is typed and the reply shows the new question, which that chat may then answer.
- **Only that pane gets keys**: `Down`/`Up` to the option, each move re-read and checked, then one
  `Enter` on the verified row. Own words: move to the text row, type them with `herdr pane send-text`
  (no Enter; `agent prompt` refuses blocked agents by design), check they show, then `Enter`. A change
  part-way stops the attempt and puts the cursor back on option 1. The answer is reported only once the
  dialog has gone from the screen; otherwise the reply says it was sent but not confirmed.
- **Never from OpenBot**: options that keep a permission past this one request ("Yes, and don't ask
  again…", "always allow", "for this session", auto mode, "remember…", and the like, matched on the
  label and its wrapped detail lines). They are refused with a plain message and marked
  `[only on its screen]` where the question is shown.
- **Never from group chats.** OpenBot 1.2.14 sends a one-to-one chat's user message with a bare UUID
  `id` and a group chat's with `group-user:<id>:<agent>`. Only the bare-UUID shape may answer; any other
  shape, or none, never does. A group's held line stays the generic one.
- **Never with client keys** (`client_keys.py`). Only OpenBot's bridge-wide token or a route token may
  answer.
- **If a Bot is ever published or shared, take its route off `OPENBOT_BRIDGE_ANSWER_ROUTES` first** (and
  restart the gateway); the gateway cannot see share state.
- **The journal records what is on.** At startup the gateway logs one line: `answering off`, or
  `WARNING: answering pane questions from OpenBot is ON for these routes (…): <session/pane, …>`.
- **Owner versus shared one-to-one chats.** The gateway cannot tell the Bot's owner from a person the
  Bot is shared with in their own one-to-one chat: OpenBot sends the same request shape and the same
  credential for both. That is why the route list exists: list only routes whose Bot is not shared
  one-to-one with anyone who should not answer the operator's questions (the same judgement as
  `OPENBOT_BRIDGE_SHOW_QUESTION_TEXT`).
- **Retries never type twice.** With the ledger on, the attempt is reserved as a ledger row before any
  key and finished with its reply (`reply_source=answer`); a retried run replays that reply. A run that
  ended by showing the question is a ledger row too (`marker=question`), so its retry gets the same reply
  and is never held or sent. Without a ledger, in-memory lists do the same.
- Claude Code panes only. A message with attachments is never an answer.

## Verified live

Checked on Claude Code 2.1.346 and Herdr 0.9.5 in a throwaway pane on a separate Herdr server (its own
config, runtime directory and socket; no OpenBot Bot), driving `question_answer.Driver` through the
gateway's own `HerdrPane`:

- a Bash approval ("Yes" once, `Enter` only; "always allow" and "switch to auto mode" refused);
- an AskUserQuestion dialog answered by label, and another with own words via `answer:`
  (`herdr pane send-text <pane> <words>`, then `Enter`).

Each dialog parsed whole with a stable fingerprint, closed after the answer, and Claude carried on.
The captured screens are `tests/fixtures/screens/claude-*-live.txt` (working-folder path replaced by a
neutral one of the same length). The live run found that Herdr takes no `--` before the pane id, so
none is passed and words starting with `-` are refused; a failed send now puts the cursor back on
option 1.

## Audit

One journal line per attempt, including refusals:

```
question answer pane=main/w1:p2 fingerprint=<sha256> option="All at once" result=answered at=2026-12-12T20:16:45Z
question answer pane=main/w1:p2 fingerprint=<sha256> option="Type something." result=answered at=… free_text_chars=29 free_text_sha256=<sha256>
```

Own words are kept only as their length and sha256, never the words, in the journal and in the
ledger's reply text. Results: `answered`, `changed`, `busy`, `failed`, `unconfirmed`, `unreachable`,
`refused_<reason>`.

## Rollback

Remove the drop-in (or set `OPENBOT_BRIDGE_ANSWER_QUESTIONS=0`) and restart the gateway: the behaviour
is then exactly as before. Or reinstall the previous gateway release with `install.sh`.

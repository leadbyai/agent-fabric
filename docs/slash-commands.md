# Slash commands from OpenBot

A person's message reaches an agent wrapped in the gateway's request prompt (request tag, reply markers, file hints). A leading "/" therefore never starts the agent's input, and "/compact" arrives as words. Commands take a separate path.

**List:** `GET /sessions/<s>/agents/<pane>/commands`, authorized with the same route token as the agent's ag-ui route. It returns `{agent, supported, commands: [{name, description, source, ownerOnly}]}`. Each agent's list is its own:
- **Claude Code:** a reviewed subset of built-ins (compact, context, cost, review, security-review, pr-comments), plus the custom commands and skills it would load itself. Those are read from `<cwd>/.claude/{commands,skills}` and `<CLAUDE_CONFIG_DIR>/{commands,skills}` of the pane's own process, with descriptions from their front matter. Symlinked folders are not read.
- **Hermes:** a reviewed subset of TUI commands (status, context, usage, compress, review, plan, btw, diff, version, profile), plus the profile's skills.
- **Claude SDK bridge:** `GET /commands` lists the safe built-ins plus the `slash_commands` the SDK reported at the last init.

**Running one:** OpenBot sends the command in `forwardedProps.lbaiCommand` (and `lbaiOwner: true` when the person owns the Bot).
- The gateway checks it against the agent's own list and the block list.
- Then it types exactly `/name args`, with no wrapper or markers.
- The reply:
  - **Claude:** the command's printed output (`<local-command-stdout>`) or the final text of the turn it started, from the pane's own transcript after the byte offset taken before typing.
  - **Hermes:** the lines it printed on the screen.
- A refused command answers with one sentence and types nothing.
- The ledger records `source = "command"`.
- On the SDK bridge, every message that starts with "/" runs as a command, so typed text passes the same check.

**Never typed, whatever the caller sends:**
- anything that ends, replaces or reconfigures the session (clear, new, resume, rewind, exit, model, config, …);
- interactive screens;
- sign-in, install and update commands;
- every name not in the agent's own list.

**Owner only:** commands that rewrite the agent's context (Claude /compact, Hermes /compress) need `lbaiOwner`.

**Wait:** `OPENBOT_BRIDGE_COMMAND_WAIT_SECONDS` (default 900) is how long a command may run before its answer is left on the agent's own screen.

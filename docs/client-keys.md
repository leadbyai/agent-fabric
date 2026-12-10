# Client keys: separate, revocable keys for apps other than OpenBot

A gateway's own keys (bridge-wide, per-agent, per-profile, discovery) belong to OpenBot. Another app
that talks to the same gateway, such as an Open WebUI front end, gets its **own named key** from a
client key file instead of a copy of OpenBot's:

- revoking it never touches OpenBot (delete its line; effective at the next request, no restart);
- each request it makes is logged as `client=<name> <method> <path>` (`client=<name> refused ...`
  when it asks for something it may not do);
- it can only **list agents, follow its own requests and send prompts**; changing an agent's model
  is off unless its line grants `model`, and every other route is refused;
- it can be scoped to one agent, one profile, **a whole Herdr session** (new sub-agent panes in that
  session included), list-only, or the whole gateway.

Optional and additive: a gateway without `OPENBOT_BRIDGE_CLIENT_KEYS_FILE` behaves exactly as before,
and no Bot or OpenBot setting changes.

## File format

One scope per line, `#` comments, **only SHA-256 hashes** of the keys:

```
# <client>  <scope>       <sha256 of the key>  [model]
openwebui   lbai/*        <hash>   # Herdr: every agent in session "lbai", now and later
openwebui   3WM/w1:p2     <hash>   # Herdr: one agent pane
openwebui   discovery     <hash>   # Herdr: list agents only (gateway lines with a discovery credential)
openwebui   *             <hash>   # every agent/profile this gateway serves
openwebui   atlas         <hash>   # Hermes: one profile
ops         lbai/w1:p4    <hash>  model   # Herdr: may also read and switch that agent's model
```

What a client key may do is an allowlist, the same on every line:

| Gateway | Allowed | With `model` |
|---|---|---|
| Herdr | `GET /agents`, `GET /attention`, `GET /requests/<id>`, `POST /sessions/<s>/agents/<pane>/ag-ui` | also `GET` and `PUT .../model` |
| Hermes | `GET /agents`, `GET /requests/<id>`, `POST /profiles/<p>/ag-ui` | (not available) |

Anything else, including the legacy single-agent routes and any route added later, gets 401.

- A key may appear on several lines of the **same** client; its scopes add up.
- One key never belongs to two clients, and never equals one of the gateway's own keys (refused).
- Scopes only ever narrow what the gateway already serves (`HERDR_SESSIONS`, `HERMES_PROFILES`).
- The gateway's own keys are checked first.
- **One conversation per agent.** A Herdr agent has a single conversation, so prompts from an app
  land in the same chat as OpenBot's. Scope an app's key to agents set aside for it, not to a
  session where people are working.

## Issue a key

```bash
key=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
printf 'openwebui lbai/* %s\n' "$(printf %s "$key" | sha256sum | cut -d" " -f1)" | sudo tee -a FILE >/dev/null
# hand "$key" to the app's operator over a private channel; it is not stored on the gateway
```

## Where the file lives

**Herdr gateway (system service):** root-owned, not group/other-writable, readable by the gateway
user, e.g.

```bash
sudo install -d -m 0750 -o root -g "$RUN_USER" /etc/agent-fabric/client-keys
sudo install -m 0640 -o root -g "$RUN_USER" /dev/null /etc/agent-fabric/client-keys/herdr.sha256
sudo bash install.sh ...existing flags... --client-keys-file /etc/agent-fabric/client-keys/herdr.sha256
```

**Hermes gateway (user service):** the Hermes user's own file, mode 0600, e.g.
`~/.config/agent-fabric-hermes/client-keys.sha256`, passed as
`bash install-hermes.sh ...existing flags... --client-keys-file ~/.config/agent-fabric-hermes/client-keys.sha256`.

The file is read in place (not through `LoadCredential`, which copies at start), so edits apply
without a restart. The path may only contain letters, digits, `.`, `_`, `-` and `/` (it is written
into the service settings). **On every reload** the gateway checks that the file is a regular file
(not a symlink) and that neither it nor its directory is owned by anyone but root or the gateway's
user, or is writable by group or others.

## Revoke

Delete the line (or the whole file). The next request with that key gets 401. If the file becomes
invalid or unreadable, or fails the ownership check above, **all** client keys stop working until it is fixed
(fail closed, logged); OpenBot's keys are unaffected. At start, an invalid file stops the gateway
with a clear error instead.

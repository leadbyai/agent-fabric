# Client keys: separate, revocable keys for apps other than OpenBot

A gateway's own keys (bridge-wide, per-agent, per-profile, discovery) belong to OpenBot. Another app
that talks to the same gateway, such as an Open WebUI front end, gets its **own named key** from a
client key file instead of a copy of OpenBot's:

- revoking it never touches OpenBot (delete its line; effective at the next request, no restart);
- each request it makes is logged as `client=<name> <method> <path>`;
- it can be scoped to one agent, one profile, **a whole Herdr session** (new sub-agent panes in that
  session included), list-only, or the whole gateway.

Optional and additive: a gateway without `OPENBOT_BRIDGE_CLIENT_KEYS_FILE` behaves exactly as before,
and no Bot or OpenBot setting changes.

## File format

One scope per line, `#` comments, **only SHA-256 hashes** of the keys:

```
# <client>  <scope>       <sha256 of the key>
openwebui   lbai/*        <hash>   # Herdr: every agent in session "lbai", now and later
openwebui   3WM/w1:p2     <hash>   # Herdr: one agent pane
openwebui   discovery     <hash>   # Herdr: list agents only (gateway lines with a discovery credential)
openwebui   *             <hash>   # every agent/profile this gateway serves
openwebui   atlas         <hash>   # Hermes: one profile
```

- A key may appear on several lines of the **same** client; its scopes add up.
- One key never belongs to two clients, and never equals one of the gateway's own keys (refused).
- Scopes only ever narrow what the gateway already serves (`HERDR_SESSIONS`, `HERMES_PROFILES`).
- The gateway's own keys are checked first.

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
without a restart.

## Revoke

Delete the line (or the whole file). The next request with that key gets 401. If the file becomes
invalid, unreadable or group/other-writable, **all** client keys stop working until it is fixed
(fail closed, logged); OpenBot's keys are unaffected. At start, an invalid file stops the gateway
with a clear error instead.

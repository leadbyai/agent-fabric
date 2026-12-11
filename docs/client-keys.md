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
# <client>  <scope>       <sha256 of the key>   [model-switch]
openwebui   lbai/*        <hash>   # Herdr: every agent in session "lbai", now and later
openwebui   3WM/w1:p2     <hash>   # Herdr: one agent pane
openwebui   discovery     <hash>   # Herdr: list agents only (gateway lines with a discovery credential)
openwebui   *             <hash>   # every agent/profile this gateway serves
openwebui   atlas         <hash>   # Hermes: one profile
ops         3WM/w1:p2     <hash>   model-switch   # may also switch that agent's model
```

- A key may appear on several lines of the **same** client; its scopes add up.
- One key never belongs to two clients, and never equals one of the gateway's own keys (refused).
- Scopes only ever narrow what the gateway already serves (`HERDR_SESSIONS`, `HERMES_PROFILES`).
- The gateway's own keys are checked first.
- `*` covers every agent route (`/sessions/<s>/agents/<p>/ag-ui`, `/agents`, `/attention`, each agent's
  `/model` read) or every served Hermes profile. It never covers the legacy single-agent routes
  (`/ag-ui`, `/agent`); those stay with the gateway's own bridge-wide key.
- **Model switching is opt-in per key** (`model-switch` on any line of that key). Without it a client
  key can read an agent's model but `PUT .../model` answers 403 `model_switch_not_allowed`: a switch
  would change the agent for OpenBot's users too.

## Routes a client key may use (allowlist)

Client keys are deny-by-default: every route not listed answers 401 and is logged as
`client=<name> refused <method> <path>`. New routes added to the gateway later stay closed to them.

- Herdr: `GET /agents`, `GET /attention`, `GET /requests/<id>`, `POST /sessions/<s>/agents/<pane>/ag-ui`,
  and, on lines with model switching, `GET /sessions/<s>/agents/<pane>/model` and `PUT .../model`
  (403 unless the key has `model-switch`). This line has no model routes.
- Hermes: `GET /agents`, `GET /requests/<id>`, `POST /profiles/<profile>/ag-ui`.

Scopes still apply inside these routes.

## What a client key can and cannot see

- It sees only the request ids **it started itself** on `/requests/<id>` and `/attention`; OpenBot's
  request ids (and so OpenBot users' replies) read as unknown. Ownership is kept in memory, so after a
  gateway restart a client's older ids read as unknown too.
- Its thread ids live in their own namespace (`client-<name>/<thread>`): it can never name an OpenBot
  thread, so it never resumes OpenBot's Hermes session or replays an OpenBot run.
- Client keys share **2 in-flight requests, for all clients together** (queued or running), so at
  most 2 of the gateway's 8 run slots. Past that they get 503 `client_capacity`; OpenBot's requests never count against this, so
  a client can't fill the gateway's queue or run slots.
- A key revoked while its request waits in the queue sends nothing: it is re-checked before any file
  is written into the agent's or profile's folder and again just before the prompt goes in.
- A client's run ends after **30 minutes** (`OPENBOT_BRIDGE_CLIENT_RUN_SECONDS`, 60–7200): it gets
  `RUN_ERROR` and its slot is released. The agent may still finish its turn; nothing is resubmitted,
  and a reply that lands just after the limit leaves that request marked `uncertain` in the ledger.
  OpenBot's own runs keep the gateway's normal limits. A bad value is logged loudly and 1800 is used;
  it never stops the gateway.
- Thread ids starting with `client-` are the clients' own: on a gateway with client keys configured,
  OpenBot's keys are refused (400) if they name one. A client never opens an operator-bound Hermes
  thread; on a gateway with native attach on, client keys are refused and `/agents` lists no
  profiles to them.
- No OpenBot browser and no `send_file` hand-back for client requests: pictures come back inline.
- **Design point:** a Herdr pane is one conversation. An app reaching a pane shares that conversation
  with OpenBot's users of the same pane, and the agent may repeat what it saw. `lbai/*` reaches LBAI
  Main and every agent started in that session later. Give apps their own test agents/panes.

## Issue a key

```bash
python3 client_keys.py issue openwebui 3WM/w1:p2 | sudo tee -a FILE >/dev/null   # --model-switch to allow switching
# the key is printed once on the terminal (stderr): hand it to the app's operator over a private
# channel; it is stored nowhere. Only the hash line(s) go to stdout, and so into the file.
```

The helper makes the key and its line together, so a failed key generation can never leave the hash
of an empty key in the file (that hash is refused anyway, and an empty `Bearer ` never matches).

## Where the file lives

The path may use only letters, digits and `_ . / -` (it goes into a systemd line). At every load the
gateway opens the file **without following symlinks**, checks the open file (regular file, allowed
owner, not group/other-writable, at most 1 MiB) and reads it from that same descriptor; it also checks
the folder and every folder above it, reached one step at a time without following symlinks: each must
be owned by root or an allowed owner, and writable by nobody else (no other-write; group-write only
when the group is the owner's own private group, as on umask 002 hosts: the owner's primary group,
of the same name, the only group with that number, with no listed members, no other user's primary
group, and never group 0). The user and group lists come from the system's name service; users
or groups that only a directory service (SSSD/LDAP) can enumerate may be missed, so on such hosts
prefer folders that are not group-writable at all. A root-owned sticky folder
such as `/tmp` may sit *above* the key's folder; the key's own folder is never sticky. The installers refuse the same.
In practice: keep the Herdr file under `/etc`, never under a home folder, `/tmp` or `/var/tmp` (the
Herdr service runs with a private `/tmp`, so it could not see the file). If a folder on the way is
group-writable by a shared group, fix it with `chmod g-w <folder>`.
Anything else disables client keys until fixed.

**Herdr gateway (system service):** file **and folder** root-owned, not group/other-writable, readable
by the gateway user (its agents run as that user, so it must never own them), e.g.

```bash
sudo install -d -m 0750 -o root -g "$RUN_USER" /etc/agent-fabric/client-keys
sudo install -m 0640 -o root -g "$RUN_USER" /dev/null /etc/agent-fabric/client-keys/herdr.sha256
sudo bash install.sh ...existing flags... --client-keys-file /etc/agent-fabric/client-keys/herdr.sha256
```

**Hermes gateway (user service):** the Hermes user's own file at mode 0600, or a root-owned file at
mode 0640 with a group the Hermes user is in (preferred, see below; the installer checks the user can
read it), in folders not writable by
group/others (a private-group `~/.config` at 0775 is fine), e.g.
`~/.config/agent-fabric-hermes/client-keys.sha256`, passed as
`bash install-hermes.sh ...existing flags... --client-keys-file ~/.config/agent-fabric-hermes/client-keys.sha256`.

Known limit (Hermes): a file owned by the Hermes user can be edited by any Hermes agent running as
that user, which could add a `*` key. Where possible make it root-owned and readable by that user
(`root:<user> 0640` in a root-owned folder); the gateway accepts root as owner on Hermes too.

The file is read in place (not through `LoadCredential`, which copies at start), so edits apply
without a restart.

## Revoke

Delete the key's line. To revoke **every** client key, **empty the file** (`sudo truncate -s 0 FILE`).
The next request with a revoked key gets 401; nothing restarts.

If the file becomes missing, invalid, unreadable, a symlink, wrongly owned or group/other-writable,
**all** client keys stop working until it is fixed (fail closed, logged); OpenBot's keys are
unaffected. The same holds at start: the gateway starts and serves OpenBot, logs
`CLIENT KEYS DISABLED at start (<path>): <reason>`, and picks the keys up once the file is fixed. Only a
malformed path setting stops the gateway at start.

## This line (Hermes on 7b8deb6)

- This line's Herdr installer (`install.sh`) does **not** take `--client-keys-file`. For a Herdr
  gateway on this line, set `OPENBOT_BRIDGE_CLIENT_KEYS_FILE=<path>` in the gateway's environment by
  hand (same file and folder rules as above; not under `/tmp` or `/var/tmp`, which a PrivateTmp unit
  can't see; no installer checks this for you on this line), install `client_keys.py` next to
  `bridge.py`, and restart the gateway. `install-hermes.sh --client-keys-file` works as described.
- A Hermes gateway with native attach on (`HERMES_ALLOW_NATIVE_ATTACH=1`, which pins OpenBot threads
  to existing native Hermes sessions) refuses every client key with 404, and a client never opens a
  thread an operator bound to a native session.
- This line's Herdr bridge has no model switching and no OpenBot browser, so the `model-switch` flag
  and the browser note have no effect here; the flag is still accepted in the file.

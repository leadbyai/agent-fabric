"""Named client keys: extra, separately revocable keys for apps other than OpenBot.

Optional. A gateway without OPENBOT_BRIDGE_CLIENT_KEYS_FILE behaves exactly as before, and the
gateway's own keys (bridge-wide, per-agent, per-profile, discovery) always take precedence.

File format, one key scope per line (``#`` starts a comment). Only SHA-256 hashes are stored:

    <client> <scope> <sha256-hex> [model]

    openwebui  lbai/*        3f1c...   # Herdr: every agent in session "lbai", new panes included
    openwebui  3WM/w1:p2     3f1c...   # Herdr: one agent pane
    openwebui  discovery     9ab0...   # Herdr: may list agents, never prompt one
    openwebui  *             77de...   # every agent this gateway serves
    openwebui  atlas         3f1c...   # Hermes: one profile
    ops        lbai/w1:p4    5e2a...  model   # also may read and switch that agent's model

What a client key may do is an allowlist: list agents, read the status of its requests, and send
prompts (Herdr: GET /agents, /attention, /requests/<id>, POST .../ag-ui; Hermes: GET /agents,
/requests/<id>, POST /profiles/<p>/ag-ui). Herdr's GET and PUT .../model only on lines that grant
``model``.
Everything else, including legacy single-agent routes and any route added later, is refused.

A key may appear on several lines of the same client (its scopes add up); one key never belongs to
two clients, and never equals one of the gateway's own keys. The file is re-read when it changes,
so deleting a line revokes that key at the next request, without a restart. If the file becomes
unreadable or invalid, or is not safely owned (a symlink; owned by someone other than root or the
gateway's user; writable by group or others; or in such a directory), every client key stops
working (fail closed) until it is fixed. That check runs at start and on every reload.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import stat
import sys
import threading
from pathlib import Path

ENV_VAR = "OPENBOT_BRIDGE_CLIENT_KEYS_FILE"
CLIENT_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
HASH_RE = re.compile(r"[0-9a-fA-F]{64}\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
PANE_RE = re.compile(r"w[0-9A-Za-z]+:p[0-9A-Za-z]+\Z")
PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
ALL = "*"
DISCOVERY = "discovery"
PERMISSIONS = frozenset({"model"})  # opt-in extras beyond list + prompt

# The only requests a client key may make (method, path pattern, permission needed or None).
_ROUTE = r"/sessions/[A-Za-z0-9][A-Za-z0-9_-]{0,63}/agents/w[0-9A-Za-z]+:p[0-9A-Za-z]+"
ALLOWED = {
    "herdr": (
        ("GET", re.compile(r"/agents\Z"), None),
        ("GET", re.compile(r"/attention\Z"), None),
        ("GET", re.compile(r"/requests/[a-f0-9]{64}\Z"), None),
        ("POST", re.compile(_ROUTE + r"/ag-ui\Z"), None),
        ("GET", re.compile(_ROUTE + r"/model\Z"), "model"),
        ("PUT", re.compile(_ROUTE + r"/model\Z"), "model"),
    ),
    "hermes": (
        ("GET", re.compile(r"/agents\Z"), None),
        ("GET", re.compile(r"/requests/[a-f0-9]{64}\Z"), None),
        ("POST", re.compile(r"/profiles/[a-z0-9][a-z0-9_-]{0,63}/ag-ui\Z"), None),
    ),
}


def request_allowed(kind: str, method: str, path: str, permissions: frozenset[str]) -> bool:
    path = path.rstrip("/") or "/"
    return any(method == m and pattern.fullmatch(path) and (need is None or need in permissions)
               for m, pattern, need in ALLOWED[kind])


def bearer_digest(header: str) -> str | None:
    if not header.startswith("Bearer ") or len(header) > 4096:
        return None
    return hashlib.sha256(header[len("Bearer "):].encode("utf-8")).hexdigest()


def parse(text: str, kind: str) -> dict[str, tuple[str, frozenset[str], frozenset[str]]]:
    """``{digest: (client, scopes, permissions)}``. kind is "herdr" or "hermes"; raises ValueError
    naming the line."""
    if kind not in ("herdr", "hermes"):
        raise ValueError("kind must be herdr or hermes")
    keys: dict[str, tuple[str, set[str], set[str]]] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) not in (3, 4) or not CLIENT_RE.fullmatch(parts[0]) or not HASH_RE.fullmatch(parts[2]):
            raise ValueError(f"client key file line {number}: expected '<client> <scope> <64-hex sha256> [model]'")
        client, scope, digest = parts[0], parts[1], parts[2].lower()
        permissions = set(parts[3].split(",")) if len(parts) == 4 else set()
        if not permissions <= PERMISSIONS or (permissions and kind != "herdr"):
            raise ValueError(f"client key file line {number}: the only extra permission is 'model' (Herdr gateways)")
        if scope != ALL:
            if kind == "hermes":
                if not PROFILE_RE.fullmatch(scope):
                    raise ValueError(f"client key file line {number}: scope must be * or a profile name")
            elif scope != DISCOVERY:
                route = scope.split("/")
                if (len(route) != 2 or not SESSION_RE.fullmatch(route[0])
                        or not (route[1] == ALL or PANE_RE.fullmatch(route[1]))):
                    raise ValueError(f"client key file line {number}: scope must be *, discovery, "
                                     "<session>/* or <session>/<pane>")
        owner = keys.get(digest)
        if owner and owner[0] != client:
            raise ValueError(f"client key file line {number}: the same key is listed for two clients")
        entry = keys.setdefault(digest, (client, set(), set()))
        entry[1].add(scope)
        entry[2].update(permissions)
    return {d: (c, frozenset(s), frozenset(p)) for d, (c, s, p) in keys.items()}


class ClientKeys:
    """Thread-safe, hot-reloading view of one client key file."""

    def __init__(self, path: str | os.PathLike, kind: str, gateway_digests: set[str] | None = None,
                 log=None) -> None:
        self.path = Path(path)
        self.kind = kind
        self.gateway_digests = {d.lower() for d in (gateway_digests or set()) if d}
        self.log = log or (lambda msg: sys.stderr.write(f"[client-keys] {msg}\n"))
        self._lock = threading.Lock()
        self._stamp: tuple | None = None
        self._keys: dict[str, tuple[str, frozenset[str], frozenset[str]]] = {}
        self._reload(initial=True)

    # -- loading

    def _file_stamp(self) -> tuple | None:
        try:
            st, parent = os.lstat(self.path), os.lstat(self.path.parent)
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid,
                parent.st_ino, parent.st_mode, parent.st_uid)

    def _check_ownership(self) -> None:
        """Only root or the gateway's own user may be able to change the file or swap it out."""
        trusted = {0, os.geteuid()}
        st = os.lstat(self.path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise PermissionError("client key file must be a regular file, not a symlink")
        for what, info in (("client key file", st), ("its directory", os.lstat(self.path.parent))):
            if info.st_uid not in trusted:
                raise PermissionError(f"{what} must be owned by root or the gateway's user")
            if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise PermissionError(f"{what} must not be writable by group or others")

    def _reload(self, initial: bool = False) -> None:
        stamp = self._file_stamp()
        if stamp == self._stamp and not initial:
            return
        self._stamp = stamp
        try:
            if stamp is None:
                raise FileNotFoundError(str(self.path))
            self._check_ownership()
            keys = parse(self.path.read_text(encoding="utf-8"), self.kind)
            clash = self.gateway_digests.intersection(keys)
            if clash:
                raise ValueError("a client key equals one of the gateway's own keys")
        except (OSError, ValueError) as exc:
            if initial:
                raise
            self._keys = {}
            self.log(f"client keys disabled until the file is fixed: {exc}")
            return
        self._keys = keys
        clients = sorted({entry[0] for entry in keys.values()})
        self.log(f"loaded {len(keys)} client key(s) for {', '.join(clients) or 'no clients'}")

    def lookup(self, header: str) -> tuple[str, frozenset[str], frozenset[str]] | None:
        """(client, scopes, permissions) for this Authorization header, or None. Compares against
        every key."""
        digest = bearer_digest(header)
        if digest is None:
            return None
        with self._lock:
            self._reload()
            keys = self._keys
        found = None
        for expected, entry in keys.items():  # no early exit
            if hmac.compare_digest(digest, expected):
                found = entry
        return found

    # -- scopes in each gateway's own terms

    def herdr_access(self, header: str, method: str, path: str, all_routes, discovery):
        """(client, scope) in the Herdr gateway's own terms. scope is all_routes, discovery, or a
        frozenset of (session, pane) where pane may be "*" for a whole session; None when the key is
        unknown (client None) or the request is not one a client key may make (client set, so the
        gateway can log the refusal). discovery=None on a gateway line without a discovery
        credential: a discovery-only key then grants nothing there."""
        found = self.lookup(header)
        if found is None:
            return None, None
        client, scopes, permissions = found
        if not request_allowed("herdr", method, path, permissions):
            return client, None
        if ALL in scopes:
            return client, all_routes
        routes = frozenset(tuple(s.split("/", 1)) for s in scopes if s not in (ALL, DISCOVERY))
        if routes:
            return client, routes
        if DISCOVERY in scopes and discovery is not None:
            return client, discovery
        return client, None

    def hermes_access(self, header: str, method: str, path: str, profiles: tuple[str, ...]):
        """(client, the served profiles this key may use for this request). An unknown key gives
        (None, ()); a known key on a request it may not make, or with no served profile, gives
        (client, ()) so the refusal can be logged."""
        found = self.lookup(header)
        if found is None:
            return None, ()
        client, scopes, permissions = found
        if not request_allowed("hermes", method, path, permissions):
            return client, ()
        return client, tuple(p for p in profiles if ALL in scopes or p in scopes)


def from_env(kind: str, gateway_digests: set[str] | None = None, log=None) -> ClientKeys | None:
    """Call when a gateway starts (not at import: the Hermes gateway imports the Herdr one)."""
    path = os.environ.get(ENV_VAR, "").strip()
    return ClientKeys(path, kind, gateway_digests, log) if path else None


def digests_of(*, tokens=(), hashes=()) -> set[str]:
    """The gateway's own keys as SHA-256 digests, so a client key can never equal one of them."""
    out = {h.strip().lower() for h in hashes if h and h.strip()}
    out |= {hashlib.sha256(t.encode("utf-8")).hexdigest() for t in tokens if t}
    return out


def route_in_scope(scope, session: str, pane: str) -> bool:
    """Membership for a frozenset scope that may hold (session, "*") for a whole session."""
    return isinstance(scope, frozenset) and ((session, pane) in scope or (session, ALL) in scope)

"""Named client keys: extra, separately revocable keys for apps other than OpenBot.

Optional. A gateway without OPENBOT_BRIDGE_CLIENT_KEYS_FILE behaves exactly as before, and the
gateway's own keys (bridge-wide, per-agent, per-profile, discovery) always take precedence.

File format, one key scope per line (``#`` starts a comment). Only SHA-256 hashes are stored:

    <client> <scope> <sha256-hex>

    openwebui  lbai/*        3f1c...   # Herdr: every agent in session "lbai", new panes included
    openwebui  3WM/w1:p2     3f1c...   # Herdr: one agent pane
    openwebui  discovery     9ab0...   # Herdr: may list agents, never prompt one
    openwebui  *             77de...   # every agent this gateway serves
    openwebui  atlas         3f1c...   # Hermes: one profile

A key may appear on several lines of the same client (its scopes add up); one key never belongs to
two clients, and never equals one of the gateway's own keys. The file is re-read when it changes,
so deleting a line revokes that key at the next request, without a restart. If the file becomes
unreadable or invalid, every client key stops working (fail closed) until it is fixed.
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


def bearer_digest(header: str) -> str | None:
    if not header.startswith("Bearer ") or len(header) > 4096:
        return None
    return hashlib.sha256(header[len("Bearer "):].encode("utf-8")).hexdigest()


def parse(text: str, kind: str) -> dict[str, tuple[str, frozenset[str]]]:
    """``{digest: (client, scopes)}``. kind is "herdr" or "hermes"; raises ValueError naming the line."""
    if kind not in ("herdr", "hermes"):
        raise ValueError("kind must be herdr or hermes")
    keys: dict[str, tuple[str, set[str]]] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 3 or not CLIENT_RE.fullmatch(parts[0]) or not HASH_RE.fullmatch(parts[2]):
            raise ValueError(f"client key file line {number}: expected '<client> <scope> <64-hex sha256>'")
        client, scope, digest = parts[0], parts[1], parts[2].lower()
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
        keys.setdefault(digest, (client, set()))[1].add(scope)
    return {d: (c, frozenset(s)) for d, (c, s) in keys.items()}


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
        self._keys: dict[str, tuple[str, frozenset[str]]] = {}
        self._reload(initial=True)

    # -- loading

    def _file_stamp(self) -> tuple | None:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid)

    def _reload(self, initial: bool = False) -> None:
        stamp = self._file_stamp()
        if stamp == self._stamp and not initial:
            return
        self._stamp = stamp
        try:
            if stamp is None:
                raise FileNotFoundError(str(self.path))
            if stamp[3] & (stat.S_IWGRP | stat.S_IWOTH):
                raise PermissionError("client key file must not be writable by group or others")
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
        clients = sorted({c for c, _ in keys.values()})
        self.log(f"loaded {len(keys)} client key(s) for {', '.join(clients) or 'no clients'}")

    def lookup(self, header: str) -> tuple[str, frozenset[str]] | None:
        """(client, scopes) for this Authorization header, or None. Compares against every key."""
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

    def herdr_access(self, header: str, all_routes, discovery):
        """(client, scope) in the Herdr gateway's own terms, or (None, None). scope is all_routes,
        discovery, or a frozenset of (session, pane) where pane may be "*" for a whole session.
        discovery=None on a gateway line without a discovery credential: a discovery-only key then
        grants nothing there."""
        found = self.lookup(header)
        if found is None:
            return None, None
        client, scopes = found
        if ALL in scopes:
            return client, all_routes
        routes = frozenset(tuple(s.split("/", 1)) for s in scopes if s not in (ALL, DISCOVERY))
        if routes:
            return client, routes
        if DISCOVERY in scopes and discovery is not None:
            return client, discovery
        return None, None

    def hermes_access(self, header: str, profiles: tuple[str, ...]):
        """(client, the served profiles this key may use), or (None, ())."""
        found = self.lookup(header)
        if found is None:
            return None, ()
        client, scopes = found
        allowed = tuple(p for p in profiles if ALL in scopes or p in scopes)
        return (client, allowed) if allowed else (None, ())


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

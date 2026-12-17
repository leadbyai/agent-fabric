"""Named client keys: extra, separately revocable keys for apps other than OpenBot.

Optional. A gateway without OPENBOT_BRIDGE_CLIENT_KEYS_FILE behaves exactly as before, and the
gateway's own keys (bridge-wide, per-agent, per-profile, discovery) always take precedence.

File format, one key scope per line (``#`` starts a comment). Only SHA-256 hashes are stored:

    <client> <scope> <sha256-hex> [model-switch]

    openwebui  lbai/*        3f1c...   # Herdr: every agent in session "lbai", new panes included
    openwebui  3WM/w1:p2     3f1c...   # Herdr: one agent pane
    openwebui  discovery     9ab0...   # Herdr: may list agents, never prompt one
    openwebui  *             77de...   # every agent this gateway serves (never the legacy routes)
    openwebui  atlas         3f1c...   # Hermes: one profile

``model-switch`` (optional, on any line of that key) lets the key change an agent's model; without it
a client key may read the model but never switch it. A key may appear on several lines of the same
client (its scopes add up); one key never belongs to two clients, and never equals one of the
gateway's own keys. The file is re-read when it changes, so deleting a line revokes that key at the
next request, without a restart. Emptying the file revokes every key. If the file becomes missing,
unreadable, unsafe or invalid, every client key stops working (fail closed) until it is fixed; the
gateway itself keeps serving OpenBot, at start too (logged loudly).

Safety (checked at every load, not only at install): the file is opened without following
symlinks, must be a regular file owned by an allowed owner (root for the Herdr gateway; root or the
gateway's own user for the user-level Hermes gateway), not group/other-writable, at most 1 MiB, and
read from the same descriptor that was checked. Its folder must be owned by an allowed owner and not
group/other-writable, and every folder above it must be owned by root or an allowed owner, be no
symlink, and not be group/other-writable (a root-owned sticky folder such as /tmp is allowed).

Run ``python3 client_keys.py issue <client> <scope> [<scope> ...] [--model-switch]`` to make a key:
it prints the key once on stderr (for the app's operator) and only the line(s) to add to the file on
stdout, so ``... | sudo tee -a FILE`` never writes the key itself into the file.
"""

from __future__ import annotations

import collections
import hashlib
import hmac
import os
import re
import secrets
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
PATH_RE = re.compile(r"/[A-Za-z0-9_./-]+\Z")
ALL = "*"
DISCOVERY = "discovery"
MODEL_SWITCH = "model-switch"
EMPTY_KEY_DIGEST = hashlib.sha256(b"").hexdigest()
MAX_FILE_BYTES = 1024 * 1024
# Client-key requests in flight (queued or running) at once: per client, and all clients together.
# The gateway's own keys never count, so OpenBot always keeps the rest of the queue and run slots.
CLIENT_MAX_INFLIGHT = 2
CLIENTS_MAX_INFLIGHT = 2
CLIENT_THREAD_PREFIX = "client-"
# A client's run ends (RUN_ERROR, slot released) after this many seconds; OpenBot's runs are unchanged.
RUN_SECONDS_ENV = "OPENBOT_BRIDGE_CLIENT_RUN_SECONDS"
RUN_SECONDS_DEFAULT = 1800
RUN_SECONDS_MAX = 7200
O_PATH = getattr(os, "O_PATH", 0)  # Linux: search-only folders (0711, 0751) still open


def bearer_digest(header: str) -> str | None:
    if not header.startswith("Bearer ") or len(header) > 4096:
        return None
    key = header[len("Bearer "):]
    if not key.strip():
        return None  # an empty key never matches, whatever the file says
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def parse(text: str, kind: str) -> dict[str, tuple[str, frozenset[str]]]:
    """``{digest: (client, scopes)}``; scopes may include "model-switch". kind is "herdr" or "hermes";
    raises ValueError naming the line."""
    if kind not in ("herdr", "hermes"):
        raise ValueError("kind must be herdr or hermes")
    keys: dict[str, tuple[str, set[str]]] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if (len(parts) not in (3, 4) or not CLIENT_RE.fullmatch(parts[0]) or not HASH_RE.fullmatch(parts[2])
                or (len(parts) == 4 and parts[3] != MODEL_SWITCH)):
            raise ValueError(f"client key file line {number}: expected '<client> <scope> <64-hex sha256>"
                             f" [{MODEL_SWITCH}]'")
        client, scope, digest = parts[0], parts[1], parts[2].lower()
        if digest == EMPTY_KEY_DIGEST:
            raise ValueError(f"client key file line {number}: that is the hash of an empty key")
        if scope != ALL:
            if kind == "hermes":
                if not PROFILE_RE.fullmatch(scope) or scope == MODEL_SWITCH:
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
        entry = keys.setdefault(digest, (client, set()))[1]
        entry.add(scope)
        if len(parts) == 4:
            entry.add(MODEL_SWITCH)
    return {d: (c, frozenset(s)) for d, (c, s) in keys.items()}


def default_owners(kind: str) -> frozenset[int]:
    """Root for the Herdr gateway (its agents run as the gateway's user, so that user must not own
    the file); root or the gateway's own user for the user-level Hermes gateway."""
    return frozenset({0}) if kind == "herdr" else frozenset({0, os.geteuid()})


class ClientKeys:
    """Thread-safe, hot-reloading view of one client key file."""

    def __init__(self, path: str | os.PathLike, kind: str, gateway_digests: set[str] | None = None,
                 log=None, owners=None, strict_start: bool = True) -> None:
        self.path = Path(path)
        self.kind = kind
        self.owners = frozenset(owners) if owners is not None else default_owners(kind)
        self.gateway_digests = {d.lower() for d in (gateway_digests or set()) if d}
        self.log = log or (lambda msg: sys.stderr.write(f"[client-keys] {msg}\n"))
        self._lock = threading.Lock()
        self._stamp: tuple | None = None
        self._keys: dict[str, tuple[str, frozenset[str]]] = {}
        self._reload(initial=True, strict=strict_start)

    # -- loading

    def _file_stamp(self) -> tuple | None:
        """lstat of the file and its folder, ctime included: any edit, chmod, chown, rename or
        symlink swap changes it, even one that keeps size and mtime."""
        try:
            st = os.lstat(self.path)
            dt = os.stat(self.path.parent)
        except OSError:
            return None
        return (st.st_ino, st.st_dev, st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_mode, st.st_uid,
                dt.st_ino, dt.st_mtime_ns, dt.st_ctime_ns, dt.st_mode, dt.st_uid)

    def _read(self) -> str:
        """The file's text, opened without following symlinks and checked on the open descriptors."""
        if not self.path.is_absolute():
            raise PermissionError("client key file path must be absolute")
        dfd = self._open_folder()
        try:
            dst = os.fstat(dfd)
            if dst.st_uid not in self.owners:
                raise PermissionError("client key folder has the wrong owner")
            if _writable_by_others(dst) or dst.st_mode & stat.S_ISVTX:
                raise PermissionError("client key folder must not be writable by group or others")
            fd = os.open(self.path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                         dir_fd=dfd)
        finally:
            os.close(dfd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise PermissionError("client key file must be a regular file")
            if st.st_uid not in self.owners:
                raise PermissionError("client key file has the wrong owner")
            if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise PermissionError("client key file must not be writable by group or others")
            if st.st_size > MAX_FILE_BYTES:
                raise ValueError("client key file is larger than 1 MiB")
            chunks, total = [], 0
            while total <= MAX_FILE_BYTES:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise ValueError("client key file is larger than 1 MiB")
        finally:
            os.close(fd)
        return b"".join(chunks).decode("utf-8")

    def _open_folder(self) -> int:
        """The key file's folder, reached one component at a time from / without following symlinks.
        Every folder above it must be owned by root or an allowed owner and not group/other-writable
        (a root-owned sticky folder like /tmp is fine: nobody else can replace what is in it)."""
        flags = (O_PATH or os.O_RDONLY) | os.O_DIRECTORY | os.O_CLOEXEC
        fd = os.open("/", flags)
        try:
            for part in self.path.parent.parts[1:]:
                st = os.fstat(fd)
                if st.st_uid not in self.owners | {0}:
                    raise PermissionError("a folder above the client key file has the wrong owner")
                if _writable_by_others(st):
                    raise PermissionError("a folder above the client key file is writable by group or others")
                try:
                    nfd = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
                except OSError as exc:
                    raise PermissionError("a folder above the client key file is missing or a symlink") from exc
                os.close(fd)
                fd = nfd
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _reload(self, initial: bool = False, strict: bool = True) -> None:
        stamp = self._file_stamp()
        if stamp == self._stamp and not initial:
            return
        # Any failure, of any kind, switches client keys off: a revoked key never survives a reload that
        # crashed. The stamp is kept so a broken file is not re-read on every request; any change to it
        # (or its folder) is noticed and loaded again.
        self._stamp = stamp
        try:
            keys = parse(self._read(), self.kind)
            clash = self.gateway_digests.intersection(keys)
            if clash:
                raise ValueError("a client key equals one of the gateway's own keys")
        except Exception as exc:  # noqa: BLE001 - fail closed on anything
            if initial and strict and isinstance(exc, (OSError, ValueError, UnicodeDecodeError)):
                raise
            self._keys = {}
            if initial:
                self.log(f"CLIENT KEYS DISABLED at start ({self.path}): {exc}. OpenBot is unaffected; "
                         "client keys come back as soon as the file is fixed.")
            else:
                self.log(f"client keys disabled until the file is fixed ({self.path}): {exc}")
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
        client, scope, _ = self.herdr_grant(header, all_routes, discovery)
        return client, scope

    def herdr_grant(self, header: str, all_routes, discovery):
        """(client, scope, may_switch_model) or (None, None, False)."""
        found = self.lookup(header)
        if found is None:
            return None, None, False
        client, scopes = found
        switch = MODEL_SWITCH in scopes
        if ALL in scopes:
            return client, all_routes, switch
        routes = frozenset(tuple(s.split("/", 1)) for s in scopes if s not in (ALL, DISCOVERY, MODEL_SWITCH))
        if routes:
            return client, routes, switch
        if DISCOVERY in scopes and discovery is not None:
            return client, discovery, False
        return None, None, False

    def hermes_access(self, header: str, profiles: tuple[str, ...]):
        """(client, the served profiles this key may use), or (None, ())."""
        found = self.lookup(header)
        if found is None:
            return None, ()
        client, scopes = found
        allowed = tuple(p for p in profiles if ALL in scopes or p in scopes)
        return (client, allowed) if allowed else (None, ())


class ClientRequests:
    """Which client started which request, and how many each has in flight.

    A client key sees only the request ids it started itself (OpenBot's ids, and so OpenBot users'
    replies, are never listed or returned to it), and its requests take at most CLIENT_MAX_INFLIGHT
    of the gateway's slots (CLIENTS_MAX_INFLIGHT for every client together). Ownership is kept in
    memory: after a restart a client's old ids read as unknown, which is the safe side."""

    def __init__(self, per_client: int = CLIENT_MAX_INFLIGHT, all_clients: int = CLIENTS_MAX_INFLIGHT,
                 remember: int = 4096) -> None:
        self.per_client = per_client
        self.all_clients = all_clients
        self.remember = remember
        self._lock = threading.Lock()
        # Per client, so one client's requests can never push another client's ids out.
        self._owned: dict[str, collections.OrderedDict[str, None]] = {}
        self._inflight: collections.Counter[str] = collections.Counter()

    def take_slot(self, client: str) -> bool:
        with self._lock:
            if (self._inflight[client] >= self.per_client
                    or sum(self._inflight.values()) >= self.all_clients):
                return False
            self._inflight[client] += 1
            return True

    def release_slot(self, client: str) -> None:
        with self._lock:
            self._inflight[client] -= 1
            if self._inflight[client] <= 0:
                del self._inflight[client]

    def record(self, request_id: str, client: str) -> None:
        """Call only for a request row this client has just created."""
        with self._lock:
            owned = self._owned.setdefault(client, collections.OrderedDict())
            owned[request_id] = None
            owned.move_to_end(request_id)
            while len(owned) > self.remember:
                owned.popitem(last=False)

    def owner(self, request_id: str) -> str | None:
        with self._lock:
            return next((c for c, owned in self._owned.items() if request_id in owned), None)

    def visible(self, request_id: str, client: str | None) -> bool:
        """The gateway's own keys (client None) see every id in their scope; a client its own only."""
        return client is None or self.owner(request_id) == client


def client_thread_id(client: str, thread_id: str) -> str:
    """A client's thread ids live in their own namespace, so one can never name (and resume) an
    OpenBot thread or another client's."""
    return f"{CLIENT_THREAD_PREFIX}{client}/{thread_id}"


def run_seconds() -> int:
    """The client-only run limit: OPENBOT_BRIDGE_CLIENT_RUN_SECONDS, 60..7200, default 1800."""
    raw = os.environ.get(RUN_SECONDS_ENV, "").strip()
    if not raw:
        return RUN_SECONDS_DEFAULT
    if not raw.isdigit() or not 60 <= int(raw) <= RUN_SECONDS_MAX:
        raise ValueError(f"{RUN_SECONDS_ENV} must be between 60 and {RUN_SECONDS_MAX}")
    return int(raw)


def run_seconds_or_default(log=None) -> int:
    """run_seconds(), but a bad setting is logged loudly and the default used: it never stops a
    gateway that serves OpenBot."""
    try:
        return run_seconds()
    except ValueError as exc:
        (log or (lambda msg: sys.stderr.write(f"[client-keys] {msg}\n")))(
            f"BAD {RUN_SECONDS_ENV}: {exc}; using {RUN_SECONDS_DEFAULT} s for client runs")
        return RUN_SECONDS_DEFAULT


def private_group(st: os.stat_result) -> bool:
    """The folder's group is its owner's own private group (same name, primary group, no other members),
    so group-write adds no other writer (the umask 002 convention)."""
    try:
        import grp
        import pwd
        owner, group = pwd.getpwuid(st.st_uid), grp.getgrgid(st.st_gid)
    except (ImportError, KeyError):
        return False
    if st.st_gid == 0:
        return False  # never root's group: gid-0 processes (containers, Group=root units) could write
    same_gid = [g for g in grp.getgrall() if g.gr_gid == st.st_gid]
    if len(same_gid) != 1 or same_gid[0].gr_mem:
        return False  # a duplicate group number (groupadd -o) or listed members: not private
    return (st.st_gid == owner.pw_gid and group.gr_name == owner.pw_name
            and not any(p.pw_gid == st.st_gid and p.pw_uid != st.st_uid for p in pwd.getpwall()))


def _writable_by_others(st: os.stat_result) -> bool:
    """A folder someone besides its owner could change: other-writable, or group-writable by a group
    that isn't the owner's private group. A root-owned sticky folder (/tmp) is not."""
    if st.st_uid == 0 and st.st_mode & stat.S_ISVTX:
        return False
    if st.st_mode & stat.S_IWOTH:
        return True
    return bool(st.st_mode & stat.S_IWGRP) and not private_group(st)


def is_client_thread(thread_id: str) -> bool:
    """A thread id in the client namespace: refused from the gateway's own keys."""
    return thread_id.startswith(CLIENT_THREAD_PREFIX)


def check_path(path: str) -> str:
    if not PATH_RE.fullmatch(path) or "/../" in path + "/" or "/./" in path + "/":
        raise ValueError(f"{ENV_VAR} must be an absolute path of letters, digits and _ . / -")
    return path


def from_env(kind: str, gateway_digests: set[str] | None = None, log=None) -> ClientKeys | None:
    """Call when a gateway starts (not at import: the Hermes gateway imports the Herdr one). A bad or
    missing file at start disables client keys (loudly) instead of stopping the gateway; a bad path
    setting is a configuration error and raises ValueError."""
    path = os.environ.get(ENV_VAR, "").strip()
    if not path:
        return None
    return ClientKeys(check_path(path), kind, gateway_digests, log, strict_start=False)


def digests_of(*, tokens=(), hashes=()) -> set[str]:
    """The gateway's own keys as SHA-256 digests, so a client key can never equal one of them."""
    out = {h.strip().lower() for h in hashes if h and h.strip()}
    out |= {hashlib.sha256(t.encode("utf-8")).hexdigest() for t in tokens if t}
    return out


def route_in_scope(scope, session: str, pane: str) -> bool:
    """Membership for a frozenset scope that may hold (session, "*") for a whole session."""
    return isinstance(scope, frozenset) and ((session, pane) in scope or (session, ALL) in scope)


def issue(argv: list[str], out=None, err=None) -> int:
    """issue <client> <scope> [<scope> ...] [--model-switch]: the key on stderr, the file line(s) alone on
    stdout (safe to pipe into the file)."""
    out = out or sys.stdout
    err = err or sys.stderr
    switch = MODEL_SWITCH in argv or "--model-switch" in argv
    args = [a for a in argv if a not in ("--model-switch", MODEL_SWITCH)]
    if len(args) < 2 or not CLIENT_RE.fullmatch(args[0]):
        err.write("usage: client_keys.py issue <client> <scope> [<scope> ...] [--model-switch]\n")
        return 2
    client, scopes = args[0], args[1:]
    key = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    lines = "".join(f"{client} {scope} {digest}{' ' + MODEL_SWITCH if switch else ''}\n" for scope in scopes)
    kinds = [k for k in ("herdr", "hermes") if _parses(lines, k)]
    if not kinds:
        err.write("error: a scope is not valid for either gateway\n")
        return 2
    err.write(f"key (give it to the app's operator privately; it is not stored anywhere): {key}\n")
    err.write(f"the line(s) below go into the client key file ({' or '.join(kinds)} gateway)\n")
    out.write(lines)
    return 0


def _parses(text: str, kind: str) -> bool:
    try:
        parse(text, kind)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "issue":
        sys.exit(issue(sys.argv[2:]))
    sys.stderr.write("usage: client_keys.py issue <client> <scope> [<scope> ...] [--model-switch]\n")
    sys.exit(2)

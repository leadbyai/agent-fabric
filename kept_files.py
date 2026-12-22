"""Files the companion keeps for a person (OpenBot 1.3.x; openbot-custom docs/BIG_FILES_1_3.md).

OpenBot 1.3.x refuses a zip, audio or video file at any size, and anything over 8 MB. In front of it, the
LeadByAI companion keeps such a file and the person's message carries a link to it:

    [plans.zip (12.0 MB)](/api/lbai/bigfiles/<uuid>/plans.zip)

The agent can't open that link (it is the companion's, behind the person's sign-in). So, before the agent
gets the turn, the gateway asks the companion for each linked file through its file route, with the run
OpenBot signed for this turn and the credential OpenBot presented on this request:

    POST <files route> {"run": <signed run>, "attachmentId": <uuid>}   x-agent-fabric-credential: <credential>

The companion answers the bytes only when the run's own conversation is the file's conversation, so a link
from another chat, pasted or typed, gets a 404 and nothing. The file is then saved in the agent's inbox
like any attachment. At most MAX_FILES files and MAX_TOTAL_BYTES a turn, MAX_FILE_BYTES each.

The file route is `OPENBOT_KEPT_FILES_URL` (`…/api/agent-fabric/files`), or next to the gateway's OpenBot
browser route (`…/api/agent-fabric/browser`) or file-upload route (`…/api/agent-fabric/attachments`).
Off when none is set, and for anything but OpenBot's own runs (a client key never gets one).
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import unquote, urlsplit, urlunsplit

MAX_FILES = 4
MAX_LINKS = 20      # links read from one message; any beyond MAX_FILES (or the turn's room) get a note
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
TIMEOUT_SECONDS = 60
USER_AGENT = "agent-fabric-kept-files/1.0"
LINK = re.compile(
    r"/api/lbai/bigfiles/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([^\s)\"'<>\]]{1,4096})")
TYPE = re.compile(r"[a-z0-9.+-]{1,60}/[a-z0-9.+-]{1,80}\Z")
SAVED_NAME_MAX = 96   # bridge.safe_filename keeps at most 96 characters of a saved file's name
UNSAFE = re.compile(r"[^\w. -]+")   # letters and digits of any script, "_", ".", " ", "-"; nothing else


def safe_name(name: str) -> str:
    """A file name fit for the prompt: the last path part, no line breaks or other control or markup characters."""
    name = os.path.basename(name.replace("\\", "/"))
    name = UNSAFE.sub("_", name).strip(" .")
    if len(name) > SAVED_NAME_MAX:
        # Keep the last extension (up to 12 characters), as the companion's cleanName does. 96, not more: the
        # gateway saves the file under bridge.safe_filename, which cuts at 96 and would drop the extension again.
        dot = name.rfind(".")
        ext = name[dot:] if 0 < dot and len(name) - dot <= 12 else ""
        name = name[:SAVED_NAME_MAX - len(ext)].rstrip(" .") + ext
    return name or "file"


def links(text: str) -> list[tuple[str, str]]:
    """The kept-file links in the person's text: (id, file name), each id once, at most MAX_LINKS."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for match in LINK.finditer(text or ""):
        file_id = match.group(1)
        if file_id in seen:
            continue
        seen.add(file_id)
        try:
            name = unquote(match.group(2), errors="strict")
        except UnicodeDecodeError:
            name = "file"
        out.append((file_id, safe_name(name)))
        if len(out) >= MAX_LINKS:
            break
    return out


def _route_ok(value: str) -> bool:
    parts = urlsplit(value)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        return False
    if not parts.path.endswith("/api/agent-fabric/files"):
        return False
    if parts.scheme == "https":
        return True
    try:
        address = ipaddress.ip_address(parts.hostname)
    except ValueError:
        # A name inside the deployment's own network (the companion's service name) over plain http.
        return parts.scheme == "http" and "." not in parts.hostname
    return parts.scheme == "http" and (address.is_loopback or address.is_private
                                       or address in ipaddress.ip_network("100.64.0.0/10"))


def files_route(*siblings: str | None) -> str | None:
    """OPENBOT_KEPT_FILES_URL, else the file route next to a known sibling route (browser or attachments)."""
    explicit = os.environ.get("OPENBOT_KEPT_FILES_URL", "").strip()
    if explicit:
        return explicit if _route_ok(explicit) else None
    for sibling in siblings:
        if not sibling:
            continue
        parts = urlsplit(sibling)
        for tail in ("/browser", "/attachments"):
            if parts.path.endswith(tail):
                candidate = urlunsplit(parts._replace(path=parts.path[: -len(tail)] + "/files", query="", fragment=""))
                if _route_ok(candidate):
                    return candidate
    return None


def _assertion(forwarded_props: object) -> str | None:
    value = forwarded_props.get("openbotRun") if isinstance(forwarded_props, dict) else None
    return value if isinstance(value, str) and 1 <= len(value) <= 4096 else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is refused, never followed: the credential must not go to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


def no_redirect_open(request, timeout=None):
    return _OPENER.open(request, timeout=timeout)


def fetch(url: str, credential: str, assertion: str, file_id: str,
          opener: Callable = no_redirect_open) -> tuple[str, bytes]:
    """One kept file's (content type, bytes); ValueError with a short reason when it can't be had."""
    request = urllib.request.Request(
        url, method="POST", data=json.dumps({"run": assertion, "attachmentId": file_id}).encode("ascii"),
        headers={"content-type": "application/json", "x-agent-fabric-credential": credential,
                 "user-agent": USER_AGENT})
    try:
        with opener(request, timeout=TIMEOUT_SECONDS) as response:
            length = response.headers.get("content-length")
            if length is not None and length.isdigit() and int(length) > MAX_FILE_BYTES:
                raise ValueError("over 25 MB")
            data = response.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise ValueError("over 25 MB")
            mime = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            return (mime if TYPE.match(mime) else "application/octet-stream"), data
    except urllib.error.HTTPError as error:
        if 300 <= error.code < 400:
            raise ValueError("the file store redirected; refused") from None
        raise ValueError("not in this conversation" if error.code == 404 else f"refused ({error.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ValueError("could not reach the file store") from error


def fetch_linked(text: str, forwarded_props: object, credential: str | None, route: str | None, *,
                 room: int = MAX_FILES, used: int = 0, log: Callable[..., None] = lambda *a: None,
                 opener: Callable = no_redirect_open) -> tuple[list[tuple[str, str, bytes]], list[str]]:
    """The linked kept files as attachments (name, type, bytes), and a note for each that couldn't be had.

    `used` is the bytes the person attached already: the turn's files stay within MAX_TOTAL_BYTES together.
    Nothing happens without a route, a signed run and a credential, or when the text links no kept file."""
    found = links(text)
    assertion = _assertion(forwarded_props)
    if not found or route is None or assertion is None or not credential or len(credential) > 4096:
        return [], []
    files: list[tuple[str, str, bytes]] = []
    notes: list[str] = []
    total = max(0, used)
    take = max(0, min(room, MAX_FILES))
    for _, name in found[take:]:
        notes.append(f"{name}: not opened, one message brings at most {MAX_FILES} files")
    for file_id, name in found[:take]:
        try:
            mime, data = fetch(route, credential, assertion, file_id, opener=opener)
            if total + len(data) > MAX_TOTAL_BYTES:
                raise ValueError("the turn's files would pass 32 MB")
        except ValueError as error:
            notes.append(f"{name}: {error}")
            log("Kept file not fetched: reason=%s", str(error)[:60])
            continue
        total += len(data)
        files.append((name, mime, data))
        log("Kept file fetched: bytes=%d type=%s", len(data), mime)
    return files, notes


def note_text(notes: list[str]) -> str:
    """A line for the prompt naming linked files the agent didn't get, and why."""
    return ("\n\n(Linked files not available to you: " + "; ".join(notes) + ".)") if notes else ""

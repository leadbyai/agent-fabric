#!/usr/bin/env python3
"""Post into an OpenBot group conversation this agent belongs to (docs/group-posts.md).

    python3 openbot_post_cli.py --chat <conversation id> --tag <Bot id> [--tag <Bot id> ...]
                                [--file <path>] [--request-id <id>] < message.txt

The message is read from standard input. At least one --tag is needed (at most three): OpenBot runs the
Bots a group message names, and an untagged one would run them all. The OpenBot companion checks the
agent's grant for that chat and the Bots it may tag, and refuses anything else.

Settings (environment):
    OPENBOT_POST_URL       the companion's post address, e.g. https://<openbot host>/api/agent-fabric/posts
    OPENBOT_POST_KEY_FILE  this agent's post key, a file only this agent's user can read (0600 or 0400)

The message and the file are never printed or logged by this command. Errors are short codes.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request

MAX_TEXT_CHARS = 8000
MAX_FILE_BYTES = 8 * 1024 * 1024
FILE_TYPES = {".md": "text/markdown", ".markdown": "text/markdown", ".txt": "text/plain", ".csv": "text/csv", ".pdf": "application/pdf"}
ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,100}$")
FILE_NAME = re.compile(r"[^A-Za-z0-9 ._-]")

# What the companion's refusal codes mean, in words an agent can act on.
REASONS = {
    "unknown_key": "this agent has no post key the companion knows",
    "disabled": "group posts are switched off right now",
    "no_grant": "this agent may not post in that chat",
    "tag_not_granted": "this agent may not tag one of those Bots in that chat",
    "no_tags": "name at least one Bot with --tag",
    "too_many_tags": "at most three Bots per post",
    "untagged_mention": "the message names a Bot (@Name) that is not one of the tags",
    "not_internal": "that chat has someone outside the organisation; posts go only to internal chats",
    "agent_not_member": "this agent's Bot is not in that chat",
    "desk_not_member": "the posting service member is not in that chat",
    "tag_not_member": "one of the tagged Bots is not in that chat",
    "rate_limited": "the hourly post limit is reached; try later",
    "chain_cap": "too many agent posts in a row in that chat; a person needs to write first",
    "text_too_long": f"the message is over {MAX_TEXT_CHARS} characters",
    "file_type": "only Markdown, text, CSV or PDF files",
    "file_too_large": "the file is over 8 MB",
}


class Refused(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib would resend the request, with the key, wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Refused("redirect")


_OPENER = urllib.request.build_opener(_NoRedirect)
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def check_url(url: str) -> None:
    """https anywhere; plain http only to this computer. No user info in the address."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        parts.port  # raises on a bad port
    except ValueError:
        raise Refused("bad_post_url") from None
    if not host or parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise Refused("bad_post_url")
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and host in LOOPBACK:
        return
    raise Refused("post_url_must_be_https")


def read_key(path: str) -> str:
    """The post key, from a regular file owned by this user that no one else can read or write."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise Refused("no_key_file") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Refused("key_file_permissions")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            key = handle.read(4096).strip()
    finally:
        if fd >= 0:
            os.close(fd)
    if not key or any(c.isspace() for c in key):
        raise Refused("bad_key_file")
    return key


def build_body(chat: str, tags: list[str], text: str, request_id: str, file_path: str | None) -> dict:
    if not ID.match(chat):
        raise Refused("bad_chat_id")
    tags = list(dict.fromkeys(tags))
    if not tags:
        raise Refused("no_tags")
    if len(tags) > 3:
        raise Refused("too_many_tags")
    if not all(ID.match(t) for t in tags):
        raise Refused("bad_tags")
    if not text.strip():
        raise Refused("empty_text")
    if len(text) > MAX_TEXT_CHARS:
        raise Refused("text_too_long")
    if not REQUEST_ID.match(request_id):
        raise Refused("bad_request_id")
    body: dict = {"chatId": chat, "tags": tags, "text": text, "requestId": request_id}
    if file_path:
        kind = FILE_TYPES.get(os.path.splitext(file_path)[1].lower())
        if not kind:
            raise Refused("file_type")
        try:
            with open(file_path, "rb") as handle:
                data = handle.read(MAX_FILE_BYTES + 1)
        except OSError:
            raise Refused("file_unreadable") from None
        if len(data) > MAX_FILE_BYTES:
            raise Refused("file_too_large")
        if not data:
            raise Refused("file_empty")
        name = FILE_NAME.sub("_", os.path.basename(file_path))[:120] or "file"
        body["file"] = {"name": name, "mimeType": kind, "base64": base64.b64encode(data).decode("ascii")}
    return body


def send(url: str, key: str, body: dict, timeout: float = 60) -> dict:
    check_url(url)
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST", headers={
        "content-type": "application/json", "authorization": f"Bearer {key}", "content-length": str(len(data))})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read(65536) or b"{}")
    except urllib.error.HTTPError as error:
        if 300 <= error.code < 400:
            error.close()
            raise Refused("redirect") from None
        try:
            code = json.loads(error.read(65536) or b"{}").get("error")
        except (ValueError, AttributeError, OSError):
            code = None
        finally:
            error.close()
        raise Refused(code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,60}", code) else f"http_{error.code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise Refused("companion_unreachable") from None


def main(argv: list[str], stdin=sys.stdin, out=sys.stdout, err=sys.stderr, environ=os.environ) -> int:
    parser = argparse.ArgumentParser(prog="openbot_post_cli.py", description="Post into an OpenBot group conversation.")
    parser.add_argument("--chat", required=True)
    parser.add_argument("--tag", action="append", default=[])
    parser.add_argument("--file")
    parser.add_argument("--request-id", default=None, help="the same id sent again is the same post (default: new each time)")
    args = parser.parse_args(argv)
    try:
        url = environ.get("OPENBOT_POST_URL", "")
        key_file = environ.get("OPENBOT_POST_KEY_FILE", "")
        if not url or not key_file:
            raise Refused("not_configured")
        text = stdin.read(MAX_TEXT_CHARS * 4 + 1)
        body = build_body(args.chat, args.tag, text, args.request_id or secrets.token_hex(16), args.file)
        result = send(url, read_key(key_file), body)
    except Refused as refused:
        code = str(refused)
        print(f"Not posted: {code}" + (f" ({REASONS[code]})" if code in REASONS else ""), file=err)
        return 1
    if result.get("ok") is not True:
        print("Not posted: unexpected_answer", file=err)
        return 1
    note = " (already posted earlier with this request id)" if result.get("repeat") else ""
    print(f"Posted to the group as message {result.get('messageId')}{note}.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

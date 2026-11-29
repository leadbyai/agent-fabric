"""Slash commands for an agent in a Herdr pane: which ones it offers, and running one as a real command.

A person's message reaches an agent wrapped in the gateway's request prompt (request tag, reply markers,
file hints), so a leading "/" never starts the agent's input and the agent reads "/compact" as words. A
command is different: it is typed into the pane exactly as "/name args", with no wrapper, and its result
is read back afterwards. This module decides what may be typed, and reads what came back.

The list an agent offers is its own:
- Claude Code: a reviewed subset of its built-in commands, plus the custom commands and skills it would
  load itself (the project's `.claude/commands` and `.claude/skills`, and the same folders in the
  process's own config directory), each with the description from its front matter.
- Hermes: a reviewed subset of its TUI commands, plus the profile's skills (each skill is `/<name>`).

Never offered and never typed, whatever a caller sends: anything that ends or replaces the agent's
session (/clear, /new, /resume, /exit …), anything that opens an interactive screen a remote turn cannot
answer (/config, /permissions, /model …), sign-in, install and update commands, and every name that is
not in the agent's own list. Commands that rewrite the agent's context (Claude /compact, Hermes
/compress) are marked owner_only; the caller must state that the person is the Bot's owner.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,63}")
MAX_ARGS = 500
MAX_LISTED = 200
MAX_DESCRIPTION = 160
MAX_FRONT_MATTER = 8 * 1024

# Claude Code built-ins that print a result or run as an ordinary prompt turn, and nothing else.
CLAUDE_BUILTINS: dict[str, tuple[str, bool]] = {
    "compact": ("Summarise the conversation so far to free up the agent's context", True),
    "context": ("Show how much of the agent's context is in use", False),
    "cost": ("Show the cost and length of the agent's current session", False),
    "review": ("Review a pull request", False),
    "security-review": ("Review the pending changes for security issues", False),
    "pr-comments": ("Read the comments on a pull request", False),
}
# Hermes TUI commands that print a result or run one ordinary turn.
HERMES_BUILTINS: dict[str, tuple[str, bool]] = {
    "status": ("Show session, model, token and context info", False),
    "context": ("Show the context window in use", False),
    "usage": ("Show token usage and rate limits", False),
    "compress": ("Compress the conversation context", True),
    "review": ("Have an independent subagent review the work just discussed", False),
    "plan": ("Write an implementation plan without doing anything", False),
    "btw": ("Ask a side question without interrupting the current work", False),
    "diff": ("Show the git changes in the working directory", False),
    "version": ("Show the Hermes version", False),
    "profile": ("Show the active profile", False),
}
# Refused even if a skill or custom command of that name exists: they end, replace or reconfigure the
# agent's session, open an interactive screen, sign in or out, or install software.
BLOCKED = frozenset({
    "clear", "reset", "new", "resume", "rewind", "exit", "quit", "logout", "login", "config", "settings",
    "permissions", "hooks", "mcp", "agents", "model", "terminal-setup", "vim", "install-github-app",
    "install-slack-app", "upgrade", "update", "doctor", "init", "memory", "output-style", "statusline",
    "ide", "add-dir", "privacy-settings", "export", "import", "restart", "undo", "rollback", "snapshot",
    "provider", "personality", "cron", "yolo", "approvals", "approve", "deny", "pause", "stop", "discard",
    "handoff", "branch", "worktree", "sessions", "history", "prompt", "paste", "copy", "image", "debug",
    "browser", "reload", "reload-mcp", "reload-skills", "plugins", "skills", "tools", "toolsets",
    "subscription", "topup", "sethome", "platform", "platforms", "loop", "heartbeat", "goal", "subgoal",
    "queue", "steer", "bg", "kanban", "curator", "learn", "hatch", "pet", "voice", "wake", "palette",
    "commands", "help", "fast", "reasoning", "verbose", "focus", "footer", "skin", "indicator", "busy",
    "autoprune", "statusbar", "battery", "timestamps", "codex-runtime", "redraw", "title", "save",
    "retry", "start", "topic", "journey", "moa", "refine", "egress", "whoami", "insights", "blueprint",
    "suggestions", "bundles", "agents",
})


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    source: str          # "builtin", "command" (custom command) or "skill"
    owner_only: bool = False

    def public(self) -> dict:
        return {"name": self.name, "description": self.description, "source": self.source,
                "ownerOnly": self.owner_only}


class Refused(Exception):
    """The command may not be typed into this agent. The message is one sentence for the person."""


def _front_matter(path: Path) -> dict[str, str]:
    """`name` and `description` from a Markdown file's front matter (a small, flat YAML subset)."""
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        with path.open("rb") as handle:
            head = handle.read(MAX_FRONT_MATTER).decode("utf-8", "replace")
    except OSError:
        return {}
    if not head.startswith("---"):
        first = next((line.strip("# ").strip() for line in head.splitlines() if line.strip()), "")
        return {"description": first}
    end = head.find("\n---", 3)
    block = head[3:end if end != -1 else len(head)]
    found: dict[str, str] = {}
    for line in block.splitlines():
        match = re.match(r"^(name|description):\s*(.*)$", line)
        if match:
            found[match.group(1)] = match.group(2).strip().strip("'\"")
    return found


def _clip(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= MAX_DESCRIPTION else text[:MAX_DESCRIPTION - 1].rstrip() + "…"


def _custom_commands(folder: Path) -> list[Command]:
    """Claude Code custom commands: `<folder>/**/*.md`, a subfolder becoming `sub:name`."""
    found = []
    if not folder.is_dir() or folder.is_symlink():
        return found
    for path in sorted(folder.rglob("*.md"))[:MAX_LISTED]:
        relative = path.relative_to(folder).with_suffix("")
        name = ":".join(relative.parts).lower()
        if NAME.fullmatch(name):
            meta = _front_matter(path)
            found.append(Command(name, _clip(meta.get("description") or "Custom command"), "command"))
    return found


def _skills(folder: Path) -> list[Command]:
    """Skills: `<folder>/<skill>/SKILL.md`, named by its front matter (or its folder)."""
    found = []
    if not folder.is_dir() or folder.is_symlink():
        return found
    for path in sorted(folder.glob("*/SKILL.md"))[:MAX_LISTED]:
        meta = _front_matter(path)
        name = (meta.get("name") or path.parent.name).strip().lower()
        if NAME.fullmatch(name):
            found.append(Command(name, _clip(meta.get("description") or "Skill"), "skill"))
    return found


def _merge(*groups: list[Command]) -> list[Command]:
    """First definition of a name wins; blocked names never appear."""
    seen: dict[str, Command] = {}
    for group in groups:
        for command in group:
            if command.name not in BLOCKED and command.name not in seen:
                seen[command.name] = command
    return sorted(seen.values(), key=lambda c: (c.source != "builtin", c.name))[:MAX_LISTED]


def claude_catalogue(cwd: str | None, config_dir: str | None) -> list[Command]:
    builtins = [Command(name, text, "builtin", owner) for name, (text, owner) in CLAUDE_BUILTINS.items()]
    groups = [builtins]
    for base in (Path(cwd) / ".claude" if cwd else None, Path(config_dir) if config_dir else None):
        if base is not None:
            groups += [_custom_commands(base / "commands"), _skills(base / "skills")]
    return _merge(*groups)


def hermes_catalogue(profile_home: str | None) -> list[Command]:
    builtins = [Command(name, text, "builtin", owner) for name, (text, owner) in HERMES_BUILTINS.items()]
    groups = [builtins]
    if profile_home:
        groups.append(_skills(Path(profile_home) / "skills"))
    return _merge(*groups)


def parse(text: object) -> tuple[str, str]:
    """`/name args` as (name, args), or Refused. One line only: a command never carries a second prompt."""
    if not isinstance(text, str):
        raise Refused("That isn't a command.")
    text = text.strip()
    match = re.fullmatch(r"/([^\s/]+)(?:[ \t]+(.*))?", text, flags=re.DOTALL)
    if not match:
        raise Refused("A command starts with / and its name.")
    name, args = match.group(1).lower(), (match.group(2) or "").strip()
    if not NAME.fullmatch(name):
        raise Refused(f"/{name[:40]} isn't a command name.")
    if "\n" in args or "\r" in args or len(args) > MAX_ARGS:
        raise Refused("A command takes one line of at most 500 characters.")
    if any(ord(ch) < 32 and ch != "\t" for ch in args):
        raise Refused("A command can't contain control characters.")
    return name, args


def check(text: object, catalogue: list[Command], *, owner: bool) -> str:
    """The exact line to type for this command, or Refused with the reason."""
    name, args = parse(text)
    if name in BLOCKED:
        raise Refused(f"/{name} isn't available from OpenBot: it would change or end the agent's session, "
                      "or needs its own screen.")
    command = next((c for c in catalogue if c.name == name), None)
    if command is None:
        raise Refused(f"This agent has no /{name} command.")
    if command.owner_only and not owner:
        raise Refused(f"Only this Bot's owner can run /{name}.")
    return f"/{name}" + (f" {args}" if args else "")


# --------------------------------------------------------------------------------- the reply, Claude Code

def transcript_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


STDOUT = re.compile(r"<local-command-stdout>(.*?)</local-command-stdout>", re.DOTALL)
STDERR = re.compile(r"<local-command-stderr>(.*?)</local-command-stderr>", re.DOTALL)
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def claude_command_reply(path: Path, offset: int, name: str) -> tuple[bool, str | None]:
    """(found, reply) for the command `name` typed after byte `offset` of the pane's transcript.

    found is False while the command's own entry has not been written yet. The reply is the command's
    printed output (a local command) or the final text of the turn it started (a prompt command or a
    skill), once that turn has ended; None while it is still running."""
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(16 * 1024 * 1024)
    except OSError:
        return False, None
    entries = []
    for line in data.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain"):
            entries.append(entry)
    tag = f"<command-name>/{name}</command-name>"
    start = next((i for i, e in enumerate(entries)
                  if e.get("type") == "user" and tag in _text((e.get("message") or {}).get("content"))), None)
    if start is None:
        return False, None
    texts: list[str] = []
    for entry in entries[start + 1:]:
        if entry.get("type") == "system" and entry.get("subtype") == "turn_duration":
            break
        if entry.get("type") == "user":
            said = _text((entry.get("message") or {}).get("content"))
            out = STDOUT.search(said) or STDERR.search(said)
            if out:
                return True, ANSI.sub("", out.group(1)).strip() or f"/{name} done."
            if not entry.get("isMeta") and "tool_result" not in json.dumps((entry.get("message") or {}).get("content"))[:200]:
                break  # the next person's prompt: the command's turn has ended
        if entry.get("type") == "assistant":
            said = _text((entry.get("message") or {}).get("content")).strip()
            if said:
                texts.append(said)
    else:
        return True, None  # still running (no turn end yet)
    return True, (texts[-1] if texts else f"/{name} done.")


def config_dir_of(environ: dict[str, str]) -> str | None:
    config = environ.get("CLAUDE_CONFIG_DIR") or (environ["HOME"] + "/.claude" if environ.get("HOME") else "")
    return config if config and os.path.isabs(config) else None


# ---------------------------------------------------------------------------- the reply, from the screen

BOX = re.compile(r"[│┃╭╮╰╯─━┌┐└┘├┤┬┴┼║═]")


def screen_reply(before: str, after: str, line: str) -> str:
    """What a command printed, from the pane's visible screen: the lines after the command's own echo,
    without the TUI's frame and input box. Empty when nothing new can be told apart."""
    lines = [ANSI.sub("", l) for l in after.splitlines()]
    start = max((i for i, l in enumerate(lines) if line in l), default=-1)
    if start < 0:
        old = set(before.splitlines())
        fresh = [l for l in lines if l not in old]
    else:
        fresh = lines[start + 1:]
    kept = []
    for l in fresh:
        if re.match(r"^\s*[╰└]", l) or "❯" in l or "esc to interrupt" in l or re.match(r"^\s*─\s*(ready|working)\b", l):
            break  # the frame's bottom edge, the input box or the status line: what the command printed ended
        kept.append(BOX.sub("", l).rstrip())
    while kept and not kept[-1].strip():
        kept.pop()
    while kept and not kept[0].strip():
        kept.pop(0)
    return "\n".join(kept[-60:]).strip()

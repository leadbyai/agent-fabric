#!/usr/bin/env python3
"""The one way our patch tools change installed files: known in, known out, whole or not at all, and back again (README.md).

A patch tool brings its edits and calls main() here. By itself this file serves the installers:

  safe_patch.py where   <dir>                     which line this is, after which step, and which steps are still to come
  safe_patch.py keep    <dir> <label> <file>...   a real copy of each beside it, and a list of them: before-<label>.json
  safe_patch.py restore <dir> <label>             all of them as they were then. One that wasn't there then is moved aside

Exit 0: done, or nothing to do. Exit 1: refused or failed, and every file is as it was. Exit 2: wrong options, nothing done.
Exit 3: a change failed AND couldn't be taken back; it says which files, and where their copies are. Restarts nothing.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import sys
import tempfile
from pathlib import Path

# The installers' fixed order. Each tool finds what the one before it left, so each has to come at its place.
STEPS = ("installed", "strip", "send-file", "kept-files", "browser-first", "files-without-words", "hermes-record")

_FILES_7, _FILES_53 = ("c7439ebce0dcd3632bb7839cadaa729536d3b3f170b95bc1df532d837208c80d",      # agent_files.py of hermes.7,
                       "7bae59ccf8cda103858cf5ecca37583855997f6c86a163730e7bcf8fdef5d6ed")      # and with the pictures of #53
_MODULE = {"browser-first": "1f597efb4e4ab12f44ce2a5ba42b7144c16f0043ea7b9d2ddd565ae21eb5a5f5"}
_CLI = "f095971783a6f8810a1091c93d8dd5a92177a0bec4a737e67d8b4732410eddf5"


def _hermes(bridge, hermes, installed_files=(_FILES_7, _FILES_53)):
    """The files of a Hermes adapter, in the order they are put in place: what is imported comes before what imports it."""
    return {"kept_files.py": {"kept-files": "3e7bdc819385f9b029eacf9359e86a6ec00a7e76014abe4e78534975c5978dae"},
            "herdr_browser.py": _MODULE, "openbot_browser_cli.py": {"browser-first": _CLI},
            "agent_files.py": {"installed": installed_files, "send-file": "f4b7b27f676a83f96f77474041e1cfe1463ad594f1336c906ac6a8d3e308b557",
                               "kept-files": "0bd7a54e8f4661e0d3c7b05b81652d04495902efe9d82e6481b76145a38dcc5e"},
            "bridge.py": dict(zip(("installed", "strip", "send-file"), bridge)),
            "hermes_bridge.py": dict(zip(("installed", "send-file", "kept-files", "browser-first"), hermes))}


# transcript_reply.py on the Herdr gateways. No step changes it; the code of the last two steps uses its functions.
_REPLY_1 = {"installed": "7f53fcdcde9be851f8b0e4f21f7118a7212d343c015d335c38fd62abc559c0bc"}
_REPLY_2 = {"installed": "9f7ea290346a95097a47103a639535ba1f52ebd91211dc2063ef9c3e257bc9dd"}
_READER = {"hermes-record": "cad039547d2397faba8d7288688a688d326d391a6f05e3f94a8bb177df5a3a98"}


def _herdr(before, after, words, record, reply):
    return {"hermes_bridge.py": {},                                 # never there: that would be an adapter
            "openbot_browser_cli.py": {"installed": _CLI}, "transcript_reply.py": reply, "hermes_record.py": _READER,
            "herdr_browser.py": {"installed": "495258749d16f5a67d1c9aabaa885705adf9dadf5ad660b7d3b2d15679939ecb", **_MODULE},
            "bridge.py": {"installed": before, "browser-first": after, "files-without-words": words, "hermes-record": record}}


def _whole(before, words, record, reply):
    """A Herdr gateway that its installer replaces whole, as it is before that update or after it. Then only the last two steps."""
    return {"transcript_reply.py": reply, "hermes_record.py": _READER,
            "bridge.py": {"installed": before, "files-without-words": words, "hermes-record": record}}


_IN_PLACE = ("not a commit: the hermes.7 snapshot {} patched in place with the 25 MiB limits and the first-turn strip; "
             "recorded in ops/send-file-narrow/README.md")
_BRIDGE_5798 = ("ee9bd2328047cf94b5a142b71694b264f8051fd69236d0396398728bef9bd5d0", "6370602968f0efa47ed4d196c9e43870626d25b4ce293faf9598df02a7e43b7b",
                "2079483f353abfa5e6a0ccda6b58c8f06909b4096dd858f661d3dc716d4fbd5e")
# Every file these tools touch or count on, as it stands after each step: {file: {step: SHA-256}}. A step that isn't named
# leaves the file as the step before did; no step so far: the file isn't there. `source`: where the installed form comes from.
LINES = [
    {"line": "Hermes adapter, 579840c line", "source": _IN_PLACE.format("1158a0b"),
     "files": _hermes(_BRIDGE_5798, ("1d8706c1efde32f98bf49952bbd5d9a1f290d57cae6f8e8738ff30e5c52e8d11", "4dd212adb1278ef98745cee4f19ee76b391ac2968385cbaaa49510460fccb7b7",
                                     "fa9bf4bca131da5f16053a0fb1b369b5447be0c6108297876e61e06c5562b539", "c0953b969fd92a6ac483e29ce02ce8c264c8cf0c1905a0543f03f4357fe54e7d"))},
    {"line": "Hermes adapter, 579840c line, own picture path", "source": _IN_PLACE.format("1158a0b") + " (the host-specific variant)",
     "files": _hermes(_BRIDGE_5798, ("916026d6e4b12653705c7b826398dcb18f1f22ed3c45cf16d734452ae77ce3e8", "81089e242d12312439495404a9852c81bc632c76eebf95a1be6564d2262341f1",
                                     "e0a062a7fe2dde3ee0568f959bcae5aafa8c94a505b01ad333b7024524b57403", "ca3fc6b310a3090fd54279a2341ed58084efce07d851ead72a4ada9d7308bdb9"), (_FILES_53,))},
    {"line": "Hermes adapter, 7b8deb6 line", "source": _IN_PLACE.format("cbfbd11"),
     "files": _hermes(("e7b6241a47713e46773574fa1305e54ed59afa0d3b9850cf371e2a20dc29627a", "0024297f5c86bb75c50678d97edba5c7f6e8c08a0d24e148b615a41064b24454",
                       "dc6d7cc893908739c8a64361e6659955b52f6d0c891cd58d0550990198f68ba0"),
                      ("6585dec7c3f68c209bc090496d6137275e0fa1eae0dc48747bdaaccfb060db9c", "9e2441ce33b7ef6599ba199cda659ad096de590afd88ed95a362e5d6fa4e5c13",
                       "cbeec3a09fab97084cfb0aeeb84fecff4787cfdc1bba30fe1df637d87bf68969", "430f571d069a5d40faba6b916cdc83a35b7ec5ae492a28e4cbe715760ab55678"))},
    {"line": "Herdr gateway, 4d13534", "source": "commit 4d13534",
     "files": _herdr("9b340e160d9a08e388bac6302819258e6292d9b2802d015e95824528790e9ff2", "ef752d020a1dd5d117fedaca1404125226e0aa1e4e928e739ea4f44f7be37dd4",
                     "557fc67a0db8d7ba48a67bad4f056c955fd21377f3186604296399e84378150e", "9ead03bac41d677c47f1e1edfd924dfb4a5ca92b25bd7367ced71b429999e653", _REPLY_1)},
    {"line": "Herdr gateway, 20a4409", "source": "commit 20a4409",
     "files": _herdr("7bde442c85b1e1891c247d806fde45a3858f87327f89a387c071340c20e811f5", "b1a9d345a05f84225ead2ef3d0289e5742afdeb563c6503bec79fa346e89f3a4",
                     "7e8ea7c72f79a4fa943b501175bed10c7b944863be9c0502f9ac429424ea754f", "0a25fa66b15088b442d7b02415af44f30725cff0effb8944f3e482e804fad108", _REPLY_2)},
    {"line": "Herdr gateway, c6bbd1d before its update", "source": "commit 6789926",
     "files": _whole("ccfd41ee2127be7ca3938114a619966ae44e0a44d7169057da9c10cb2869edc8", "bc12a9b48c6b6d83445f388b8ff998a5e2d3576cdb4b40da4bbf485c91239775",
                     "5e26d359f67e275cc54782b7f09db83970df78f5eda8e2aeb4592dc1f83c52cd", _REPLY_1)},
    {"line": "Herdr gateway, c6bbd1d with #144 and #145", "source": "commit 9ccf544",
     "files": _whole("515a2259e6701c04afdb75d413c077e689a94a78d6317f8e2cad5fbf212e5168", "5745149dc3ede57c8d35982a6ee839f2d63d668be5fbae7fc720ae887aece28b",
                     "790e7659900ee5f8353b8da81df54df47f9afd5ab9500a8a4f5fb8a38fc565a4", _REPLY_1)},
    {"line": "Herdr gateway, 0bc49eaa before its update", "source": "commit 28ee96e",
     "files": _whole("33ac12193d1264a17dc3b4ce99a17ba36d55093d8c17213e4a437507eb7ed5ee", "f75b7d47ea199242498c54b6448481cadcee312267b268a4f3809438ce71aaf2",
                     "c5649daff3fba6422f3931db520fc30405ae3a37c81d96fbf0c0ebc19299e6ad", _REPLY_2)},
    {"line": "Herdr gateway, 0bc49eaa with #142 and #146", "source": "commit 02bd7f2",
     "files": _whole("1be80f9163d5fcb49bc4cb59337bc44c80468f190cd861be72de5adfd3b18cdc", "97d19871e9bbb34e5d5b125241b6e9457b0d7e1ff469f0bce1168a24f1010388",
                     "b3dbea955ec85d5e3d2af400e5b06b30d90d3dd51f547af30f9a9c8e2f6b64f9", _REPLY_2)},
    {"line": "Herdr gateway, f54c942 before its update", "source": "commit e432c46",
     "files": _whole("4a9cef3544789c3f4b9667f737701f7e15d7af5f405c30db1c5a4e26c037e7f2", "239b4061ec09e15563d3211bdac40dc209e646003856017d37d445bc8699c905",
                     "bc0c7f5ebe2b6bf97c18d5e5eeafbc517423f72134626fd194a274e86ac859b0", _REPLY_1)},
    {"line": "Herdr gateway, f54c942 with #141 and #147", "source": "commit 33b4fb7",
     "files": _whole("32acb57e4d08596c6149f8038796957ed0baa3f532b689b589796e10a2801823", "37988ebd2536c8b078cb5814a5c3eca18206ca887eacb307ab1b0d89a029dea4",
                     "d746aadb4c2faa1334d8108406366ab8b69ff7b1fcfd32fa465a26550b5c1528", _REPLY_1)},
]
RECORD = "patch-record.jsonl"                                       # one line per changed file, beside the files
RUNS = {"openbot_browser_cli.py"}                                   # added files that are programs
LABEL = "[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}"
STOPS = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}


class Refused(Exception):
    pass


class NotWhole(Exception):
    pass


def sha(data: bytes | None) -> str | None:
    """None for a file that isn't there. (One cut to nothing is there, and has a hash.)"""
    return None if data is None else hashlib.sha256(data).hexdigest()


def short(h: str | None, else_: str) -> str:
    return else_ if h is None else h[:12]


# --- the table ----------------------------------------------------------------------------------------------------------

def at(line: dict, step: int, name: str) -> tuple[str, ...]:
    """The hashes a file may have after this step; () when it isn't there."""
    for s in reversed(STEPS[:step + 1]):
        if s in line["files"][name]:
            h = line["files"][name][s]
            return (h,) if isinstance(h, str) else h
    return ()


def stands(line: dict, step: int, now: dict, names=None) -> bool:
    return all(now[n] in at(line, step, n) if at(line, step, n) else now[n] is None for n in names or line["files"])


def steps_of(line: dict) -> list[int]:
    """0 and the steps that change this line."""
    return [i for i, s in enumerate(STEPS) if any(s in f for f in line["files"].values())]


# --- files --------------------------------------------------------------------------------------------------------------

def read(folder: Path, name: str) -> bytes | None:
    path = folder / name
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not path.is_file():
        raise Refused(f"{name} is a link or not a file")
    return path.read_bytes()


def whole(folder: Path, name: str, data: bytes, like: os.stat_result, mode: int | None = None) -> Path:
    """A new file beside the others with exactly this content: on the disk, and read back."""
    fd, path = tempfile.mkstemp(prefix=f".{name}.", suffix=".new", dir=folder)
    path = Path(path)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if (os.fstat(fd).st_uid, os.fstat(fd).st_gid) != (like.st_uid, like.st_gid):
                os.fchown(fd, like.st_uid, like.st_gid)
            os.fchmod(fd, stat.S_IMODE(like.st_mode) if mode is None else mode)
            os.fsync(fd)
        if path.read_bytes() != data:
            raise OSError(f"{name} could not be written whole")
        return path
    except BaseException:
        clear([path])
        raise


def copy_name(name: str, label: str, h: str) -> str:
    return f"{name}.before-{label}.{h[:12]}"


def kept(folder: Path, name: str, label: str, h: str) -> bytes | None:
    """The copy of a file with this hash; None when there is none. One that isn't what its name says stops everything."""
    copy = copy_name(name, label, h)
    data = read(folder, copy)
    if data is not None and (sha(data) != h or (folder / copy).stat().st_nlink != 1):
        raise Refused(f"{copy} isn't the copy it should be")
    return data


def clear(paths) -> None:
    """Our own spare files go. One that can't be removed is no reason to call the work failed, or undone when it isn't."""
    for path in paths:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def sweep(folder: Path, names) -> None:
    """The spare files that a killed run left behind: only by their full names, as whole() makes them for these files, their copies and
    their lists. Under the folder's lock, and only once every file that counts is known to be a good one: until then a spare may be needed."""
    ours = re.compile(rf"\.(?:{'|'.join(map(re.escape, names))})(?:\.before-{LABEL}\.[0-9a-f]{{12}})?\.[a-z0-9_]{{8}}\.new")
    clear(p for p in folder.iterdir() if ours.fullmatch(p.name) and p.is_file() and not p.is_symlink())


def add(folder: Path, name: str, data: bytes, like: os.stat_result, mode: int | None = None) -> None:
    """A file that isn't there yet, whole or not at all."""
    new = whole(folder, name, data, like, mode)
    try:
        os.rename(new, folder / name)
    except BaseException:
        clear([new])
        raise


def keep(folder: Path, name: str, label: str, data: bytes) -> str:
    """A real copy, never a link to the live file: whatever writes over that one later can't cut this one."""
    copy = copy_name(name, label, sha(data))
    if kept(folder, name, label, sha(data)) is None:
        add(folder, copy, data, (folder / name).stat())
        kept(folder, name, label, sha(data))
    return copy


def settle(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def change(folder: Path, tool: str, what: str, todo: dict[str, bytes | None], was: dict[str, bytes | None], aside: str | None = None) -> None:
    """All of `todo` in place (None: the file goes), or everything as it was. `was` is what was read before.

    Everything that needs room on the disk comes first: each new file, and a second copy of each old one for the way back,
    are written whole beside the live ones. After that there are only renames. `aside`: a file that goes is moved, not deleted."""
    like, new, back, done = (folder / "bridge.py" if (folder / "bridge.py").is_file() else folder).stat(), {}, {}, []
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    log = read(folder, RECORD)
    lines = [{"time": now, "tool": tool, "what": what, "file": n, "before": sha(was[n]), "after": sha(data)} for n, data in todo.items()]
    todo = {**todo, RECORD: (log or b"") + "".join(json.dumps(line) + "\n" for line in lines).encode()}
    was = {**was, RECORD: log}
    plain = stat.S_IMODE(like.st_mode) & 0o666
    try:
        for n, data in todo.items():
            if data is not None:
                new[n] = whole(folder, n, data, *(((folder / n).stat(),) if was[n] is not None else (like, 0o755 if n in RUNS else plain)))
            if was[n] is not None:
                back[n] = whole(folder, n, was[n], (folder / n).stat())
        if any(read(folder, n) != was[n] for n in todo):
            raise Refused("a file was changed by someone else meanwhile")
        signals = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)
        try:
            for n, data in todo.items():
                done.append(n)
                if data is not None:
                    os.replace(new[n], folder / n)
                elif aside:
                    os.replace(folder / n, folder / f"{n}.removed-{aside}.{sha(was[n])[:12]}")
                else:
                    os.unlink(folder / n)
            settle(folder)
            if any(read(folder, n) != data for n, data in todo.items()):
                raise OSError("what stands there now isn't what was put there")
        except BaseException as err:
            try:
                for n in reversed(done):
                    if was[n] is not None:
                        os.replace(back[n], folder / n)
                    else:
                        (folder / n).unlink(missing_ok=True)
                settle(folder)
                if any(read(folder, n) != was[n] for n in todo):
                    raise OSError("not back")
            except BaseException as worse:
                back.clear()                                        # they stay: somebody needs them now
                raise NotWhole(f"{type(err).__name__}: {err}; and the way back failed ({worse}). Not as before: "
                               + " ".join(n for n in todo if (folder / n).is_file() != (was[n] is not None) or was[n] is not None and (folder / n).read_bytes() != was[n])) from err
            raise
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, signals)
    finally:
        clear((*new.values(), *back.values()))


@contextlib.contextmanager
def alone(folder: Path):
    """One run at a time in this folder. (A lock on the folder itself: no file is made for it.)"""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("another run is at work in this folder")
        yield
    finally:
        os.close(fd)


# --- a patch tool -------------------------------------------------------------------------------------------------------

def look(folder: Path, step: int):
    """(the lines this step belongs to, what stands in the folder). Every file is compared before anything else is said."""
    lines = [line for line in LINES if step in steps_of(line)]
    was = {n: read(folder, n) for n in dict.fromkeys(n for line in lines for n in line["files"])}
    return lines, was, {n: sha(data) for n, data in was.items()}


def before(line: dict, step: int) -> int:
    return max(i for i in steps_of(line) if i < step)


def between(line: dict, step: int, now: dict) -> bool:
    """Every file is as before this step or as after it, and not all of them the same: a run was cut off in the middle."""
    return all(stands(line, before(line, step), now, [n]) or stands(line, step, now, [n]) for n in line["files"])


def refuse(lines: list, step: int, now: dict) -> None:
    for line in lines:
        for i in steps_of(line):
            if stands(line, i, now):
                raise Refused(f"this is a {line['line']} after \"{STEPS[i]}\": the order is {', '.join(STEPS[j] for j in steps_of(line) if j)}")
    # Only the files of the line it comes nearest to are named: what another line counts on may mean nothing here.
    fits = lambda line, n: any(stands(line, i, now, [n]) for i in steps_of(line))
    near = max(lines, key=lambda line: sum(1 if fits(line, n) else -1 for n in line["files"]))
    odd = sorted((n for n in near["files"] if not any(fits(line, n) for line in lines if n in line["files"])), key=lambda n: now[n] is None)   # missing ones last
    raise Refused(("not a version this was made for: " if odd else "these files don't belong together: ")
                  + ", ".join(f"{n} {short(now[n], 'missing')}" for n in odd or near["files"]))


def patch(folder: Path, step: int, make, check: bool) -> str:
    lines, was, now = look(folder, step)
    for line in lines:
        for i in steps_of(line):
            if i >= step and stands(line, i, now):
                if not check:
                    sweep(folder, (*line["files"], RECORD))
                return f"already patched ({line['line']}{'' if i == step else ', and ' + STEPS[i] + ' after it'})"
    line = next((line for line in lines if between(line, step, now)), None)
    if line is None:
        refuse(lines, step, now)
    todo = {}
    for n in line["files"]:
        if STEPS[step] in line["files"][n] and not stands(line, step, now, [n]):
            todo[n] = make(n, was[n])
            if n.endswith(".py"):
                compile(todo[n], n, "exec")
            if sha(todo[n]) not in at(line, step, n):
                raise Refused(f"{n} would become {sha(todo[n])[:12]}, not {at(line, step, n)[0][:12]}: this tool or a file beside it isn't the reviewed one")
    said = f"{line['line']}: " + ", ".join(f"{n} {short(now[n], 'new')} -> {short(sha(todo[n]), '')}" for n in todo)
    if check:
        return f"ok {said} (check only, nothing written)"
    sweep(folder, (*line["files"], RECORD))
    for n in todo:
        if was[n] is not None:
            keep(folder, n, STEPS[step], was[n])
    settle(folder)
    change(folder, STEPS[step], "patch", todo, was)
    return f"ok {said}"


def undo(folder: Path, step: int) -> str:
    lines, was, now = look(folder, step)
    if line := next((line for line in lines for i in steps_of(line) if i < step and stands(line, i, now)), None):
        sweep(folder, (*line["files"], RECORD))
        return "not patched, nothing to undo"
    line = next((line for line in lines if between(line, step, now)), None)
    if line is None:
        later = next((STEPS[i] for line in lines for i in reversed(steps_of(line)) if i > step and stands(line, i, now)), None)
        if later:
            raise Refused(f"\"{later}\" came after it: undo that first")
        refuse(lines, step, now)
    todo = {}
    for n in reversed(line["files"]):
        if STEPS[step] in line["files"][n] and not stands(line, before(line, step), now, [n]):
            old = at(line, before(line, step), n)
            copies = [data for h in old if (data := kept(folder, n, STEPS[step], h)) is not None]
            if old and len(copies) != 1:
                raise Refused(f"{'no copy' if not copies else 'more than one copy'} of the old {n} beside it ({copy_name(n, STEPS[step], '…')})")
            todo[n] = copies[0] if old else None
    sweep(folder, (*line["files"], RECORD))
    change(folder, STEPS[step], "undo", todo, was)
    return f"ok undone, {line['line']}: " + ", ".join(f"{n} {short(now[n], 'missing')} -> {short(sha(todo[n]), 'removed')}" for n in todo)


# --- for installers -----------------------------------------------------------------------------------------------------

def where(folder: Path) -> str:
    now = {n: sha(read(folder, n)) for n in dict.fromkeys(n for line in LINES for n in line["files"])}
    for line in LINES:
        for i in steps_of(line):
            if stands(line, i, now):
                return f"{line['line']}, after \"{STEPS[i]}\"; still to come: {', '.join(STEPS[j] for j in steps_of(line) if j > i) or 'nothing'}"
    raise Refused("no known version at a known step: " + ", ".join(f"{n} {short(h, 'missing')}" for n, h in now.items()))


def keep_set(folder: Path, label: str, names: list[str]) -> str:
    was = {n: read(folder, n) for n in names}
    text = (json.dumps({"files": {n: sha(data) for n, data in was.items()}}, indent=1) + "\n").encode()
    listed = read(folder, f"before-{label}.json")
    if listed not in (None, text):
        raise Refused(f"before-{label}.json is there already, for other files: take another label")
    sweep(folder, (*(copy_name(n, label, sha(data)) for n, data in was.items() if data is not None), f"before-{label}.json"))     # only of copies: nobody knows here whether the files are good
    for n, data in was.items():
        if data is not None:
            keep(folder, n, label, data)
    if listed is None:                                              # last: a list says that all its copies are there
        add(folder, f"before-{label}.json", text, folder.stat(), 0o644)
    settle(folder)
    return f"ok kept as before-{label}: " + ", ".join(f"{n} {short(sha(data), '(not there)')}" for n, data in was.items())


def restore_set(folder: Path, label: str) -> str:
    listed = read(folder, f"before-{label}.json")
    if listed is None:
        raise Refused(f"no before-{label}.json here")
    files = json.loads(listed)["files"]
    old = {n: kept(folder, n, label, h) if h else None for n, h in files.items()}
    if any(h and old[n] is None for n, h in files.items()):
        raise Refused("a copy is missing: " + " ".join(copy_name(n, label, h) for n, h in files.items() if h and old[n] is None))
    was = {n: read(folder, n) for n in files}
    todo = {n: old[n] for n in files if was[n] != old[n]}
    sweep(folder, (*files, RECORD, f"before-{label}.json"))         # each file's copy was compared above
    if not todo:
        return "nothing to restore: every file is as it was then"
    change(folder, label, "restore", todo, was, aside=label)
    return "ok restored: " + ", ".join(f"{n} {short(sha(data), 'moved aside')}" for n, data in todo.items())


# --- the way in ---------------------------------------------------------------------------------------------------------

def run(folder: str, work) -> int:
    signals = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)       # it takes about a second: a stop meanwhile waits, and what is said is what was done
    try:
        try:
            if not Path(folder).is_dir():
                raise Refused(f"no such folder: {folder}")
            with alone(Path(folder)):
                said, code = work(Path(folder)), 0
        except NotWhole as err:
            said, code = f"FAILED AND NOT TAKEN BACK: {err}. The old files are in the copies beside them: *.before-*, and .*.new", 3
        except (Refused, OSError, ValueError, KeyError, TypeError, SyntaxError) as err:
            said, code = f"refused, every file is as it was: {err}", 1
        late = signal.sigpending() & STOPS
        for s in late:
            signal.sigwait({s})
        with contextlib.suppress(OSError):                          # nobody may be listening any more
            print(said + (" (asked to stop meanwhile: it was finished first)" if late and code == 0 else ""), flush=True)
        return code
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, signals)


def main(argv: list[str], step: str, make, doc: str) -> int:
    """A patch tool: <dir> [--check | --undo]. make(name, old content or None) gives the new content of one file."""
    places, options = [a for a in argv[1:] if not a.startswith("-")], [a for a in argv[1:] if a.startswith("-")]
    if len(places) != 1 or options not in ([], ["--check"], ["--undo"]):
        print(doc)
        return 2
    i = STEPS.index(step)
    return run(places[0], lambda folder: undo(folder, i) if options == ["--undo"] else patch(folder, i, make, options == ["--check"]))


def own(argv: list[str]) -> int:
    word = re.compile(LABEL + r"\Z")
    what, folder, rest = (argv[1:2] or [""])[0], (argv[2:3] or [""])[0], argv[3:]
    jobs = {"where": (len(rest) == 0, lambda place: where(place)), "keep": (len(rest) > 1, lambda place: keep_set(place, rest[0], rest[1:])),
            "restore": (len(rest) == 1, lambda place: restore_set(place, rest[0]))}
    if not folder or folder.startswith("-") or not all(word.match(a) for a in rest) or len(rest) != len(set(rest)) or not jobs.get(what, (False,))[0]:
        print(__doc__)
        return 2
    return run(folder, jobs[what][1])


if __name__ == "__main__":
    sys.exit(own(sys.argv))

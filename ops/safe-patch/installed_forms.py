"""For the tests: the installed files that safe_patch.py knows, rebuilt from this repository's history, and one place to run the
four tools. The installed adapters aren't commits. They are the hermes.7 snapshot with two reviewed changes put in place (the
25 MiB limits and the first-turn strip); here the same is done again, and the hashes in safe_patch.LINES say whether it is right.
The third adapter form isn't in this repository, because it holds one host's own path. Its folder comes in SAFE_PATCH_DIRS.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPS, ROOT = HERE.parent, HERE.parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import safe_patch

TOOLS = {"strip": OPS / "strip-tools-changed/strip_tools_changed_patch.py", "send-file": OPS / "send-file-narrow/send_file_patch.py",
         "kept-files": OPS / "kept-files-narrow/kept_files_patch.py", "browser-first": OPS / "browser-first/browser_first_patch.py",
         "files-without-words": OPS / "files-without-words/files_without_words_patch.py",
         "hermes-record": OPS / "hermes-record/hermes_record_patch.py"}
FOR_ADAPTERS = tuple(TOOLS)[:4]
# line: (the snapshot, before and after the two changes on its line, where its agent_files.py comes from)
HERMES = {"579840c": ("1158a0b", "a2ef4e3", "a9aa9b2", "791ad1a"), "7b8deb6": ("cbfbd11", "bb928bd", "37e9d39", "cbfbd11")}
HERDR = ("4d13534", "20a4409")
OTHERS = ("request_ledger.py",)                                     # there as well, and none of the tools' business


def show(commit: str, name: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{name}"], check=True, capture_output=True).stdout


def in_place(snapshot: str, before: str, after: str, name: str) -> str:
    """The snapshot's file with the change between two commits, as `patch` puts it in without any leeway."""
    change = subprocess.run(["git", "-C", str(ROOT), "diff", before, after, "--", name], check=True, capture_output=True).stdout
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / name).write_bytes(show(snapshot, name))
        subprocess.run(["patch", "-s", "--fuzz=0", "-p1"], cwd=tmp, input=change, check=True)
        return (Path(tmp) / name).read_text()


def as_installed(bridge: str) -> str:
    """The same code as on the line; by hand the strip went in one function further down, and one comment is shorter."""
    start = bridge.index("# OpenBot 1.3.x wraps a conversation's FIRST message")
    end = bridge.index("\n\n\n", bridge.index("def with_date_hint(")) + 3
    block, rest = bridge[start:end], bridge[:start] + bridge[end:]
    at = rest.index("def parse_user_message(")
    return (rest[:at] + block + rest[at:]).replace(
        "# A person's own files (documents, archives, pictures) may be as large as OpenBot accepts an upload:\n"
        "# 25 MiB each, 32 MiB a message (OpenBot clamps a stated `files` block to these ceilings).\n",
        "# A person's own files may be as large as OpenBot accepts an upload (agent-fabric #117).\n")


def installed(line: str) -> dict[str, bytes]:
    if line in HERDR:
        return {n: show(line, n) for n in ("bridge.py", "herdr_browser.py", "openbot_browser_cli.py", "transcript_reply.py", *OTHERS)}
    snapshot, before, after, agent_files = HERMES[line]
    return {"bridge.py": as_installed(in_place(snapshot, before, after, "bridge.py")).encode(), "hermes_bridge.py": in_place(snapshot, before, after, "hermes_bridge.py").encode(),
            "agent_files.py": show(agent_files, "agent_files.py"), **{n: show(snapshot, n) for n in OTHERS}}


def forms() -> dict[str, tuple[dict[str, bytes], tuple[str, ...]]]:
    """{name: (its files, the steps that are for it)}: all that this repository can make, and the folders in SAFE_PATCH_DIRS."""
    out = {f"Hermes {n}": (installed(n), FOR_ADAPTERS) for n in HERMES} | {f"Herdr {n}": (installed(n), ("browser-first", "files-without-words", "hermes-record")) for n in HERDR}
    for i, folder in enumerate(d for d in os.environ.get("SAFE_PATCH_DIRS", "").split(":") if d):
        out[f"a folder from outside, {i + 1}"] = ({p.name: p.read_bytes() for p in Path(folder).glob("*.py")}, FOR_ADAPTERS)
    return out


def put(folder: Path, files: dict[str, bytes]) -> Path:
    for n, data in files.items():
        (folder / n).write_bytes(data)
    return folder


def tool(step: str, folder: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(TOOLS[step]), str(folder), *extra], capture_output=True, text=True, timeout=120)


def make(step: str):
    """The tool's own make(name, old), for tests of its edits on files of the history that nobody has installed."""
    spec = importlib.util.spec_from_file_location(TOOLS[step].stem, TOOLS[step])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.make


def edit(step: str, folder: Path) -> None:
    """What the tool would write, without its look at the known hashes. Only for such files of the history."""
    kind = "Hermes" if (folder / "hermes_bridge.py").exists() else "Herdr"
    files = next(line["files"] for line in safe_patch.LINES if line["line"].startswith(kind))
    for n in [n for n in files if step in files[n]]:
        (folder / n).write_bytes(make(step)(n, (folder / n).read_bytes() if (folder / n).exists() else None))
        if n in safe_patch.RUNS:
            (folder / n).chmod(0o755)


if __name__ == "__main__":                                          # python3 installed_forms.py <new dir>: one folder per form
    for number, (name, (files, steps)) in enumerate(forms().items()):
        where = Path(sys.argv[1]) / f"{number}-{'+'.join(steps)}"
        where.mkdir(parents=True)
        put(where, files)
        print(f"{where.name}: {name}")

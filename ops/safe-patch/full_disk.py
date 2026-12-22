"""The four tools, their --undo and restore on a disk that is really full (full_disk.sh starts this in a container).

/small is a file system of 2 MB of its own. For each installed form and each step it is filled up to 0, 4, 8 … KB free, and the
work is done each time until there is room enough. Until then it must fail, with every file, mode and the record as before and
nothing left over; and once there is room again, the same work must succeed.
"""
import contextlib
import hashlib
import io
import shutil
import stat
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import installed_forms as forms
import safe_patch as sp

SMALL, APP, FILL = Path("/small"), Path("/small/app"), Path("/small/fill")
PAGE = 4096
bad = []


def state(d: Path) -> dict:
    return {p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), stat.S_IMODE(p.stat().st_mode)) for p in d.iterdir()}


def files(d: Path) -> dict:
    """Without the copies: one that was written before the disk was full may stay, and is whole."""
    return {n: x for n, x in state(d).items() if ".before-" not in n and not n.startswith("before-")}


def fresh(source: Path) -> None:
    FILL.unlink(missing_ok=True)
    if APP.exists():
        shutil.rmtree(APP)
    shutil.copytree(source, APP)


def fill(free: int) -> None:
    with open(FILL, "wb") as f:
        with contextlib.suppress(OSError):
            while True:
                f.write(b"\0" * PAGE)
                f.flush()
    with open(FILL, "r+b") as f:
        f.truncate(max(0, f.seek(0, 2) - free))


def quiet(work) -> int:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = sp.run(str(APP), work)
    return code


def every_level(what: str, source: Path, work) -> None:
    levels = 0
    for free in range(0, SMALL.stat().st_blksize * 400, PAGE):
        fresh(source)
        before = files(APP)
        fill(free)
        code = quiet(work)
        if code == 0:
            break
        levels += 1
        left = [n for n in state(APP) if n.endswith(".new")]
        if code != 1 or files(APP) != before or left:
            bad.append(f"{what}, {free // 1024} KB free: exit {code}, {'files changed' if files(APP) != before else 'files as before'}, left over: {left}")
        FILL.unlink()
        if quiet(work) != 0:
            bad.append(f"{what}, {free // 1024} KB free: it doesn't succeed afterwards, with room")
    else:
        bad.append(f"{what}: never enough room")
    if not levels:
        bad.append(f"{what}: the disk was never full, so nothing was tested")
    print(f"{what}: refused at {levels} fill levels, done with {free // 1024} KB free", flush=True)


def main() -> int:
    if shutil.disk_usage(SMALL).total > 4 * 1024 * 1024:
        print("/small must be a small file system of its own")
        return 2
    for form in sorted(Path("/forms").iterdir()):
        now, steps = Path("/tmp") / form.name, form.name.split("-", 1)[1].split("+")
        shutil.copytree(form, now)
        for step in steps:
            i, make = sp.STEPS.index(step), forms.make(step)
            every_level(f"{form.name[0]} {step}", now, lambda d: sp.patch(d, i, make, False))
            subprocess.run([sys.executable, "-I", str(forms.TOOLS[step]), str(now)], check=True, capture_output=True)
            every_level(f"{form.name[0]} {step} --undo", now, lambda d: sp.undo(d, i))
        names = [p.name for p in form.iterdir()]
        kept = Path("/tmp") / f"{form.name}-kept"
        shutil.copytree(form, kept)
        sp.run(str(kept), lambda d: sp.keep_set(d, "window", names))
        for n in names:                                              # an installer's own files, all different
            (kept / n).write_bytes((kept / n).read_bytes() + b"# new\n")
        every_level(f"{form.name[0]} restore", kept, lambda d: sp.restore_set(d, "window"))
    print("\n".join(bad) or "full disk: PASS")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())

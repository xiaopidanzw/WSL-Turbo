"""Fixtures shared by WSL Turbo copy/move tests. Only use disposable paths."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SHELL = str(ROOT / "shell/du.bash")
WORK = ROOT / "work"
MIB = 1024 ** 2


@contextmanager
def fixture(filesystem="windows", reserve=0):
    assert filesystem in ("windows", "linux")
    base = WORK if filesystem == "windows" else Path("/var/tmp")
    base.mkdir(exist_ok=True)
    if base.resolve() != base or shutil.disk_usage(base).free < reserve + 1024 * MIB:
        raise RuntimeError("test directory must be local, unlinked and have enough free space")
    with tempfile.TemporaryDirectory(dir=base, prefix="turbo transfer ") as tmp:
        yield Path(tmp)


def run(root, args, turbo, *, extra=None, stdin=b"", mask=0o022, expand=False):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("WSL_TURBO_") and k not in ("CDPATH", "BASH_ENV", "POSIXLY_CORRECT")}
    env.update(LC_ALL="C.UTF-8", LANG="C.UTF-8", WSL_TURBO_TRACE="1")
    env.update(extra or {})
    # Both variants load the identical Bash entry point. Include glob expansion
    # in the timings for multi-file copies and moves.
    line = 'source "$0" || exit 99' + "\n"
    if expand:
        line += 'set -- "$1" flat/*.dat "$2"' + "\n"
    line += ("" if turbo else "command ") + '"$@"'
    start = time.monotonic()
    proc = subprocess.run(["bash", "--noprofile", "--norc", "-c", line, SHELL, *args],
                          cwd=root, env=env, input=stdin, capture_output=True, timeout=300, umask=mask)
    elapsed = time.monotonic() - start
    err, route = proc.stderr, ""
    if err.startswith(b"wsl-turbo: "):
        first, _, err = err.partition(b"\n")
        route = first[11:].decode()
    return elapsed, route, (proc.returncode, proc.stdout, err)


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(MIB):
            value.update(chunk)
    return value.digest()


def make_file(path, size):
    block = os.urandom(min(size, MIB))
    value = hashlib.sha256()
    with path.open("xb") as stream:
        while size:
            data = block[:size]
            stream.write(data)
            value.update(data)
            size -= len(data)
    return value.digest()


def make_flat(folder, count):
    folder.mkdir()
    expected = {}
    for i in range(count):
        label = f"data {i:05}.dat"
        data = (b"\xff\0record\r\n" + str(i).encode()) * (i % 4 + 1)
        (folder / label).write_bytes(data)
        expected[label] = data
    return expected


def inventory(root):
    """Compare every path, file type, mode, link target, hardlink group and byte."""
    result, groups = {}, {}
    for item in sorted(root.rglob("*")):
        label = str(item.relative_to(root))
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode):
            content = os.readlink(item)
        elif stat.S_ISREG(info.st_mode):
            group = groups.setdefault((info.st_dev, info.st_ino), label)
            content = (info.st_size, group, info.st_nlink, digest(item))
        else:
            assert stat.S_ISDIR(info.st_mode), label
            content = None
        result[label] = (info.st_mode, content)
    return result

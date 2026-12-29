"""Windows NTFS safety checks. Run via tests/rm_review.py, never on a user path."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import stat
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]
from rm_backups import NO_GRANT_ERROR, WORK, identity, inventory, require, verify_copy
from rm_interrupt import interrupt
from remove import plan
from routing import binary, windows_paths

PEER = ROOT / "bin/rm-peer.exe"
ENTRIES = 129
SPECIAL_NAMES = ("a:b", "file?1", "file.", "file ", "aux.txt",
                 "line\nbreak", "tab\tname", "star*name", "ctrl\x01name")


def check_workspace():
    name = ROOT.parent.name
    require(ROOT.name == "app" and ROOT.parent.parent.name == "work" and
            re.fullmatch(r"rm-review-[0-9a-f]{16}", name), "use tests/rm_review.py")
    require(os.geteuid() != 0 and Path.cwd() == ROOT, "expected ordinary user in the review copy")
    marker = ROOT / ".rm-review"
    paths = [ROOT, WORK, marker, Path(binary("rm"))]
    windows_paths([str(p) for p in paths], default_modes=True)
    require(WORK.is_dir() and not WORK.is_mount() and marker.is_file() and
            marker.stat().st_nlink == 1 and marker.read_bytes() == name.encode("ascii"),
            "invalid isolated review workspace")


def create(path, data):
    with path.open("xb") as out:
        out.write(data)


def fixture():
    source = WORK / ("rm-source-" + secrets.token_hex(8))
    source.mkdir()
    (source / "branch").mkdir()
    create(source / "branch/pinned.bin", os.urandom(32))
    for i in range(ENTRIES - 3):
        create(source / f"sample-{i:03d}", os.urandom(32))
    original = inventory(source)
    require(len(original[0]) == ENTRIES, "wrong source size")
    return source, original


def backup(source, original):
    case = WORK / ("rm-case-" + secrets.token_hex(8))
    case.mkdir()
    create(case / ".rm-test-only", case.name.encode("ascii"))
    create(case / "outside.bin", os.urandom(32))
    tree = case / "tree"
    shutil.copytree(source, tree, symlinks=True)
    require(tree.resolve(strict=True) == tree and not case.is_mount() and
            identity(case)[0] == identity(tree)[0] == identity(WORK)[0],
            "backup is not an independent copy")
    return tree, verify_copy(tree, original)


def guards(case):
    return [(identity(p), p.read_bytes()) for p in (case / ".rm-test-only", case / "outside.bin")]


@contextmanager
def worker(command, case):
    proc = subprocess.Popen(command, cwd=case, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=0)
    try:
        yield proc
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            raise
        finally:
            proc.stdout.close()
            proc.stderr.close()


def receive(proc):
    deadline = time.monotonic() + 60
    line = b""
    while len(line) < 96:
        remaining = deadline - time.monotonic()
        require(remaining > 0 and select.select([proc.stdout], [], [], remaining)[0],
                "worker response timeout")
        data = os.read(proc.stdout.fileno(), 96)
        require(data, "worker closed the channel")
        line += data
        if b"\n" in line:
            require(line.endswith(b"\n") and line.count(b"\n") == 1 and len(line) <= 96,
                    "unexpected extra response")
            return line
    raise RuntimeError("oversized worker response")


def finish(proc, status):
    out, err = proc.communicate(timeout=30)
    require(proc.returncode == status and not out and not err, "unexpected worker exit or output")


def ready(request):
    return f"WR1 READY {request[1]} {ENTRIES}\n".encode()


@contextmanager
def pinned(tree):
    request = plan(str(tree))
    with worker([binary("rm"), "--remove-1"], tree.parent) as proc:
        require(proc.stdin.write(request[0]) == len(request[0]), "short request")
        require(receive(proc) == ready(request) and plan(str(tree)) == request,
                "worker did not pin the expected tree")
        yield proc


def check_probe(tree, statuses):
    request = plan(str(tree))
    check = subprocess.run([binary("rm"), "--check-1"], cwd=tree.parent, input=request[0],
                           capture_output=True, timeout=60)
    if statuses:
        expected = [f"WR1 SKIP {code}\n".encode() for code in statuses]
    else:
        expected = [ready(request).replace(b"READY", b"CHECK")]
    require(check.returncode == (125 if statuses else 0) and check.stdout in expected
            and not check.stderr and plan(str(tree)) == request, "unexpected read-only probe result")
    return check.stdout.decode().strip().split()[-1]


def locked(tree, kind):
    # In a normal CLI invocation a clean refusal may invoke GNU rm. Test only
    # --check-1 here, so a failed lock cannot trigger a second delete path.
    check_probe(tree, ())
    with worker([PEER, "--hold-" + kind], tree.parent) as peer:
        require(receive(peer) == b"READY\n", "Windows peer did not acquire the lock")
        reason = check_probe(tree, (5, 32))
        finish(peer, 0)
    check_probe(tree, ())
    return "lock refused with Windows " + reason


def move_attempt(tree, mode):
    moved = subprocess.run([PEER, mode], cwd=tree.parent, capture_output=True, timeout=30)
    require(moved.returncode == 0 and not moved.stderr, "Windows rename probe failed")
    return moved.stdout


def rename_control(tree):
    target = tree / "branch/pinned.bin"
    before = identity(target), identity(target.parent)
    for mode in ("--rename-file", "--rename-dir"):
        require(move_attempt(tree, mode) == b"MOVED\n", "unlocked rename failed")
    require((identity(tree / "moved-dir/moved.bin"), identity(tree / "moved-dir")) == before,
            "control rename changed file IDs")
    return "unlocked file and directory moved"


def rename_blocked(tree):
    with pinned(tree) as proc:
        for mode in ("--rename-file", "--rename-dir"):
            require(move_attempt(tree, mode) in (b"BLOCKED 32\n", b"BLOCKED 5\n"),
                    "pinned name was movable")
        out, err = proc.communicate(timeout=30)
        require(proc.returncode == 1 and not err and re.fullmatch(NO_GRANT_ERROR, out),
                "worker did not cancel before the first grant")
    return "file and directory blocked, EOF removed 0"


def replaced_root(tree):
    request = plan(str(tree))
    old_id = identity(tree)
    previous = tree.parent / "previous"
    tree.rename(previous)
    tree.mkdir()
    create(tree / "new.bin", b"keep")
    replacement = inventory(tree)
    require(replacement[0] == {Path("."): None, Path("new.bin"): hashlib.sha256(b"keep").digest()},
            "unexpected replacement tree")
    result = subprocess.run([binary("rm"), "--remove-1"], input=request[0], cwd=tree.parent,
                            capture_output=True, timeout=60)
    require((result.returncode, result.stdout, result.stderr) == (1, b"WR1 ERROR 1006 0\n", b"")
            and identity(previous) == old_id and inventory(tree) == replacement,
            "stale target identity accepted")
    return "old request rejected, both roots intact"


def late_entry(tree, after):
    # Add before the first grant or after exactly one batch. A late root
    # entry must survive even if every previously pinned child was removed.
    with pinned(tree) as proc:
        done = 0
        for _ in range((ENTRIES + 31) // 32):
            if done == after:
                late = tree / "late.bin"
                create(late, b"keep")
                late_id = identity(late)
            require(proc.stdin.write(b"G") == 1, "short grant")
            line = receive(proc)
            if line.startswith(b"WR1 ERROR "):
                expected = (145, ENTRIES - 1) if after else (1006, 0)
                require(line == b"WR1 ERROR %d %d\n" % expected, "unexpected error or removal count")
                finish(proc, 1)
                require(identity(late) == late_id and late.read_bytes() == b"keep",
                        "late arrival was removed or replaced")
                return expected[1]
            done += 32
            require(after and done < ENTRIES and line == f"WR1 CONTINUE {done}\n".encode(),
                    "unexpected progress after concurrent change")
    raise RuntimeError("worker incorrectly completed a changed tree")


def remaining(tree, before, removed, extra=False):
    data, ids = inventory(tree)
    if extra:
        require(Path("late.bin") in data, "missing new entry")
        del data[Path("late.bin")]
        del ids[Path("late.bin")]
    require(len(data) == len(before[0]) - removed and data.items() <= before[0].items()
            and ids.items() <= before[1].items(),
            "remaining paths, contents, identities or removal count differ")


def linked_snapshot(tree, kind, before):
    """Verify this fixed fixture without following the one expected link."""
    special, target = Path("special"), Path("branch/pinned.bin")
    found = {Path(".")}
    data, ids = before
    for name, digest in data.items():
        path = tree / name
        info = path.lstat()
        require((info.st_dev, info.st_ino) == ids[name], "fixture identity changed")
        if digest is None:
            require(stat.S_ISDIR(info.st_mode), "fixture directory changed")
            found.update(p.relative_to(tree) for p in path.iterdir())
        else:
            links = 2 if kind == "hardlink" and name == target else 1
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == links and
                    hashlib.sha256(path.read_bytes()).digest() == digest,
                    "fixture file changed")
    require(found == set(data) | {special}, "unexpected fixture entries")
    link = tree / special
    link_id = identity(link)
    if kind == "hardlink":
        require(link_id == ids[target], "hard link changed")
    else:
        require(link.is_symlink() and os.readlink(link) == "../outside.bin", "symlink changed")
    return link_id


def run_case(name, tree, before):
    tree_id = before[1][Path(".")]
    require(identity(tree) == tree_id, "backup root changed")
    if name == "rename-control":
        message = rename_control(tree)
        renamed = {Path("branch"): Path("moved-dir"),
                   Path("branch/pinned.bin"): Path("moved-dir/moved.bin")}
        before = tuple({renamed.get(p, p): value for p, value in table.items()} for table in before)
    elif name == "replace-root":
        message = replaced_root(tree)
        tree = tree.parent / "previous"
    elif name == "pinned":
        message = rename_blocked(tree)
    elif name.startswith("hold-"):
        message = locked(tree, name[5:])
    elif name in ("hardlink", "readonly", "symlink"):
        file = tree / "branch/pinned.bin"
        link = tree / "special"
        if name == "hardlink":
            os.link(file, link)
        elif name == "readonly":
            file.chmod(0o444)
            require(not file.lstat().st_mode & 0o222, "fixture is not read-only")
        else:
            link.symlink_to("../outside.bin")
        if name != "readonly":
            snapshot = linked_snapshot(tree, name, before)
        check_probe(tree, (50,))
        if name != "readonly":
            require(identity(tree) == tree_id and linked_snapshot(tree, name, before) == snapshot,
                    "linked fixture changed during inspection")
            return "read-only refusal, Windows 50"
        require(not file.lstat().st_mode & 0o222, "read-only attribute cleared")
        message = "read-only refusal, Windows 50"
    elif name in ("late-0", "late-32"):
        removed = late_entry(tree, int(name[5:]))
        require(identity(tree) == tree_id, "root changed")
        remaining(tree, before, removed, extra=True)
        return f"removed {removed}, new file intact"
    elif name == "special-names":
        for special in SPECIAL_NAMES:
            create(tree / special, b"keep")
        before = inventory(tree)
        check_probe(tree, (50,))
        require(inventory(tree) == before, "special-name fixture changed during inspection")
        return "read-only refusal, Windows 50"
    else:
        count = int(name.removeprefix("ctrl-c-"))
        boundary = ready(plan(str(tree))) if not count else f"WR1 CONTINUE {count}\n".encode()
        interrupt(tree.parent, boundary)
        require(identity(tree) == tree_id, "root changed")
        remaining(tree, before, count)
        return f"terminal Ctrl+C, exit 130, removed {count}"
    require(identity(tree) == tree_id, "root changed")
    remaining(tree, before, 0)
    return message


CASES = ("rename-control", "hold-file", "hold-dir", "pinned", "replace-root",
         "late-0", "late-32", "ctrl-c-0", "ctrl-c-32", "ctrl-c-96",
         "hardlink", "readonly", "symlink", "special-names")


def special_fallbacks(source, original):
    """Each unsupported WSL name must cleanly decline before a grant, then use GNU rm."""
    base = WORK / ("rm-special-" + secrets.token_hex(8))
    base.mkdir()
    create(base / "outside.bin", b"guard")
    guard = (identity(base / "outside.bin"), (base / "outside.bin").read_bytes())
    env = dict(PATH="/usr/bin:/bin", HOME=str(base), LC_ALL="C.UTF-8",
               WSL_TURBO_TRACE="1", WSL_TURBO_ENABLE_RM="1",
               WSL_INTEROP=os.environ["WSL_INTEROP"])
    for index, special in enumerate(SPECIAL_NAMES):
        case = base / f"case-{index}"
        case.mkdir()
        tree = case / "tree"
        shutil.copytree(source, tree, symlinks=True)
        create(tree / special, b"keep")
        before = inventory(tree)
        check_probe(tree, (50,))
        require(inventory(tree) == before, "special-name backup changed during inspection")
        proc = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c",
                               'source "$0" && rm -rf -- "$1"',
                               str(ROOT / "shell/du.bash"), tree.name],
                              cwd=case, env=env, input=b"", capture_output=True, timeout=120)
        require((proc.returncode, proc.stdout, proc.stderr) ==
                (0, b"", b"wsl-turbo: system rm\n"),
                f"special name {index}: unexpected fallback result, no retry")
        require(not os.path.lexists(tree), "special-name backup still present")
        require(inventory(source) == original, "retained source changed")
        require(guard == (identity(base / "outside.bin"), (base / "outside.bin").read_bytes()),
                "outside guard changed")
        print(f"PASS special-name {index} clean refusal and GNU fallback", flush=True)


def invalid_protocol(source):
    """Malformed request components are Windows 13, never a clean SKIP."""
    case = WORK / ("rm-invalid-" + secrets.token_hex(8))
    case.mkdir()
    tree = case / "tree"
    shutil.copytree(source, tree, symlinks=True)
    before = inventory(tree)
    request, ino, *_ = plan(str(tree))
    fields = request[4:].split(b"\0")
    require(fields[0] == b"WR1" and len(fields) == 8 and fields[-1] == b"",
            "unexpected request framing")
    for index in (3, 5):  # parent path and target component
        changed = list(fields)
        changed[index] = b"bad:component"
        body = b"\0".join(changed)
        malformed = struct.pack("<I", len(body)) + body
        for option in ("--check-1", "--remove-1"):
            result = subprocess.run([binary("rm"), option], cwd=tree.parent, input=malformed,
                                    capture_output=True, timeout=60)
            require((result.returncode, result.stdout, result.stderr) ==
                    (1, b"WR1 ERROR 13 0\n", b""),
                    "invalid protocol component was not rejected as Windows 13")
    require(inventory(tree) == before, "invalid request changed the tree")
    print("PASS invalid protocol component rejected with Windows 13", flush=True)


def main():
    check_workspace()
    require(len(sys.argv) == 1 and PEER.is_file() and PEER.resolve(strict=True) == PEER,
            "expected the isolated Windows test peer and no operands")
    source, original = fixture()
    for name in CASES:
        tree, copied = backup(source, original)
        case = tree.parent
        print("RUN", name, case.name, flush=True)
        before = guards(case)
        try:
            result = run_case(name, tree, copied)
        finally:
            require(guards(case) == before and inventory(source) == original,
                    "outside guard or retained source changed")
        print("PASS", name, result, flush=True)
    special_fallbacks(source, original)
    invalid_protocol(source)
    print(f"PASS {len(CASES)} Windows safety scenarios", flush=True)


if __name__ == "__main__":
    main()

"""Compare rm on verified, freshly generated backups only. Keep the source."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
NO_GRANT_ERROR = rb"WR1 ERROR [1-9][0-9]* 0\n"


def require(condition, message):
    # These checks must still run with python -O.
    if not condition:
        raise RuntimeError(message)


def identity(path):
    info = path.lstat()
    return info.st_dev, info.st_ino


def inventory(path):
    """Keep content and identity by name, so even equal-byte swaps are visible."""
    disk = path.lstat().st_dev
    seen, data, ids = set(), {}, {}
    pending = [path]
    while pending:
        item = pending.pop()
        info = item.lstat()
        require(info.st_dev == disk and info.st_ino not in seen and not item.is_mount(),
                f"unexpected mount or duplicate ID at {item}")
        seen.add(info.st_ino)
        key = item.relative_to(path)
        ids[key] = (info.st_dev, info.st_ino)
        if stat.S_ISDIR(info.st_mode):
            data[key] = None
            pending.extend(item.iterdir())
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"not a private file at {item}")
            data[key] = hashlib.sha256(item.read_bytes()).digest()
    return data, ids


def verify_copy(path, original):
    data, ids = inventory(path)
    require(data == original[0] and set(ids.values()).isdisjoint(original[1].values()),
            "backup differs or shares an identity")
    return data, ids


def probe(backup, count, env, *, eligible):
    """Accept only the precise result expected for this generated sample."""
    result = subprocess.run([sys.executable, "-IBS", str(ROOT / "src/remove.py"),
                             "--check", backup.name], cwd=backup.parent, env=env, input=b"",
                            capture_output=True, timeout=180)
    expected = ((0, f"NTFS rm tree (entries={count}, check only)\n".encode())
                if eligible else (1, b"system rm (Windows 50, check only)\n"))
    require((result.returncode, result.stdout) == expected and not result.stderr,
            "unexpected read-only probe, keeping backup")


def preflight(backup, count, env, before):
    """The inspection entry and a worker without a grant must leave the backup intact."""
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from remove import plan
    finally:
        sys.path.pop(0)
    probe(backup, count, env, eligible=True)
    require(inventory(backup) == before, "backup changed during inspection")
    request, ino, *_ = plan(str(backup))
    # communicate() closes stdin after the framed request. No 'G' is sent.
    stopped = subprocess.run([str(ROOT / "bin/wsl-turbo-rm.exe"), "--remove-1"],
                             input=request, env=env, capture_output=True, timeout=60)
    ready = f"WR1 READY {ino} {count}\n".encode()
    require(stopped.returncode == 1 and not stopped.stderr and
            re.fullmatch(ready + NO_GRANT_ERROR, stopped.stdout),
            "unexpected cancellation response, keeping backup")
    require(inventory(backup) == before, "backup changed without a grant")


def main(files, repeats, fallback):
    require(128 <= files <= 20000 and 1 <= repeats <= 10, "invalid sample size")
    WORK.mkdir(exist_ok=True)
    require(WORK.is_dir() and WORK.resolve() == WORK, "expected a real project work directory")
    if not fallback:
        require(os.access(ROOT / "bin/wsl-turbo-rm.exe", os.X_OK) and
                str(WORK).startswith("/mnt/") and os.geteuid() != 0,
                "requires the built rm helper on WSL, or use --fallback for native routing only")
    base = Path(tempfile.mkdtemp(prefix="rm-backups-", dir=WORK))
    base_id = identity(base)
    print("Retaining generated source in", base, flush=True)
    source = base / "source"
    source.mkdir()
    (source / "empty").mkdir()
    for i in range(files):
        folder = source / f"组 {i // 16:04d}"
        if not i % 16:
            folder.mkdir()
        with (folder / f"file {i:05d}.txt").open("xb") as out:
            out.write(os.urandom(64))
    original = inventory(source)
    data, _ = original
    require(len(data) == files + 2 + (files + 15) // 16, "unexpected source tree")
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", WSL_TURBO_TRACE="1", WSL_TURBO_ENABLE_RM="1")
    if "WSL_INTEROP" in os.environ:
        env["WSL_INTEROP"] = os.environ["WSL_INTEROP"]
    if fallback:
        env["WSL_TURBO_DISABLE_TRANSFERS"] = "1"
    results = {False: [], True: []}
    for n in range(repeats):
        for turbo in ((False, True) if n % 2 == 0 else (True, False)):
            backup = base / f"backup-{n}-{int(turbo)}"
            require(not os.path.lexists(backup) and inventory(source) == original, "source or name changed")
            shutil.copytree(source, backup, symlinks=True)
            backup_id = identity(backup)
            copied = verify_copy(backup, original)
            require(copied[1][Path(".")] == backup_id, "backup root changed")
            if not fallback:
                # Exercise the same preflight on both sides, outside timing.
                preflight(backup, len(data), env, copied)
            require(base.parent == WORK and base.resolve() == base and identity(base) == base_id
                    and backup.parent == base and backup.resolve() == backup and identity(backup) == backup_id
                    and backup_id[0] == base_id[0] and backup.name.startswith("backup-"),
                    "test paths changed")
            # The sole deletion operand is an internally generated basename.
            cmd = 'source "$0" || exit 99\n' + ("" if turbo else "command ") + 'rm -rf -- "$1"'
            start = time.monotonic()
            proc = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", cmd,
                                   str(ROOT / "shell/du.bash"), backup.name], cwd=base,
                                  env=env, input=b"", capture_output=True, timeout=120)
            elapsed = time.monotonic() - start
            require(inventory(source) == original, "source changed during test")
            expected = b""
            if turbo:
                expected = (b"wsl-turbo: system rm\n" if fallback else
                            f"wsl-turbo: NTFS rm tree (entries={len(data)})\n".encode())
            require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", expected),
                    f"unexpected result, no retry: {proc!r}")
            require(not os.path.lexists(backup), "backup still present")
            results[turbo].append(elapsed)
            route = proc.stderr.decode().strip() or "command rm"
            print(f"{backup.name}  {route}  {elapsed:.4f}s  original verified", flush=True)
    if not fallback:
        native, accelerated = [statistics.median(results[k]) for k in (False, True)]
        print(f"Median for {len(data)} entries: {native:.4f}s -> {accelerated:.4f}s")
    else:
        print("Native fallback verified. No acceleration measurement.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--fallback", action="store_true", help="test the disabled transfer route")
    args = parser.parse_args()
    main(args.files, args.repeats, args.fallback)

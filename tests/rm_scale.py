"""Time rm on fresh, verified backups in an isolated WSL review copy.

Counts include the root. The large and limit suites can take hours on 9P.
Each invocation retains its sources and a JSONL transcript under work/.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rm_backups import ROOT, WORK, identity, inventory, probe, require, verify_copy

SUITES = {
    "smoke": (127, 128, 129),
    "threshold": (64, 127, 128, 129, 256, 500, 1000),
    "large": (5000, 10000, 20000),
    "limit": (32768, 32769),
}


def layout(entries):
    # Root, an empty directory, then groups with at most 16 files each.
    groups = (entries - 2 + 16) // 17
    return groups, entries - 2 - groups


def generate(source, entries):
    groups, files = layout(entries)
    source.mkdir()
    (source / "empty").mkdir()
    expected = {Path("."): None, Path("empty"): None}
    for n in range(groups):
        folder = Path(f"组 {n:04d}")
        (source / folder).mkdir()
        expected[folder] = None
    for i in range(files):
        name = Path(f"组 {i % groups:04d}") / f"file {i:05d}.txt"
        data = os.urandom(64)
        with (source / name).open("xb") as out:
            out.write(data)
        expected[name] = hashlib.sha256(data).digest()
    original = inventory(source)
    require(len(expected) == entries and original[0] == expected, "unexpected generated source")
    return original


def accelerated(entries):
    # Check the documented contract independently of the production constants.
    return 128 <= entries <= 32768


def check_probe(backup, entries, env):
    probe(backup, entries, env, eligible=accelerated(entries))


def check_route(proc, entries, plugin):
    route = f"NTFS rm tree (entries={entries})" if accelerated(entries) else "system rm"
    expected = f"wsl-turbo: {route}\n".encode() if plugin else b""
    require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", expected),
            "unexpected status, output or route, no retry")
    return route if plugin else "command rm"


def summary(entries, timings):
    native, plugin = map(median, timings)
    result = dict(native_seconds=native, plugin_seconds=plugin, accelerated=accelerated(entries))
    if accelerated(entries):
        result.update(speedup=native / plugin, saved_seconds=native - plugin)
    return result


def compare(base, base_id, entries, repeats, env, emit):
    require(base.parent == WORK and base.resolve(strict=True) == base
            and identity(base) == base_id, "changed work area")
    source = base / f"source-{entries}"
    original = generate(source, entries)
    native, plugin_times = [], []
    for n in range(repeats):
        for plugin in ((False, True) if n % 2 == 0 else (True, False)):
            name = f"backup-{entries}-{n}-{int(plugin)}"
            backup = base / name
            require(base.resolve(strict=True) == base and identity(base) == base_id
                    and not os.path.lexists(backup) and inventory(source) == original,
                    "changed work area, backup name or source")
            emit("prepare", entries=entries, backup=name, plugin=plugin)
            shutil.copytree(source, backup, symlinks=True)
            backup_id = identity(backup)
            require(backup.resolve(strict=True) == backup and backup_id[0] == base_id[0],
                    "unexpected backup path or device")
            copied = verify_copy(backup, original)
            require(copied[1][Path(".")] == backup_id and base_id not in copied[1].values(),
                    "backup or parent identity changed")

            check_probe(backup, entries, env)
            require(inventory(backup) == copied, "backup changed during inspection")
            require(base.resolve(strict=True) == base and identity(base) == base_id
                    and backup.resolve(strict=True) == backup and identity(backup) == backup_id
                    and backup_id[0] == base_id[0], "test directories changed")
            # Only an internally generated basename is ever passed to rm.
            script = 'source "$0" && declare -F rm >/dev/null || exit 99\n'
            script += ("" if plugin else "command ") + 'rm -rf -- "$1"'
            cmd = ["/bin/bash", "--noprofile", "--norc", "-c", script,
                   str(ROOT / "shell/du.bash"), name]
            start = time.monotonic()
            proc = subprocess.run(cmd, cwd=base, env=env, input=b"", capture_output=True, timeout=300)
            elapsed = time.monotonic() - start
            require(inventory(source) == original, "retained source changed")
            route = check_route(proc, entries, plugin)
            require(not os.path.lexists(backup), "backup still present")
            (plugin_times if plugin else native).append(elapsed)
            emit("trial", entries=entries, repeat=n + 1, plugin=plugin,
                 backup=name, route=route, seconds=elapsed)
    emit("median", entries=entries, repeats=repeats, **summary(entries, (native, plugin_times)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--suite", choices=SUITES, default="smoke")
    parser.add_argument("--repeats", type=int, choices=range(1, 6), default=1)
    args = parser.parse_args(argv)
    from rm_native import check_workspace

    check_workspace()
    WORK.mkdir(exist_ok=True)
    require(WORK.is_dir() and WORK.resolve(strict=True) == WORK and not WORK.is_mount(),
            "expected a real private work directory")
    sizes = SUITES[args.suite]
    require(shutil.disk_usage(WORK).free >= (sum(sizes) + max(sizes)) * 8192 + (64 << 20),
            "insufficient space for retained samples and one backup")
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", WSL_INTEROP=os.environ["WSL_INTEROP"],
               WSL_TURBO_TRACE="1", WSL_TURBO_ENABLE_RM="1")
    base = Path(tempfile.mkdtemp(prefix="rm-scale-", dir=WORK))
    base_id = identity(base)
    with (base / "results.jsonl").open("x", encoding="utf-8") as log:
        def emit(event, **fields):
            line = json.dumps(dict(event=event, **fields))
            print(line, file=log, flush=True)
            print(line, flush=True)

        emit("start", suite=args.suite, sizes=sizes, repeats=args.repeats,
             directory=f"work/{base.name}")
        try:
            for entries in sizes:
                emit("generate", entries=entries, files=layout(entries)[1])
                compare(base, base_id, entries, args.repeats, env, emit)
        except (Exception, KeyboardInterrupt) as exc:
            emit("failed", entries=entries, error=type(exc).__name__)
            raise
        emit("complete", suite=args.suite)


if __name__ == "__main__":
    main()

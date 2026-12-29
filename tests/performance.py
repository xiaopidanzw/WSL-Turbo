"""WSL timing harness. Uses only disposable data unless a real directory is supplied."""
import argparse
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SHELL = str(ROOT / "shell/commands.bash")
WORK = ROOT / "work"

# Bash is already initialized when timing starts. The wrapper, fallback, Windows
# launch, transfer and final pipeline stage all count toward the measured time.
BODY = r'''
source "$0" || exit 90
set -o pipefail
start=$EPOCHREALTIME
RUN
rc=$? stages="${PIPESTATUS[*]}"
printf '\0%s %s %s\n' "$start" "$EPOCHREALTIME" "$stages" >&2
exit "$rc"
'''


def timed(path, argv, accelerated):
    cmd = ('"$@"' if accelerated else 'command "$@"')
    if argv == ["du", "-had1"]:
        cmd += " | sort -hr"
    env = dict(os.environ, LANG="C.UTF-8", LC_ALL="C.UTF-8", WSL_TURBO_TRACE="1")
    env.pop("WSL_TURBO_DISABLE", None)
    env.pop("BASH_ENV", None)
    p = subprocess.run(["bash", "--norc", "-c", BODY.replace("RUN", cmd), SHELL, *argv],
                       cwd=path, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=1200)
    errors, _, timing = p.stderr.rpartition(b"\0")
    start, end, *stages = timing.split()
    status = tuple(map(int, stages)) if len(stages) > 1 else p.returncode
    route = b"original"
    if accelerated:
        route, _, errors = errors.partition(b"\n")
        if not route.startswith(b"wsl-turbo: "):
            raise RuntimeError(f"missing routing marker for {argv[0]}")
        route = route.split(b": ")[1]
    return float(end) - float(start), route.decode(), (status, p.stdout, errors)


def measure(label, path, args, repeats):
    values = [[], []]
    backends = set()
    success = True
    for i in range(repeats):
        pair = {}
        for fast in ([True, False] if i % 2 else [False, True]):
            elapsed, route, (code, out, err) = timed(path, args, fast)
            if fast:
                backends.add(route)
            # Parallel rg can interleave files. Keep duplicates, and require
            # byte-for-byte order for the separate --sort path comparison.
            if args[0] == "rg" and args[1] != "--sort":
                out = b"\n".join(sorted(out.split(b"\n")))
            pair[fast] = code, out, err
            values[fast].append(elapsed)
        if pair[False] != pair[True]:
            success = False
            print("Mismatch: status, stdout bytes, stderr bytes",
                  [(x[0], len(x[1]), len(x[2])) for x in pair.values()], flush=True)
    slow, fast = map(median, values)
    backend = "/".join(sorted(backends))
    print(f"{label:13} {' '.join(args):30} {slow:8.4f}s -> {fast:8.4f}s  "
          f"saved {slow-fast:+8.4f}s  {backend:12} {'OK' if success else 'DIFF'}", flush=True)
    return int(not success)


def existing(path, repeats, only, pattern):
    jobs = [
        ["du", "-had1"], ["du", "-B1", "-d1"],
        ["find", ".", "-type", "f", "-iname", "*.py"],
        ["find", ".", "-type", "f", "-size", "+100k"],
        ["tree", "-n", "-L", "3"], ["ls", "-lah"], ["ls", "-1"],
    ]
    # Never search existing file contents unless the caller supplies a literal.
    if pattern:
        jobs += [["rg", "-nF", "--", pattern, "."],
                 ["rg", "--sort", "path", "-nF", "--", pattern, "."]]
    print(f"Existing directory: {path}", flush=True)
    return sum(measure("existing", path, args, repeats) for args in jobs
               if not only or args[0] == only)


def fixtures(root, count):
    for sub in ("small", "single", "many", "wide"):
        (root / sub).mkdir()
    for i in range(16):
        (root / "small" / f"item {i:02}.txt").write_bytes(b"tiny")
    block = b"T" * (1024 * 1024)
    with (root / "single" / "large.bin").open("wb") as f:
        for _ in range(256):
            f.write(block)
    for i in range(100):
        (root / "many" / f"group-{i}").mkdir()
    for i in range(count):
        folder = root / "many" / f"group-{i%100}"
        suffix = "pdf" if i % 27 == 0 else "txt"
        (folder / f"sample-{i:05}.{suffix}").write_bytes(b"x" * (4097 if i % 4 == 0 else 144))
    for i in range(count // 2):
        (root / "wide" / f"sample-{i:05}").write_bytes(b"x" * 1025)


def suite(label, parent, count, repeats):
    bad = 0
    with tempfile.TemporaryDirectory(dir=parent, prefix="turbo-speed-") as tmp:
        path = Path(tmp)
        print(f"{label}: generating isolated files under {parent}", flush=True)
        fixtures(path, count)
        for scenario in ("small", "single", "many"):
            for args in (["du", "-had1"], ["find", ".", "-type", "f", "-name", "*.pdf"],
                         ["find", ".", "-size", "+1k"], ["tree", "-n"], ["ls", "-lah"]):
                if scenario == "many" and args[0] == "ls":
                    continue
                bad += measure(label + "/" + scenario, path / scenario, args, repeats)
        for args in (["ls", "-lah"], ["ls", "-1"]):
            bad += measure(label + "/wide", path / "wide", args, repeats)
    return bad


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=12000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--filesystem", choices=("both", "linux", "windows"), default="both")
    parser.add_argument("--directory", type=Path, action="append",
                        help="compare an existing directory without creating fixtures (repeatable)")
    parser.add_argument("--only", choices=("du", "find", "tree", "ls", "rg"),
                        help="limit existing directories to a single command")
    parser.add_argument("--pattern", help="also compare parallel and sorted rg for this literal")
    opt = parser.parse_args()
    if not 1 <= opt.count <= 100000 or not 1 <= opt.repeats <= 30:
        parser.error("count must be 1..100000 and repeats 1..30")
    if opt.directory:
        if not all(path.is_dir() for path in opt.directory):
            parser.error("--directory must point to an existing directory")
        if opt.only == "rg" and not opt.pattern:
            parser.error("--only rg requires --pattern")
        mismatches = sum(existing(path, opt.repeats, opt.only, opt.pattern) for path in opt.directory)
        raise SystemExit(int(bool(mismatches)))
    if opt.only or opt.pattern is not None:
        parser.error("--only and --pattern require --directory")
    WORK.mkdir(exist_ok=True)
    t = time.monotonic()
    mismatches = 0
    for label, folder in [("linux", "/var/tmp"), ("windows", WORK)]:
        if opt.filesystem in ("both", label):
            mismatches += suite(label, folder, opt.count, opt.repeats)
    print(f"Done in {time.monotonic()-t:.1f}s, {mismatches} mismatches.")
    raise SystemExit(int(bool(mismatches)))

"""End-to-end search benchmarks. No personal files are searched."""
import argparse
from pathlib import Path
import shutil
from statistics import median
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from performance import timed, WORK

NEEDLE = "TURBO_unique_match"


def measure(disk, path, tool, repeats, direct=False):
    samples = [[], []]
    args = [tool, "-rnF" if tool == "grep" else "-nF", NEEDLE, "."]
    if direct:
        args = [tool, "-nF", NEEDLE, "large.log"]
    for i in range(repeats):
        pair = {}
        for fast in ([True, False] if i % 2 else [False, True]):
            elapsed, route, (code, data, err) = timed(path, args, fast)
            if fast:
                expected = "NTFS" if disk == "windows" and path.name != "small" else "system " + tool
                assert route == expected, (disk, args, route)
            # rg is parallel. Only compare order when the tool guarantees it.
            pair[fast] = code, sorted(data.split(b"\n")) if tool == "rg" else data, err
            samples[fast].append(elapsed)
            assert not code and not err and data, (code, err[:100])
        assert pair[0] == pair[1], (disk, path.name, args)
    slow, fast = map(median, samples)
    lines = data.count(b"\n")
    label = "direct" if direct else path.name
    print(f"{disk}/{label:7} {tool:4} {slow:.4f}s -> {fast:.4f}s "
          f"saved {slow-fast:+.4f}s {slow/fast:.2f}x "
          f"({lines} lines) OK", flush=True)


def fixtures(root, count, large_mib, direct_only):
    for kind, size in (("small", 16), ("many", count)):
        if direct_only:
            break
        folder = root / kind
        folder.mkdir()
        for i in range(size):
            sub = folder / f"group-{i // 100:03}"
            if not i % 100:
                sub.mkdir()
            text = b"source\r\n" * 24
            if not i % 10:
                text += NEEDLE.encode() + b": matched\r\n"
            (sub / f"file {i}.txt").write_bytes(text)
    single = root / "large"
    single.mkdir()
    block = (b"a" * 127 + b"\n") * 8192
    with (single / "large.log").open("wb") as f:
        for i in range(large_mib):
            if i % 16 == 0:
                f.write(NEEDLE.encode() + block[len(NEEDLE):])
            else:
                f.write(block)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=6000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--large-mib", type=int, default=256)
    parser.add_argument("--direct-only", action="store_true")
    parser.add_argument("--tool", choices=("grep", "rg", "both"), default="both")
    parser.add_argument("--filesystem", choices=("windows", "linux", "both"), default="both")
    args = parser.parse_args()
    if not 25 <= args.count <= 100000 or not 1 <= args.repeats <= 30:
        parser.error("count must be 25..100000 and repeats must be 1..30")
    if not 16 <= args.large_mib <= 4096:
        parser.error("large-mib must be 16..4096")
    WORK.mkdir(exist_ok=True)
    for disk, folder in (("linux", "/var/tmp"), ("windows", WORK)):
        if args.filesystem not in ("both", disk):
            continue
        with tempfile.TemporaryDirectory(dir=folder, prefix="turbo-content-") as temp:
            root = Path(temp)
            if shutil.disk_usage(root).free < (args.large_mib + 1024) * 1024**2:
                raise SystemExit(f"Insufficient free space for {disk} fixtures")
            print("Preparing", disk, "fixtures with", args.large_mib, "MiB log", flush=True)
            fixtures(root, args.count, args.large_mib, args.direct_only)
            for name in (("large",) if args.direct_only else ("small", "large", "many")):
                for tool in ("grep", "rg"):
                    if args.tool in ("both", tool):
                        if not args.direct_only:
                            measure(disk, root / name, tool, args.repeats)
                        if name == "large":
                            measure(disk, root / name, tool, args.repeats, direct=True)


if __name__ == "__main__":
    main()

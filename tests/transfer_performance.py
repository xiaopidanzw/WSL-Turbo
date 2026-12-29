"""Time real Bash cp and mv, including dispatch. Verify data after each timed call."""
import argparse
import os
from pathlib import Path
import shutil
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transfer_support import MIB, digest, fixture, make_file, make_flat, run


def files(directory):
    with os.scandir(directory) as entries:
        return {entry.name: entry.inode() for entry in entries}


def compare(filesystem, count, mib, repeats):
    print(filesystem, count, "files", mib, "MiB", repeats, "rounds", flush=True)
    native = filesystem == "linux"
    with fixture(filesystem, 3 * mib * MIB + 8 * 1024 * count) as root:
        large, small, flat, out = (root / n for n in ("large.bin", "small.txt", "flat", "out"))
        large_digest = make_file(large, mib * MIB)
        small.write_bytes(b"tiny\n")
        expected = make_flat(flat, count)
        for entry in [large, flat, flat / next(iter(expected))]:
            os.utime(entry, (1_602_000_000, 1_602_000_000))
        identities = files(flat)

        def measure(title, args, fast, *, expand=False):
            durations = [[], []]
            route = "system " + args[0] if native or not fast else fast
            for i in range(repeats):
                for turbo in ((True, False) if i % 2 else (False, True)):
                    if expand:
                        out.mkdir()
                    original = large.stat().st_ino
                    elapsed, actual, result = run(root, args, turbo, expand=expand)
                    assert result == (0, b"", b""), (title, result)
                    assert actual == (route if turbo else ""), (title, route, actual)
                    durations[turbo].append(elapsed)
                    if expand or "flat" in args:
                        copied = files(out)
                        assert copied.keys() == expected.keys()
                        assert all((out / name).read_bytes() == data for name, data in expected.items())
                        if args[0] == "mv":
                            assert copied == identities and not files(flat)
                            flat.rmdir()
                            out.rename(flat)
                        else:
                            assert files(flat) == identities
                            assert not set(identities.values()).intersection(copied.values())
                            if "-a" in args:
                                assert flat.stat().st_mtime_ns == out.stat().st_mtime_ns
                                sample = next(iter(expected))
                                assert (flat / sample).stat().st_mtime_ns == (out / sample).stat().st_mtime_ns
                            shutil.rmtree(out)
                    elif args[0] == "mv":
                        assert out.stat().st_ino == original and not large.exists()
                        out.rename(large)
                    else:
                        if "large.bin" in args:
                            assert digest(out) == large_digest and out.stat().st_ino != original
                            if "-a" in args:
                                assert large.stat().st_mtime_ns == out.stat().st_mtime_ns
                        else:
                            assert out.read_bytes() == small.read_bytes() == b"tiny\n"
                        out.unlink()
            base, quick = map(median, durations)
            print(f"{title:15} {base:.4f}s -> {quick:.4f}s saved {base - quick:+.4f}s {route} OK",
                  flush=True)

        measure("small cp", ["cp", "small.txt", "out"], None)
        measure("large cp", ["cp", "large.bin", "out"], "NTFS cp copy")
        measure("large cp -a", ["cp", "-a", "large.bin", "out"], "NTFS cp archive-file")
        measure("single mv", ["mv", "large.bin", "out"], None)
        measure("recursive cp", ["cp", "-r", "flat", "out"], "NTFS cp tree")
        measure("archive cp", ["cp", "-a", "flat", "out"], "NTFS cp archive")
        measure("batch cp", ["cp", "out/"], "NTFS cp copy", expand=True)
        measure("batch mv", ["mv", "out/"], "NTFS mv move", expand=True)
        assert digest(large) == large_digest and files(flat) == identities
        print("PASS originals, contents and identities", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, default=1000)
    parser.add_argument("--mib", type=int, default=128)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--filesystem", choices=("windows", "linux", "both"), default="both")
    args = parser.parse_args()
    if not 64 <= args.files <= 8192 or not 16 <= args.mib <= 2048 or not 1 <= args.repeats <= 10:
        parser.error("files 64..8192, mib 16..2048, repeats 1..10")
    for kind in ("windows", "linux") if args.filesystem == "both" else (args.filesystem,):
        compare(kind, args.files, args.mib, args.repeats)


if __name__ == "__main__":
    main()

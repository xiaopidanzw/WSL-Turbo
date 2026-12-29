"""Optional copy checks between two local Windows drives. Never reuse a user file."""
import argparse
import os
from pathlib import Path
import shutil
from statistics import median
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from transfer_support import MIB, WORK, fixture, run, digest, make_file, make_flat
from routing import windows_paths


def check(src, dst, size, repeats):
    large = src / "sample.bin"
    expected = make_file(large, size * MIB)
    timings = [[], []]
    for i in range(repeats):
        for turbo in ((True, False) if i % 2 else (False, True)):
            output = dst / "copied.bin"
            elapsed, route, result = run(src, ["cp", str(large), str(output)], turbo)
            assert result == (0, b"", b"") and route == ("NTFS cp copy" if turbo else ""), (route, result)
            assert digest(output) == expected
            output.unlink()
            timings[turbo].append(elapsed)
    assert digest(large) == expected
    print(f"{src.parts[2]} to {dst.parts[2]} {size} MiB "
          f"{median(timings[0]):.4f}s -> {median(timings[1]):.4f}s OK", flush=True)

    folder = src / "group"
    data = make_flat(folder, 70)
    sub = folder / "native"
    sub.mkdir()
    (sub / "link").symlink_to("../data 00000.dat")
    for path in (folder, sub, folder / "data 00000.dat"):
        os.utime(path, (1_602_000_000, 1_602_000_000))
    for option, mode in [("-r", "tree"), ("-a", "archive")]:
        dest = dst / ("mixed-" + mode)
        _, route, result = run(src, ["cp", option, str(folder), str(dest)], True)
        assert result == (0, b"", b"") and route == (
            f"NTFS cp {mode} + GNU (groups=1 fast=70 native=1)"), (route, result)
        assert os.readlink(dest / "native/link") == "../data 00000.dat"
        assert all((dest / n).read_bytes() == payload for n, payload in data.items())
        if option == "-a":
            for path in (dest, dest / "native", dest / "data 00000.dat"):
                assert path.stat().st_mtime_ns == 1_602_000_000 * 10**9
    (sub / "link").unlink()
    sub.rmdir()
    files = [str(folder / name) for name in data]
    for name, cmd, expected_route in (("tree", ["cp", "-r", str(folder)], "NTFS cp tree"),
                                      ("copies", ["cp", *files], "NTFS cp copy"),
                                      ("moved", ["mv", *files], "system mv")):
        dest = dst / name
        if name != "tree":
            dest.mkdir()
        _, route, result = run(src, [*cmd, str(dest)], True)
        assert result == (0, b"", b"") and route == expected_route, (route, result)
        assert all((dest / n).read_bytes() == payload for n, payload in data.items())
        assert all((folder / n).exists() == (name != "moved") for n in data)
    print("mixed -a/-r, tree, batch copy and native cross-drive move OK", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--peer", type=Path, required=True, help="existing folder on a second Windows drive")
    parser.add_argument("--mib", type=int, default=128)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 16 <= args.mib <= 2048 or not 1 <= args.repeats <= 10:
        parser.error("mib 16..2048, repeats 1..10")
    peer = args.peer.absolute()
    if peer.resolve() != peer or not peer.is_dir():
        parser.error("use an existing directory without symlinks")
    space = (1024 + args.mib * 3) * MIB
    if shutil.disk_usage(peer).free < space:
        parser.error("insufficient temporary space")
    with fixture(reserve=space) as local:
        first = windows_paths([str(WORK)], default_modes=True)[0]
        second = windows_paths([str(peer)], default_modes=True)[0]
        if first == second:
            parser.error("--peer must be on a different DrvFs drive")
        with tempfile.TemporaryDirectory(dir=peer, prefix="wsl-turbo-peer-") as tmp:
            other = Path(tmp)
            check(local, other, args.mib, args.repeats)
            check(other, local, args.mib, args.repeats)


if __name__ == "__main__":
    main()

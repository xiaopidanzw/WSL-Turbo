"""Compare actual Bash cp/mv with Ubuntu in separate, disposable worktrees."""
import os
from pathlib import Path
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transfer_support import MIB, fixture, inventory, make_flat, run

SAMPLE = os.urandom(MIB)
OLD = 1000000000


def write_large(path, mib=16):
    with path.open("xb") as stream:
        for _ in range(mib):
            stream.write(SAMPLE)
    os.utime(path, (OLD, OLD))


def basic(root):
    (root / "file").write_bytes(b"\0text\r\noriginal")
    (root / "existing").write_bytes(b"keep on decline")
    (root / "dir").mkdir()


def single(root):
    basic(root)
    write_large(root / "big.bin")


def tree(root):
    src = root / "tree"
    src.mkdir()
    (src / "empty").mkdir()
    (src / "目录 name").mkdir()
    (src / "目录 name/小文件").write_bytes(b"")
    (src / "目录 name/.dot").write_bytes(SAMPLE[:10000])
    (src / "x ' $() [1] & ! ;.txt").write_bytes(b"ok")
    (src / "-option").write_bytes(b"plain")
    (src / "a").write_bytes(b"one code unit")
    (src / "中").write_bytes(b"one unicode code unit")
    (src / "😀.bin").write_bytes(SAMPLE)
    make_flat(src / "flat", 33)
    (root / "out").mkdir()


def flat(root):
    make_flat(root / "flat", 67)
    (root / "out").mkdir()


def plus(prepare, change):
    def create(root):
        prepare(root)
        change(root)
    return create


def check_times(root, command):
    if command[0] == "cp" and "big.bin" in command and (root / "big.bin").exists():
        src = (root / "big.bin").stat()
        assert int(src.st_mtime) == OLD
        for f in (root / "new", root / "dir/big.bin"):
            if f.exists():
                assert f.stat().st_ino != src.st_ino
                if {"-p", "-a", "--archive"}.intersection(command):
                    assert f.stat().st_mtime_ns == src.st_mtime_ns
                else:
                    assert int(f.stat().st_mtime) != OLD


class Checks:
    count = 0

    def pair(self, args, prepare=basic, route="system", *, fs="windows", ok=True, **kwargs):
        expected_route = "system " + args[0] if route == "system" else route
        results, trees = [], []
        with fixture(fs, reserve=128 * MIB) as tmp:
            for turbo in (False, True):
                root = tmp / ("turbo" if turbo else "native")
                root.mkdir()
                prepare(root)
                self_copy = args[0] == "cp" and args[-2:] == ["tree", "tree/child"]
                if self_copy:
                    original = inventory(root)
                    source = inventory(root / "tree")
                _, actual, result = run(root, args, turbo, **kwargs)
                if actual != (expected_route if turbo else ""):
                    raise AssertionError((args[:4], args[-1], actual, expected_route, result))
                if ok is not None:
                    assert (result[0] == 0) == ok, (args[:4], result)
                if args[:2] == ["cp", "-av"]:
                    # Verbose lines follow readdir order, which can differ
                    # between the two separately created NTFS fixtures.
                    assert actual == ("system cp" if turbo else "")
                    lines = result[1].splitlines(keepends=True)
                    assert len(lines) == 1 + len(inventory(root / "tree"))
                    result = result[0], sorted(lines), result[2]
                results.append(result)
                check_times(root, args)
                snapshot = inventory(root)
                if self_copy:
                    # GNU cp can discover the new child at different points in
                    # readdir order. Check every partial entry against its source
                    # and require the original tree to be exactly unchanged.
                    assert actual == ("system cp" if turbo else "")
                    child = root / "tree/child"
                    if child.exists():
                        assert child.is_dir() and not child.is_symlink()
                        for name, entry in inventory(child).items():
                            assert source[name] == entry, (name, entry)
                    snapshot = {k: v for k, v in snapshot.items()
                                if k != "tree/child" and not k.startswith("tree/child/")}
                    assert snapshot == original
                trees.append(snapshot)
                for f in root.rglob("*"):
                    if not f.is_symlink() and not (f.lstat().st_mode & stat.S_IWUSR):
                        f.chmod(0o700)
            if results[0] != results[1] or trees[0] != trees[1]:
                changed = [key for key in trees[0].keys() | trees[1].keys()
                           if trees[0].get(key) != trees[1].get(key)]
                raise AssertionError((args[:4], args[-1], results, changed[:10]))
        self.count += 1

    def singles(self):
        pair = self.pair
        for args in (["cp", "file", "new"], ["cp", "file", "dir/"], ["cp", "file", "existing"],
                     ["cp", "-vi", "file", "existing"], ["cp", "-a", "file", "new"],
                     ["cp", "-n", "file", "existing"], ["cp", "-t", "dir", "file"],
                     ["mv", "file", "new"], ["mv", "dir", "copy"], ["mv", "-i", "file", "existing"],
                     ["mv", "--", "file", "dir"], ["mv", "file", "existing"]):
            pair(args, stdin=b"n\n", ok=None)
        for args in (["cp", "file", "file"], ["cp", "missing", "file"],
                     ["cp", "file", "missing/"], ["cp", "dir", "new"],
                     ["cp", "file", "missing/new"], ["mv", "missing", "dir"], ["mv", "dir", "dir"]):
            pair(args, ok=False)
        for target in ["x", "new", "dir/", "unusual 😀' $&.out"]:
            pair(["cp", "big.bin", target], single, "NTFS cp copy")
        pair(["cp", "--", "-leading", "-target"],
             lambda r: write_large(r / "-leading"), "NTFS cp copy")
        pair(["cp", "big.bin", "new"], single, mask=0o222)
        pair(["cp", "-p", "big.bin", "new"], single)
        pair(["cp", "-a", "big.bin", "new"], single, "NTFS cp archive-file")
        pair(["cp", "--archive", "big.bin", "dir/"], single, "NTFS cp archive-file")
        pair(["cp", "-a", "big.bin", "existing"], single)
        pair(["cp", "-a", "big.bin", "missing/"], single, ok=False)
        pair(["cp", "-a", "big.bin", "new"], single, fs="linux")
        pair(["cp", "big.bin", "existing"], single)
        pair(["cp", "big.bin", "missing/"], single, ok=False)
        pair(["cp", "-r", "big.bin", "missing/"], single, ok=False)
        pair(["cp", "big.bin", "new"], single, extra={"WSL_TURBO_DISABLE_TRANSFERS": "1"})
        pair(["cp", "big.bin", "new"], single, "", extra={"WSL_TURBO_DISABLE": "1"})
        pair(["cp", "big.bin", "new"], single, fs="linux")
        pair(["cp", "link", "new"], plus(single, lambda r: (r / "link").symlink_to("big.bin")))
        pair(["cp", "big.bin", "link"], plus(single, lambda r: (r / "link").symlink_to("file")))
        pair(["cp", "big.bin", "new"], plus(single, lambda r: os.link(r / "big.bin", r / "alias")))
        pair(["cp", "big.bin", "new"], plus(single, lambda r: (r / "big.bin").chmod(0o444)))
        pair(["cp", "big.bin", "new"], plus(basic, lambda r: write_large(r / "big.bin", 15)))
        print(self.count, "single-file, option and error cases OK", flush=True)

    def directories(self):
        pair = self.pair
        for args in (["cp", "-r", "tree", "new"], ["cp", "-R", "tree/", "out/"],
                     ["cp", "-r", "tree", "new/"], ["cp", "-R", "tree/", "new//"],
                     ["cp", "--recursive", "--", "tree", "out/新目录"]):
            pair(args, tree, "NTFS cp tree")
        pair(["cp", "--recursive", "tree", "missing/."], tree, ok=False)
        pair(["cp", "-r", "tree", "out"], tree, fs="linux")
        pair(["cp", "-r", "tree/.", "out"], tree)
        pair(["cp", "-r", "./tree", "out/../new"], tree)
        pair(["cp", "-r", "dir", "small"], basic)
        pair(["cp", "-r", "tree", "tree/child"], tree, ok=False)
        pair(["cp", "-r", "tree", "out"], plus(tree, lambda r: (r / "out/tree").mkdir()))
        pair(["cp", "-r", "tree", "out"], plus(tree, lambda r: (r / "tree/link").symlink_to("empty")),
             "NTFS cp tree + GNU (groups=1 fast=40 native=1)")
        pair(["cp", "-r", "tree", "new"], plus(tree, lambda r: os.link(r / "tree/-option", r / "tree/hard")),
             "NTFS cp tree + GNU (groups=2 fast=39 native=2)")
        pair(["cp", "-r", "tree", "out"], plus(tree, lambda r: (r / "tree/-option").chmod(0o444)),
             "NTFS cp tree + GNU (groups=1 fast=39 native=1)")
        pair(["cp", "-r", "tree", "link"], plus(tree, lambda r: (r / "link").symlink_to("out")))
        pair(["cp", "-r", "link", "dest"], plus(tree, lambda r: (r / "link").symlink_to("tree")))
        pair(["cp", "-r", "tree", "out"], plus(tree, lambda r: (r / "tree/a:b").write_bytes(b"?")))
        pair(["cp", "-a", "tree", "new/"], tree, "NTFS cp archive")
        pair(["cp", "--archive", "--", "tree/", "out/"], tree, "NTFS cp archive")
        pair(["cp", "-a", "tree", "out"], tree, fs="linux")
        pair(["cp", "-a", "tree", "out"], tree, extra={"WSL_TURBO_DISABLE_TRANSFERS": "1"})
        pair(["cp", "-a", "tree", "out"], tree, "", extra={"WSL_TURBO_DISABLE": "1"})
        pair(["cp", "-a", "tree", "out"], plus(tree, lambda r: (r / "out/tree").mkdir()))
        pair(["cp", "-a", "tree", "tree/child"], tree, ok=False)
        pair(["cp", "-a", "tree/.", "out/"], tree)
        pair(["cp", "-a", "tree", "link"], plus(tree, lambda r: (r / "link").symlink_to("out")))
        pair(["cp", "-a", "link", "dest"], plus(tree, lambda r: (r / "link").symlink_to("tree")))
        pair(["cp", "-av", "tree", "out"], tree)
        pair(["cp", "-a", "tree", "out", "target"], tree, ok=False)
        print(self.count, "cumulative, including mixed directory trees OK", flush=True)

    def batches(self):
        def two_big(root):
            write_large(root / "a", 8)
            write_large(root / "b", 8)
            (root / "out").mkdir()

        self.pair(["cp", "a", "b", "out"], two_big, "NTFS cp copy")
        self.pair(["cp", "--", "a", "b", "out"], two_big, "NTFS cp copy")
        self.pair(["cp", "file", "existing", "dir"])
        short = plus(flat, lambda r: (r / "flat/a").write_bytes(b"one letter"))
        names = [f"flat/data {i:05}.dat" for i in range(67)]
        self.pair(["mv", "flat/a", *names, "out"], short, "NTFS mv move")
        for command in ("cp", "mv"):
            route = "NTFS cp copy" if command == "cp" else "NTFS mv move"
            batch = [command, *names, "out/"]
            self.pair(batch, flat, route)
            self.pair([command, "--", *names[:64], "out"], flat, route)
            self.pair([command, *names[:63], "out"], flat)
            self.pair(batch, flat, fs="linux")
            self.pair(batch, flat, extra={"WSL_TURBO_DISABLE_TRANSFERS": "1"})
            self.pair(batch, flat, "", extra={"WSL_TURBO_DISABLE": "1"})
            existing = plus(flat, lambda r: (r / "out/data 00001.dat").write_bytes(b"exists"))
            self.pair(batch, existing)
            self.pair([command, "-i", *names, "out"], existing, stdin=b"n\n", ok=None)
            self.pair([command, *names, "absent"], flat, ok=False)
            self.pair([command, *names, "missing", "out"], flat, ok=False)
            self.pair([command, *names, "extra", "out"],
                      plus(flat, lambda r: (r / "extra").write_bytes(b"distinct parent")))
            self.pair(batch, plus(flat, lambda r: os.link(r / names[0], r / "hard")))
            self.pair([command, *names, "flat/link", "out"],
                      plus(flat, lambda r: (r / "flat/link").symlink_to("data 00001.dat")))
            self.pair([command, *names, "alias"], plus(flat, lambda r: (r / "alias").symlink_to("out")))
        print(self.count, "cumulative, including 63/64-file boundary and collisions OK", flush=True)

    def mixed(self):
        with fixture("windows") as ntfs, fixture("linux") as linux:
            for src, dst in ((ntfs, linux), (linux, ntfs)):
                folder = src / "mixed"
                data = make_flat(folder, 68)
                names = [str(folder / n) for n in data]
                for command in ("cp", "mv"):
                    out = dst / (command + "-dest")
                    out.mkdir()
                    _, route, result = run(src, [command, *names, str(out)], True)
                    assert route == "system " + command and result == (0, b"", b"")
                    assert all((out / n).read_bytes() == b for n, b in data.items())
                    assert all((folder / n).exists() == (command == "cp") for n in data)
                    self.count += 1
            # Absolute Windows paths are eligible from an ext4 working directory.
            src, dst = ntfs / "data.bin", ntfs / "copy.bin"
            write_large(src)
            _, route, result = run(linux, ["cp", str(src), str(dst)], True)
            assert route == "NTFS cp copy" and result == (0, b"", b"")
            assert src.read_bytes() == dst.read_bytes()
            self.count += 1
        print(self.count, "total cases OK, including Linux and mixed paths", flush=True)


if __name__ == "__main__":
    tests = Checks()
    for group in sys.argv[1:] or ["singles", "directories", "batches", "mixed"]:
        assert group in ("singles", "directories", "batches", "mixed")
        getattr(tests, group)()

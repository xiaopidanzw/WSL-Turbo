"""Compare plain Bash cp and WSL Turbo on entirely synthetic, mixed NTFS trees.

Run from WSL with --windows-python /mnt/c/.../python.exe. The Windows process
only generates synthetic content and measures results in the fresh fixture.
Its setup, full SHA-256 verification and cleanup are outside the timings.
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

# Number of regular dirs, fast files, fast bytes, delegated file distribution
# and delegated bytes. The full profile contains 927 subdirectories in total.
FULL = (921, 5328, 913_033_940, (34, 32, 26, 22, 21, 22), 81_562_777)
SMALL = (26, 160, 8_000_000, (3, 4, 6, 6, 3, 4), 1_900_000)
SECOND = 1_000_000_000
STREAM = ":WslTurboTest"
STAMP = 1_602_000_000
SOURCE_NAME = "source"


def layout(root, spec):
    dirs, fast, size, counts, native_size = spec
    main = []
    for i in range(dirs):
        parent = root if i < 24 else main[(i - 24) // 8]
        main.append(parent / f"branch {i}")
    groups = [main[i] / f"special {i}" for i in range(6)]
    return main, groups


def generate(root, spec):
    import ctypes
    _, fast, size, counts, native_size = spec
    main, groups = layout(root, spec)
    root.mkdir()
    for d in main + groups:
        d.mkdir()
    block = os.urandom(1024 * 1024)
    def write(p, i, total, count):
        m, r = divmod(total, count)
        n = m + int(i < r)
        with p.open("xb") as f:
            f.write(i.to_bytes(8, "little"))
            n -= 8
            while n > 0:
                f.write(block[:n])
                n -= len(block)

    def stamp(p, i):
        t = (STAMP + i) * SECOND + 123456700
        os.utime(p, ns=(t, t))

    for i in range(fast):
        p = main[i % len(main)] / f"data {i}.bin"
        write(p, i, size, fast)
        stamp(p, i)
    index = 0
    for i, d in enumerate(groups):
        if i < 2:
            assert ctypes.windll.kernel32.SetFileAttributesW(str(d), 2)
        for k in range(counts[i]):
            p = d / f"case {k}.bin"
            write(p, index, native_size, sum(counts))
            if i >= 4 and k < 2:
                with open(str(p) + STREAM, "xb") as extra:
                    extra.write(b"synthetic stream")
            stamp(p, index)
            if (i == 2 and k < 4) or (i == 3 and k < 5):
                p.chmod(0o444)
            index += 1
    for i, d in enumerate([root, *main, *groups]):
        stamp(d, i)


def manifest(root):
    entries = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        attrs = info.st_file_attributes
        assert not attrs & 1024, "unexpected reparse point"
        content, size, stream = "", 0, ""
        if path.is_file():
            size = info.st_size
            with path.open("rb") as f:
                content = hashlib.file_digest(f, "sha256").hexdigest()
            try:
                stream = Path(str(path) + STREAM).read_text(encoding="ascii")
            except FileNotFoundError:
                pass
        else:
            assert path.is_dir()
        entries[path.relative_to(root).as_posix()] = (
            content, size, info.st_mtime_ns, attrs & 3, stream, info.st_nlink)
    print(json.dumps(entries))


def windows_worker(action, path, profile):
    root = Path(path)
    base = Path(__file__).resolve().parents[1] / "work"
    if (root.parent.parent != base or not root.parent.name.startswith("turbo transfer ")
            or root.name not in (SOURCE_NAME, "copy1", "copy2") or root.resolve() != root):
        raise ValueError("expected a disposable fixture under work/")
    if action == "generate" and root.name == SOURCE_NAME:
        generate(root, FULL if profile == "full" else SMALL)
    elif action == "manifest":
        manifest(root)
    else:
        raise ValueError("unknown worker operation")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from transfer_support import fixture, run
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows-python", required=True, help="WSL path of Windows Python 3.11+")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--repeats", type=int, choices=range(1, 6), default=2)
    args = parser.parse_args()
    spec = FULL if args.full else SMALL
    dirs, fast, size, counts, native_size = spec
    def winpath(path):
        return subprocess.check_output(["wslpath", "-w", str(path)], text=True).rstrip("\r\n")
    script = winpath(Path(__file__).resolve())
    def worker(action, path):
        result = subprocess.check_output([args.windows_python, "-IBS", script, action, winpath(path),
                                          "full" if args.full else "small"], timeout=300)
        if action == "manifest":
            return json.loads(result)

    def clear_readonly(root):
        for number, d in enumerate(layout(root, spec)[1]):
            for i in range({2: 4, 3: 5}.get(number, 0)):
                path = d / f"case {i}.bin"
                if path.is_file() and not path.is_symlink():
                    path.chmod(0o666)

    with fixture(reserve=3 * (size + native_size)) as tmp:
        src = tmp / SOURCE_NAME
        print("Synthetic files", fast + sum(counts), "dirs", dirs + 6,
              "bytes", size + native_size, flush=True)
        reference = {}
        timings = {"-r": [[], []], "-a": [[], []]}
        original = None
        try:
            worker("generate", src)
            for i in range(args.repeats):
                for j, opt in enumerate(["-r", "-a"]):
                    for turbo in ((False, True) if (i + j) % 2 else (True, False)):
                        dst = tmp / ("copy1" if turbo else "copy2")
                        print("Run", i + 1, "turbo" if turbo else "GNU", opt, flush=True)
                        elapsed, route, result = run(tmp, ["cp", opt, src.name, dst.name], turbo)
                        print(f"{elapsed:.4f}s {route or 'command cp'}", flush=True)
                        mode = "tree" if opt == "-r" else "archive"
                        expected = f"NTFS cp {mode} + GNU (groups=6 fast={fast} native={sum(counts)})"
                        assert result == (0, b"", b"") and route == (expected if turbo else ""), (route, result)
                        assert set(tmp.iterdir()) == {src, dst}
                        if original is None:
                            original = worker("manifest", src)
                            assert len(original) == 1 + dirs + 6 + fast + sum(counts)
                            assert sum(v[1] for v in original.values()) == size + native_size
                            assert sum(bool(v[3] & 1) for v in original.values()) == 9
                            assert sum(bool(v[3] & 2) for v in original.values()) == 2
                            assert sum(bool(v[4]) for v in original.values()) == 4
                        output = worker("manifest", dst)
                        assert output.keys() == original.keys()
                        for name, item in output.items():
                            source = original[name]
                            assert source[:2] == item[:2], name
                            if opt == "-a":
                                assert item[2] == source[2] // SECOND * SECOND, (name, item, source)
                            else:
                                assert item[2] // SECOND != source[2] // SECOND, name
                                item[2] = None
                        if opt in reference:
                            for name, item in output.items():
                                assert reference[opt][name] == item, (name, reference[opt][name], item)
                        else:
                            reference[opt] = output
                        print("Full content and metadata checks OK", flush=True)
                        timings[opt][turbo].append(elapsed)
                        clear_readonly(dst)
                        shutil.rmtree(dst)
            assert worker("manifest", src) == original, "source changed"
        finally:
            for name in [src.name, "copy1", "copy2"]:
                clear_readonly(tmp / name)
        for opt, (system, turbo) in timings.items():
            a, b = median(system), median(turbo)
            print(f"{opt}: GNU {a:.4f}s -> WSL Turbo {b:.4f}s, {a/b:.2f}x", flush=True)


if __name__ == "__main__":
    if os.name == "nt":
        windows_worker(*sys.argv[1:])
    else:
        main()

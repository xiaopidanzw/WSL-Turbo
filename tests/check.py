"""Run inside WSL on the project drive with python3 tests/check.py."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SHELL = str(ROOT / "shell/du.bash")
WORK = ROOT / "work"
WORK.mkdir(exist_ok=True)


def run(cwd, argv, plugin, env):
    launcher = ['bash', '--norc', '-c', 'source "$0" && du "$@"', SHELL] if plugin else ['du']
    result = subprocess.run(launcher + argv, cwd=cwd, env=env, capture_output=True, timeout=30)
    return result.returncode, result.stdout, result.stderr


def compare(cwd, argv, native=True, extra=None):
    env = dict(os.environ, WSL_TURBO_TRACE="1")
    for key in ("DU_BLOCK_SIZE", "BLOCK_SIZE", "BLOCKSIZE", "POSIXLY_CORRECT", "WSL_TURBO_DISABLE"):
        env.pop(key, None)
    if extra:
        env.update(extra)
    expected = run(cwd, argv, False, env)
    actual = run(cwd, argv, True, env)
    route = b"wsl-turbo: " + (b"NTFS" if native else b"system du") + b"\n"
    if env.get("WSL_TURBO_DISABLE") == "1":
        route = b""
    if actual != (expected[0], expected[1], route + expected[2]):
        print("FAILED", argv, extra)
        for a, b in zip(expected[1].splitlines(), actual[1].splitlines()):
            if a != b:
                print("First difference:", a[:180], b[:180])
                break
        print("expected", expected[0], len(expected[1]), expected[2][:240])
        print("actual", actual[0], len(actual[1]), actual[2][:240])
        return 1
    return 0


def fixtures(base):
    for name in ["a", "b", "empty", "中文 目录", "A long" + "X"*100]:
        (base / name).mkdir()
    for n in [0, 1, 512, 630, 700, 900, 1024, 4095, 4096, 4097, 9010, 1048577]:
        (base / "a" / f"file-{n}").write_bytes(b'x' * n)
    for name in ["-h", "🇨🇳 file", "apostrophe's", ".hidden", "Z", "x", "中文 目录/a b"]:
        (base / name).write_bytes(b'X' * 2100)
    os.link(base / "a/file-9010", base / "b/hard")
    os.symlink("a", base / "dirlink")
    os.symlink("missing", base / "broken")
    os.symlink("..", base / "b/cycle")
    deep = base / ("A long" + "X"*100) / ("Y"*100) / ("Z"*100)
    deep.mkdir(parents=True)
    (deep / "leaf").write_bytes(b"x"*16384)
    # More than one directory information batch.
    for i in range(660):
        (base / "b" / f"other{i:03}").write_bytes(b"x"*(10 if i % 3 else 3000))


def main():
    with tempfile.TemporaryDirectory(prefix="test du ", dir=WORK) as tmp:
        base = Path(tmp)
        fixtures(base)
        cases = [
            [], ["-had1"], ["-ahd", "1"], ["-d0"], ["-h"], ["-ha"], ["-aB1"],
            ["-a0d1"], ["-csh", "b", "a"], ["-lsh", "a", "b"], ["-l", "-a", "-B1"],
            ["-s", "a", "a"], ["-sh", "a/file-9010", "b"], ["-sc", "b", "a/file-9010"],
            ["-m"], ["-k"], ["--max-depth=1", "--all", "--human-readable", "."],
            ["--block-size", "4096", "-d", "1"], ["--count-links", "-hs", "b"],
            ["-sh", "中文 目录/", "apostrophe's"], ["-hd1", str(base)],
            ["-a", "-d1", "./a/"], ["-sh", "--", "-h"],
            ["-ah", "-d", "1", "./"], ["--null", "-sc", "a", "b"], ["-a", "-d0", "a/file-1"],
        ]
        fallback = [
            ["-h", "dirlink"], ["-sh", "中文 目录/", "broken"], ["-sh", "dirlink/file-1"],
            ["--version"], ["--help"], ["-b", "a"], ["--apparent-size", "a"],
            ["-sh", "/dev/null"], ["-h", "missing"], ["-sd1"], ["-sa"], ["-d-1"],
            ["--exclude=*.c", "a"], ["-s", "dirlink/"], ["-sh", "a", "/dev/null"],
            ["-s", "a/../b"], ["--max-depth="], ["--not-a-real-option"], ["-L", "dirlink"],
        ]
        failures = sum(compare(base, args) for args in cases)
        failures += sum(compare(base, args, False) for args in fallback)
        # A directory can be stat-able on DrvFs but deny an actual open. Never
        # change the ACL for the test. Skip if this account can list it.
        denied = Path(*base.parts[:3]) / "System Volume Information"
        restricted = []
        if denied.is_dir():
            try:
                with os.scandir(denied):
                    pass
            except PermissionError:
                name = str(denied)
                restricted = [
                    ["-sh", name], ["-had1", name], ["-a0B1", name + "/"],
                    ["-sc", "a", name], ["-sc", name, "a"], ["-sc", name, name],
                ]
                failures += sum(compare(base, args, False) for args in restricted)
        print("Direct inaccessible target:", len(restricted), "comparisons")
        for override in [{"BLOCK_SIZE": "1"}, {"WSL_TURBO_DISABLE": "1"}]:
            failures += compare(base, ["-s", "a"], False, override)
        # An open writer may have grown a file since its last NTFS directory update.
        log = base / "open.log"
        log.write_bytes(b'x' * 4096)
        with log.open("ab", buffering=0) as writer:
            writer.write(b'x' * 16384)
            os.fsync(writer.fileno())
            failures += compare(base, ["-aB1", "-d1"])
        # The working directory and actual operands can belong to different OSes.
        with tempfile.TemporaryDirectory(dir="/tmp") as local:
            linux = Path(local)
            (linux / "sample").mkdir()
            (linux / "sample" / "file").write_bytes(b"example")
            (linux / "win-link").symlink_to(base / "a")
            linux_path, win_path = str(linux / "sample"), str(base / "a")
            routes = [
                (linux, ["-had1"], False),
                (linux, ["-sh", "sample"], False),
                (base, ["-sh", linux_path], False),
                (base, ["-sch", win_path, linux_path], False),
                (linux, ["-sch", "sample", win_path], False),
                (linux, ["-sh", win_path], True),
                (linux, ["-had1", win_path], True),
                (linux, ["-sh", "win-link/"], False),
                (base, ["-sh", str(linux / "win-link")], False),
            ]
            failures += sum(compare(cwd, args, native) for cwd, args, native in routes)
        print(len(cases) + len(fallback) + len(restricted) + 3 + len(routes),
              "comparisons,", failures, "failed")
        return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())

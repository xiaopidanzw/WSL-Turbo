"""Byte-for-byte checks against the user's WSL commands, including routing."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SHELL = str(ROOT / "shell/commands.bash")
WORK = ROOT / "work"
WORK.mkdir(exist_ok=True)
ENV = dict(os.environ, LANG="C.UTF-8", LC_ALL="C.UTF-8", WSL_TURBO_TRACE="1")
for key in ("WSL_TURBO_DISABLE", "BLOCK_SIZE", "DU_BLOCK_SIZE", "POSIXLY_CORRECT",
            "LS_BLOCK_SIZE", "BLOCKSIZE", "TIME_STYLE", "QUOTING_STYLE"):
    ENV.pop(key, None)


def check(cwd, command, args, native=True, extra=None):
    env = {**ENV, **(extra or {})}
    def invoke(prefix):
        r = subprocess.run([*prefix, command, *args], cwd=cwd, env=env, capture_output=True, timeout=30)
        return r.returncode, r.stdout, r.stderr
    expected = invoke([])
    actual = invoke(["bash", "--norc", "-c", 'source "$0" && "$@"', SHELL])
    marker = "NTFS" if native else "system " + command
    trace = b"" if env.get("WSL_TURBO_DISABLE") == "1" else f"wsl-turbo: {marker}\n".encode()
    if actual == (expected[0], expected[1], trace + expected[2]):
        return 0
    print("FAIL", command, args, "wanted", marker, extra, expected[0], actual[0])
    print("stderr:", expected[2][:200], actual[2][:280])
    if expected[1] != actual[1]:
        a, b = expected[1], actual[1]
        off = next((i for i, pair in enumerate(zip(a, b)) if pair[0] != pair[1]), min(len(a), len(b)))
        print(f"First difference at {off}:", a[max(0, off-35):off+100], b[max(0, off-35):off+100])
    return 1


def prepare(base):
    for name in ("alpha", "ZZ", "小 文件夹", ".hidden", "O'Brien", "bb/sub", "😀/nested", "empty"):
        (base / name).mkdir(parents=True)
    for name in [".invis", "a b", "t64", "dog", "文 字", "foo", "alpha/X", "foo.C", "Z",
                 "a2", "A", "aa", "bb/sub/x", "😀/nested/1.pdf", "小 文件夹/2.PDF", ".hidden/1.pdf"]:
        (base / name).write_bytes(b"123\n")
    for n in (0, 1000, 1024, 1025, 4097, 65536, 1048577):
        (base / f"data{n}").write_bytes(b'x' * n)
    os.link(base / "data4097", base / "hard")
    for name in ("Z", "a2", "A", "aa", "dog", "foo"):
        os.utime(base / name, (1640966400, 1640966400))
    os.symlink("alpha", base / "dirlink")
    os.symlink("not-present", base / "broken")
    os.symlink("..", base / "bb/cycle")


CASES = {
    "ls": ([
        ["-1F"], ["-lh"], ["-l"], ["-lah"], ["-lA"],
        ["--color=auto", "-alF"], ["-lahS"], ["-lSr"],
        ["-lFSr"], ["-1SF"], ["-lA", "empty"], ["-lSh", "./"],
        ["-la", "reserved"], ["-lah", "empty"],
        ["-lh", "./alpha/"], ["-al", "--", "小 文件夹"],
    ], [
        [], ["-1"], ["-a"], ["-A"], ["--color=never", "-a1"],
        ["-ld", "."], ["-lah", "data1000"], ["-R"], ["-ltr"], ["-lat"], ["--time-style=long-iso", "-l"],
        ["--version"], ["--help"], ["dirlink"], ["invalid"], ["bb", "alpha"],
    ]),
    "tree": ([
        [], ["-L", "1"], ["-aL2"], ["-d"], ["-dL1"], ["-i"], ["-fi"], ["-adfi"],
        ["--noreport", "-L", "2"], ["--dirsfirst"], ["--filesfirst"], ["-n", "empty"],
        ["-L1", "./alpha/"], ["-f", "./alpha/"], ["-d", "alpha"], ["-aI", ".hidden|bb"],
        ["--dirsfirst", "-dfL", "2"], ["-d", "bb"], ["-i", "reserved"],
        ["-dn", "--noreport", "-L", "2"], ["-an", "--filesfirst", "-I", ".hidden|bb", "-L2"],
        ["-fin", "./alpha/"], ["-n", "-I", "ZZ|bb|alpha", "-L", "1"],
    ], [
        ["-P", "*.pdf"], ["-I", "*.C"], ["-L", "0"], ["--help"], ["-l", "alpha"],
        ["dirlink"], ["missing"], ["alpha", "bb"], ["-J"], ["--du"], ["-F"],
    ]),
    "du": ([
        ["-had1"], ["-a0B1"], ["-scB1", "data4097", "hard"],
        ["-lcB1", "data4097", "hard"], ["-acB1", "alpha/X", "alpha"],
    ], [["-b"]]),
    "find": ([
        [], ["."], ["-maxdepth", "0"], ["-maxdepth", "1", "-type", "d"],
        ["-mindepth", "1", "-maxdepth", "2", "-print0"], ["-type", "l"],
        [".", "-name", "*.pdf"], ["-iname", "*.pdf"], ["./", "-name", "a*"],
        ["-type", "d", "-name", ".*"], ["-type", "f", "-a", "-path", "*/sub/*"],
        ["-type", "f", "-size", "+1M"], ["-size", "-2k"], ["-size", "0c"],
        ["-size", "1"], ["-size", "4096c"], ["-size", "1M", "-type", "f", "-print0"],
        ["-P", "bb", "-type", "f", "-print"], ["-mindepth", "2", "-maxdepth", "1"],
        ["小 文件夹", "-ipath", "*pdf"],
        ["-maxdepth", "1", "-type", "f", "-size", "+1024c", "-size", "-3k", "-print0"],
        ["-name", "data1025", "-size", "2k"], ["-name", "data1025", "-size", "513w"],
        ["-size", "3b", "-type", "f"], ["-size", "+0G", "-type", "f"],
        ["./alpha/", "-maxdepth", "0", "-name", "alpha"],
        ["-mindepth", "1", "-iname", "*.PdF", "-and", "-type", "f", "-print0"],
    ], [
        ["-name", "[A-Z]"], ["-printf", "%p\\n"], ["-type", "f", "-o", "-type", "d"],
        ["-maxdepth", "0", "-exec", "/usr/bin/true", "{}", ";"], ["-L", "alpha"],
        ["dirlink"], ["missing"], ["alpha", "bb"], ["-name"], ["-type", "unknown"],
    ]),
}


def main():
    count = failures = 0
    with tempfile.TemporaryDirectory(dir=WORK, prefix="test walk ") as tmp, \
         tempfile.TemporaryDirectory(dir="/tmp") as local:
        base = Path(tmp)
        prepare(base)
        linux = Path(local)
        (linux / "sample").write_bytes(b"x")
        special = base / "reserved"
        special.mkdir()
        for c in '\t\n\r"<>?*:|\\':
            (special / ("a" + c + "b")).touch()
        for command, (native, fallback) in CASES.items():
            jobs = [(base, args, True, {}) for args in native]
            jobs += [(base, args, False, {}) for args in fallback]
            jobs += [
                (linux, [], False, {}),
                (base, ["reserved/a\tb"], False, {}),
                (base, [local], False, {}),
                (base, [".", local], False, {}),
                (base, [], False, {"WSL_TURBO_DISABLE": "1"}),
                (linux, (["-lah"] if command == "ls" else []) + [str(base)], True, {}),
            ]
            bad = sum(check(cwd, command, args, route, env) for cwd, args, route, env in jobs)
            print(command, len(jobs), "comparisons,", bad, "failed", flush=True)
            count += len(jobs)
            failures += bad
    print(count, "total comparisons,", failures, "failed")
    raise SystemExit(int(bool(failures)))


if __name__ == "__main__":
    main()

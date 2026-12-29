"""Compare content searches with the installed Linux tools on isolated data."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SHELL = str(ROOT / "shell/commands.bash")
WORK = ROOT / "work"
ENV = dict(os.environ, LANG="C.UTF-8", LC_ALL="C.UTF-8", TERM="xterm-256color")
for key in ("WSL_TURBO_DISABLE", "WSL_TURBO_TRACE", "RIPGREP_CONFIG_PATH", "NO_COLOR",
            "GREP_OPTIONS", "GREP_COLOR", "GREP_COLORS", "POSIXLY_CORRECT", "BASH_ENV"):
    ENV.pop(key, None)


def invoke(cwd, args, turbo, extra, stdin, tty):
    env = {**ENV, **extra}
    if turbo:
        env["WSL_TURBO_TRACE"] = "1"
        args = ["bash", "--norc", "-c", 'source "$0" && "$@"', SHELL, *args]
    if tty:
        args = ["script", "-qec", shlex.join(args), "/dev/null"]
    p = subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True,
                       stdin=subprocess.DEVNULL if stdin is None else None, timeout=30)
    return p.returncode, p.stdout, p.stderr


def check(cwd, args, accelerated=True, extra=None, stdin=None, tty=False, unordered=False):
    extra = extra or {}
    rc, out, err = invoke(cwd, args, False, extra, stdin, tty)
    actual = invoke(cwd, args, True, extra, stdin, tty)
    mode = "NTFS" if accelerated else "system " + args[0]
    marker = b"" if extra.get("WSL_TURBO_DISABLE") else ("wsl-turbo: " + mode).encode()
    if marker:
        if tty:
            out = marker + b"\r\n" + out
        else:
            err = marker + b"\n" + err
    if unordered:
        assert not tty
        out = sorted(out.split(b"\n"))
        actual = actual[0], sorted(actual[1].split(b"\n")), actual[2]
    if "--json" in args:
        # The native summary contains two elapsed times, even for an empty tree.
        def stable(data):
            records = [json.loads(line) for line in data.splitlines()]
            for record in records:
                if record["type"] == "summary":
                    record["data"].pop("elapsed_total")
                    record["data"]["stats"].pop("elapsed")
            return records
        out = stable(out)
        actual = actual[0], stable(actual[1]), actual[2]
    if (rc, out, err) == actual:
        return 0
    print("FAIL", args, mode, extra, "tty" if tty else "", flush=True)
    for kind, want, got in zip(("status", "stdout", "stderr"), (rc, out, err), actual):
        if want != got:
            print(kind, "expected", repr(want)[:220], "got", repr(got)[:220], flush=True)
    return 1


def check_closed_pipe(cwd, args):
    # A real head process may exit after the writer has already finished.
    # Closing the read end first makes EPIPE deterministic, even for one line.
    def invoke(prefix):
        env = dict(ENV, WSL_TURBO_TRACE="1")
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as stream:
            p = subprocess.run([*prefix, *args], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=stream, stderr=subprocess.PIPE, timeout=30)
        return p.returncode, p.stderr

    # Use Bash for both to compare shell statuses (141, not -SIGPIPE).
    rc, err = invoke(["bash", "--norc", "-c", 'command "$@"; exit $?', SHELL])
    actual = invoke(["bash", "--norc", "-c", 'source "$0" && "$@"; exit $?', SHELL])
    if actual == (rc, b"wsl-turbo: NTFS\n" + err):
        return 0
    print("FAIL closed pipe", args, (rc, err), actual, flush=True)
    return 1


def prepare(base):
    for folder in ("text/子 目录", "text/.hidden", "binary", "empty", "reserved", "links"):
        (base / folder).mkdir(parents=True)
    data = "needle:1\r\nother row\n#NEEDLE again\n中文 needle 中文\nneedle".encode()
    for name in ("plain.txt", ".dot", "子 目录/a b.md", ".hidden/n.txt", "O'Brien.py"):
        (base / "text" / name).write_bytes(data)
    (base / "text/literal").write_bytes(b"-needle\nx.y*\nabc.12\n*.exe\n")
    (base / "binary/data").write_bytes(b"needle\x00binary\n")
    (base / "binary/text").write_bytes(data)
    (base / "binary/late").write_bytes(b"late-NUL\n" + b"x\n" * 40000 + b"\0")
    (base / "binary/partial").write_bytes(b"partial-NUL\n" + b"x\n" * 100000 + b"\0")
    (base / "binary/more").write_bytes(b"prefix\0needle\n")
    (base / "links/one").write_bytes(data)
    (base / "links/symlink").symlink_to("one")
    (base / "links/jump").symlink_to("../text")
    (base / "links/broken").symlink_to("missing")
    (base / "linked").symlink_to("text")
    for c in '\t\r\n"<>?*:|\\':
        (base / "reserved" / ("a" + c + "z")).write_bytes(b"needle \xef\x80\xaa\n")
    repo = base / "repo"
    for folder in (".git/info", "ignored", "src/generated", "src/deep"):
        (repo / folder).mkdir(parents=True)
    (repo / ".gitignore").write_text("ignored/\n*.tmp\n/parent.txt\n")
    (repo / ".git/info/exclude").write_text("exclude-me\n")
    (repo / "src/.ignore").write_text("generated/\n")
    (repo / "src/.rgignore").write_text("local.txt\n")
    for name in ("ignored/a", "root.txt", "parent.txt", "src/a.tmp", "src/plain.txt", "src/.dot",
                 "src/generated/x", "src/deep/note.md", "src/local.txt", "src/deep/exclude-me"):
        (repo / name).write_bytes(b"needle in repo\n")
    # Exercise real acceleration rather than the tiny-directory shortcut.
    for folder in ("text/子 目录", "binary", "links", "reserved", "repo/src"):
        for i in range(25):
            (base / folder / f"filler{i}").write_bytes(b"padding\n")
    (base / "small").mkdir()
    (base / "small/sample").write_bytes(data)
    with (base / "日志 large.txt").open("wb") as log:
        block = (b"x" * 127 + b"\n") * 8192
        log.write(data + b"\n")
        for _ in range(16):
            log.write(block)
        log.write(b"needle end\n")


def grep_cases(base, local):
    fast = [
        ["-r", "needle"], ["-rn", "needle", "."], ["-rin", "needle", "./"],
        ["-nIrF", "needle", "子 目录/"], ["-rF", "x.y*", "."], ["-rH", "中文", "."],
        ["-rlnZ", "needle", "."], ["-riw", "needle", "."], ["-rx", "needle", "."],
        ["-r", "--", "-needle", "."], ["-rne", "-needle", "."],
        ["--recursive", "--fixed-strings", "--line-number", "needle", "."],
        ["-rn", "--include=*.txt", "needle", "."],
        ["-r", "--exclude", "*.py", "--exclude-dir=.hidden", "needle", "."],
        ["-r", "NO_RESULT", "."], ["-r", "--color=always", "needle", "."],
        ["-rF", "*", "."], ["-rF", "*.exe", "."],
        ["--color=always", "-rlZ", "needle", "."], ["-rIn", "needle", "./子 目录/"],
    ]
    native = [
        ["needle", "plain.txt"], ["-r", "needle", "plain.txt"],
        ["-r", "needle", "missing"], ["-rn", "needle", "../text"],
        ["-R", "needle", "."], ["-rE", "n.e|中文", "."], ["-rn", "n.*le", "."],
        ["-r", "[", "."], ["-r", "needle", ".", str(local)],
        ["-r", "needle", str(local)], ["--version"], ["-r", "-f", "literal", "."],
        ["-rc", "needle", "."], ["-r", "-e", "needle", "-e", "中文", "."],
        ["-r", "-i", "中文", "."], ["-r", "needle\nother", "."],
        ["-r", "--exclude-dir=.", "needle", "."], ["-r", "--exclude-dir=text", "needle"],
    ]
    for args in fast:
        yield base / "text", ["grep", *args], {}
    for args in native:
        yield base / "text", ["grep", *args], dict(accelerated=False)
    for folder, opt, fast in (("binary", "-rn", True), ("binary", "-rnI", True),
                              ("binary", "-rl", True), ("empty", "-rn", False),
                              ("links", "-rn", True), ("reserved", "-rn", True),
                              ("linked", "-rn", False)):
        yield base, ["grep", opt, "needle", folder], dict(accelerated=fast)
    for opt in ("-rn", "-rIn", "-rlI"):
        yield base, ["grep", opt, "late-NUL", "binary"], {}
    for opt in ("-rn", "-rIn"):
        yield base, ["grep", opt, "partial-NUL", "binary"], dict(accelerated=False)
        yield base / "binary", ["grep", opt, "needle"], {}
    yield base / "binary", ["grep", "--color=auto", "-rn", "needle", "."], dict(tty=True)
    for flag in ("-rin", "-rl", "-rIn"):
        yield base / "text", ["grep", "--color=auto", flag, "needle", "."], dict(tty=True)
    yield local, ["grep", "-rn", "needle", str(base / "text")], {}
    yield local, ["grep", "-rn", "needle", "."], dict(accelerated=False)
    for extra in ({"WSL_TURBO_DISABLE": "1"}, {"LC_ALL": "C"}, {"GREP_COLORS": "ms=32"}):
        yield base / "text", ["grep", "-rn", "needle", "."], dict(accelerated=False, extra=extra)
    for args in (["needle"], ["-n", "needle"], ["-r", "needle", "-"]):
        yield base, ["grep", *args], dict(accelerated=False, stdin=b"needle pipe\nsecond\n")


def rg_cases(base, local):
    sort = ["--sort", "path"]
    fast = [
        ["needle"], ["-n", "needle", "."], ["-in", "needle", "./"],
        ["-nF", "x.y*", "."], ["-n", r"abc\.[0-9]+", "."], ["-n", "中文", "."],
        ["-w", "needle", "子 目录/"], ["-il0", "needle", "."], ["-x", "needle", "."],
        ["--hidden", "-n", "needle", "."], ["--no-ignore", "-n", "needle", "."],
        ["--no-heading", "-Hn", "needle", "."], ["--heading", "-n", "needle", "."],
        ["-0", "needle", "."], ["-c", "needle", "."], ["-S", "Needle", "."],
        ["-e", "needle", "."], ["--", "-needle", "."], ["-n", "ABSENT", "."],
        ["-g", "*.md", "needle", "."], ["-g!*.txt", "needle", "."],
        ["--glob=*.txt", "-n", "needle", "."], ["-tpy", "needle", "."],
        ["-T", "py", "needle", "."], ["--color=always", "-n", "needle", "."],
        ["--color", "always", "-l0", "needle", "."], ["--heading", "--color=always", "needle", "."],
    ]
    for args in fast:
        yield base / "text", ["rg", *sort, *args], {}
    for pattern in ("^", "$", ".*", "^.*", ".*$", "^.*$"):
        yield base / "text", ["rg", *sort, "-n", pattern, "."], dict(accelerated=False)
    for flags in ("-F", "-l", "-c", "-w", "-x"):
        yield base / "text", ["rg", *sort, flags, "^", "."], {}
    for folder in ("reserved", "binary"):
        yield base, ["rg", *sort, "-n", "needle", folder], {}
    for args in (["needle", "."], ["--hidden", "needle", "src"],
                 ["--no-ignore", "needle", "."], ["--hidden", "--no-ignore", "needle", "."]):
        yield base / "repo", ["rg", *sort, *args], {}
    yield base / "repo/src", ["rg", *sort, "needle"], {}
    (local / "git").mkdir()
    (local / "git/ignore").write_text("root.txt\n")
    yield base / "repo", ["rg", *sort, "needle", "."], dict(
        accelerated=False, extra={"XDG_CONFIG_HOME": str(local), "HOME": str(local)})
    yield base / "text", ["rg", "needle"], dict(unordered=True)
    yield base / "text", ["rg", "-n", "needle", "."], dict(unordered=True)
    for args in (["needle"], ["needle", "."], ["-0", "needle", "."], ["-N", "needle", "."],
                 ["--no-heading", "needle", "."], ["--color=never", "needle", "."],
                 ["-c", "needle", "."], ["-l", "needle", "."]):
        yield base / "text", ["rg", *sort, *args], dict(tty=True)
    yield local, ["rg", *sort, "needle", str(base / "text")], {}
    yield local, ["rg", "needle", "."], dict(accelerated=False)
    for args in (["needle", "text/plain.txt"], ["needle", "linked"], ["needle", "links"],
                 ["needle", "empty"], ["needle", str(local)], ["needle", str(local), "text"],
                 ["needle", "missing"], ["-L", "needle", "text"], ["-P", "needle", "text"],
                 ["-e", "needle", "-e", "NEEDLE", "text"], ["-n", "[", "text"],
                 ["--version"], ["-g", "*.md", "--files", "text"], ["--json", "needle", "empty"]):
        yield base, ["rg", *sort, *args], dict(accelerated=False)
    for extra in ({"WSL_TURBO_DISABLE": "1"}, {"RIPGREP_CONFIG_PATH": "/dev/null"},
                  {"NO_COLOR": "1"}):
        yield base / "text", ["rg", *sort, "needle", "."], dict(accelerated=False, extra=extra)
    for args in (["needle"], ["-n", "needle"], ["--color=never", "-n", "needle", "-"]):
        yield base, ["rg", *args], dict(accelerated=False, stdin=b"needle from pipe\n")
    yield base, ["rg", *sort, "-n", "needle", "text"], dict(stdin=b"needle ignored pipe\n")


def file_cases(base, local):
    for tool in ("grep", "rg"):
        filename = "日志 large.txt"
        for flags in ([], ["-n"], ["-Hn"], ["-l"], ["-F", "--color=always"],
                      ["-n", "--color=auto"], ["-n", "-H", "--color=auto"]):
            yield base, [tool, *flags, "needle", filename], dict(tty="--color=auto" in flags)
        yield local, [tool, "-n", "needle", str(base / filename)], {}
        yield base, [tool, "-n", "missing", filename], {}
        yield base, [tool, "-n", "needle", "small/sample"], dict(accelerated=False)
        yield base, [tool, "-rn" if tool == "grep" else "-n", "needle", "small"], dict(accelerated=False)
        # More than 16 MiB of matching text. Nothing from the abandoned
        # Windows scan may appear before the original Linux output.
        yield base, [tool, "-nF", "xxx", filename], dict(accelerated=False)


def main():
    WORK.mkdir(exist_ok=True)
    failures = 0
    with tempfile.TemporaryDirectory(dir=WORK, prefix="content test ") as temp, \
         tempfile.TemporaryDirectory(dir="/var/tmp") as local:
        base, linux = Path(temp), Path(local)
        prepare(base)
        (linux / "file").write_text("needle linux\n")
        for cases in (grep_cases, rg_cases, file_cases):
            count = bad = 0
            for cwd, args, opts in cases(base, linux):
                bad += check(cwd, args, **opts)
                count += 1
            failures += bad
            print(cases.__name__, count, "comparisons,", bad, "failed", flush=True)
        closed = [
            ["du", "-aB1"], ["find", ".", "-type", "f"], ["tree", "-n"], ["ls", "-lah"],
            ["grep", "-rnF", "needle", "."], ["rg", "-nF", "needle", "."],
            ["rg", "--sort", "path", "-l", "needle", "."], ["rg", "-c", "needle", "."],
            ["rg", "-n", "ABSENT", "."],
        ]
        bad = sum(check_closed_pipe(base / "text", args) for args in closed)
        failures += bad
        print("closed pipes", len(closed), "comparisons,", bad, "failed", flush=True)
    raise SystemExit(int(bool(failures)))


if __name__ == "__main__":
    main()

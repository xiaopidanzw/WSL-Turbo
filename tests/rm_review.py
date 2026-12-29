"""Stage a fresh WSL2/NTFS review copy and run one bounded rm test suite."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]
from rm_backups import require
from rm_scale import SUITES
from routing import Unsupported, windows_paths

TESTS = ("rm_backups.py", "rm_safety.py", "rm_native.py", "rm_interrupt.py",
         "rm_scale.py", "test_rm_scale.py", "rm_peer.cpp", "rm_regression.py",
         "transfer_support.py", "integration.py")
TOOLS = {"wsl-turbo-rm": "src/rm.cpp", "rm-peer": "tests/rm_peer.cpp",
         "wsl-turbo-transfer": "src/transfer.cpp", "wsl-turbo-du": "src/du.cpp",
         "wsl-turbo-walk": "src/walk.cpp"}


def preflight():
    require(os.geteuid() != 0 and sys.platform == "linux" and sys.version_info >= (3, 10),
            "use an ordinary WSL user and Linux Python 3.10+")
    windows_paths([str(ROOT)], default_modes=True)
    require(ROOT.name != "app" or not ROOT.parent.name.startswith("rm-review-"),
            "start the review from the original checkout")
    compiler = shutil.which("g++.exe")
    require(compiler and os.path.isabs(compiler) and compiler.startswith("/mnt/"),
            "put a trusted Windows MinGW-w64 g++.exe on the WSL PATH")
    require(shutil.disk_usage(ROOT).free > 128 << 20, "less than 128 MiB free")
    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    windows_paths([str(work)], default_modes=True)
    require(work.is_dir() and not work.is_mount(), "invalid project work directory")
    return compiler


def stage():
    run = ROOT / "work" / ("rm-review-" + secrets.token_hex(8))
    run.mkdir(mode=0o700)
    app = run / "app"
    app.mkdir()
    for name in ("bin", "src", "shell", "tests", "work"):
        (app / name).mkdir()
    files = [ROOT / "setup.py", ROOT / "tests/rm_review.py"]
    files.extend(ROOT / "tests" / name for name in TESTS)
    files.extend(ROOT / "shell" / name for name in ("commands.bash", "du.bash"))
    files.extend(p for p in (ROOT / "src").iterdir() if p.suffix in (".cpp", ".py", ".hpp"))
    hashes = {}
    for source in sorted(files):
        require(source.is_file() and source.resolve(strict=True) == source, "unexpected source link")
        name = source.relative_to(ROOT).as_posix()
        data = source.read_bytes()
        with (app / name).open("xb") as out:
            out.write(data)
        require((app / name).read_bytes() == data, "copy mismatch: " + name)
        hashes[name] = hashlib.sha256(data).hexdigest()
    with (run / "manifest.json").open("x") as out:
        json.dump(hashes, out, indent=2)
    with (app / ".rm-review").open("xb") as out:
        out.write(run.name.encode("ascii"))
    return app


def build(app, compiler, suite):
    targets = ["wsl-turbo-rm"]
    if suite == "safety":
        targets.append("rm-peer")
    if suite in ("regression", "integration"):
        targets.append("wsl-turbo-transfer")
    if suite == "integration":
        targets.extend(["wsl-turbo-du", "wsl-turbo-walk"])
    for target in targets:
        print("Building", target, flush=True)
        dest = "bin/" + target + ".exe"
        require(not os.path.lexists(app / dest), "unexpected build output already exists")
        args = [compiler, "-std=c++20", "-O3", "-Wall", "-Wextra", "-Wpedantic",
                "-municode", "-static", "-s", TOOLS[target], "-o", dest]
        if target in ("wsl-turbo-rm", "rm-peer", "wsl-turbo-transfer"):
            args.append("-lntdll")
        if target == "wsl-turbo-transfer":
            args.append("-lbcrypt")
        subprocess.run(args, cwd=app, check=True, timeout=300, stdin=subprocess.DEVNULL)
        require((app / dest).is_file() and os.access(app / dest, os.X_OK),
                "missing or non-executable build output")


def commands(suite, repeats):
    if suite == "safety":
        return [["rm_safety.py"], ["rm_native.py"]]
    if suite == "regression":
        return [["rm_regression.py"]]
    if suite == "integration":
        return [["integration.py", "--review"]]
    return [["test_rm_scale.py"], ["rm_scale.py", "--suite", suite, "--repeats", str(repeats)]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--suite", choices=("safety", "regression", "integration", *SUITES), default="safety")
    parser.add_argument("--repeats", type=int, choices=range(1, 6), help="scale suites only")
    args = parser.parse_args(argv)
    if args.repeats and args.suite not in SUITES:
        parser.error("--repeats requires a scale suite")
    compiler = preflight()
    app = stage()
    print("Review directory: work/" + app.parent.name, flush=True)
    start = time.monotonic()
    with (app.parent / "review.log").open("x", encoding="utf-8") as log:
        def note(line):
            print(line, file=log, flush=True)
            print(line, flush=True)

        current = "build"
        note("START " + args.suite)
        try:
            build(app, compiler, args.suite)
            env = dict(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", HOME=str(app / "work"),
                       WSL_INTEROP=os.environ["WSL_INTEROP"])
            for command in commands(args.suite, args.repeats or 1):
                current = command[0]
                note("RUN " + " ".join(command))
                cmd = [sys.executable, "-IBS", "tests/" + current, *command[1:]]
                with subprocess.Popen(cmd, cwd=app, env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, errors="replace") as child:
                    for line in child.stdout:
                        note(line.rstrip().replace(str(app), "<review>"))
                    require(child.wait() == 0, current + " failed")
        except (Exception, KeyboardInterrupt):
            note("FAIL " + current + " - retain the entire review directory")
            raise
        note(f"PASS {args.suite} {time.monotonic() - start:.2f}s")


if __name__ == "__main__":
    try:
        main()
    except Unsupported:
        sys.exit("Requires WSL interoperability and a local default /mnt/<drive> mount.")
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Review stopped: {error}")

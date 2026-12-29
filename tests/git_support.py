"""Isolated Git fixtures. Use Linux Git and local paths only."""
from contextlib import contextmanager
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SHELL = str(ROOT / "shell/commands.bash")
WORK = ROOT / "work"


def environment(home):
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith(("GIT_", "WSL_TURBO_")) and k not in ("BASH_ENV", "CDPATH")}
    return dict(clean, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"), TERM="xterm-256color",
                LC_ALL="C.UTF-8", LANG="C.UTF-8", GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat",
                GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                GIT_AUTHOR_EMAIL="test@localhost", GIT_COMMITTER_EMAIL="test@localhost")


def git(cwd, env, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=300).stdout


@contextmanager
def repository(count):
    WORK.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="turbo-git-") as local, \
         tempfile.TemporaryDirectory(dir=WORK, prefix="git test ") as windows:
        home = Path(local)
        env = environment(home)
        src = home / "seed"
        src.mkdir()
        git(src, env, "init", "-q", "-b", "main")
        for i in range(count):
            folder = src / f"group{i // 100:04}"
            if i % 100 == 0:
                folder.mkdir()
            (folder / f"file {i % 100:02}.txt").write_bytes(b"git sample\nsecond line\n")
        (src / ".gitignore").write_text("ignored/\n*.tmp\n")
        (src / "中文 空格.txt").write_text("tracked\n")
        git(src, env, "add", "--all")
        git(src, env, "commit", "-qm", "fixture")
        repo = Path(windows) / "repo 空格"
        git(home, env, "-c", "checkout.workers=8", "clone", "--quiet", "--local",
            "--no-hardlinks", str(src), str(repo))
        yield repo, src, env


def reference(repo, env):
    # Native status can remove the FSMN extension. Give the baseline its own
    # initially identical index so alternating measurements remain independent.
    index = repo / ".git" / "reference-index"
    shutil.copy2(repo / ".git" / "index", index)
    return dict(env, GIT_INDEX_FILE=str(index))


def query(cwd, env, args, turbo, tty=False):
    command = 'source "$0" || exit 99\n' + ('' if turbo else 'command ') + 'git "$@"'
    cmd = ["bash", "--noprofile", "--norc", "-c", command, SHELL, *args]
    if tty:
        cmd = ["script", "-qec", shlex.join(cmd), "/dev/null"]
    begin = time.monotonic()
    r = subprocess.run(cmd, cwd=cwd, env=dict(env, WSL_TURBO_TRACE="1"), capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=300)
    duration = time.monotonic() - begin
    out, err, events = r.stdout, r.stderr, []
    if turbo:
        data = out if tty else err
        while data.startswith(b"wsl-turbo: "):
            line, _, data = data.partition(b"\n")
            events.append(line[11:].rstrip(b"\r").decode())
        if tty:
            out = data
        else:
            err = data
    return duration, events, (r.returncode, out, err)

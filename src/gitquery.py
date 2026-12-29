"""Enable Git's native fsmonitor interface for selected queries on WSL NTFS."""
import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess

from routing import Unsupported, binary, require, selected, trace, windows_paths

# Below this size the cost of a second Python process and Win32 interop can
# outweigh the work saved. Use an index-size hint, not a Git index parser.
MIN_INDEX = 64 * 1024
HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gitmonitor.py")


def target(args):
    words = iter(args)
    directory = "."
    option = next(words, None)
    if option == "--no-pager":
        option = next(words, None)
    if option == "-C":
        directory = next(words, "")
        require(directory)
        option = next(words, None)
    rest = list(words)
    require(all(word.startswith("-") and word not in ("--", "--help", "-h") for word in rest))
    if option == "status":
        allowed = {"--short", "--long", "--branch", "--show-stash", "--porcelain",
                   "--porcelain=v1", "--porcelain=v2", "--untracked-files",
                   "--untracked-files=no", "--untracked-files=normal", "--untracked-files=all",
                   "-uno", "-unormal", "-uall", "--ignored", "--ignored=matching",
                   "--ignored=no", "--ignored=traditional", "--renames", "--no-renames",
                   "--ahead-behind", "--no-ahead-behind", "--no-column"}
        require(all(word in allowed or re.fullmatch(r"-[sbuz]+", word)
                    for word in rest))
    elif option == "diff":
        allowed = {"--name-status", "--name-only", "--summary", "--stat", "--shortstat",
                   "--numstat", "--quiet", "--exit-code", "--no-renames", "-p", "-s", "-z",
                   "--patch", "--no-patch", "--no-color", "--color", "--check"}
        require(all(word in allowed for word in rest))
    else:
        raise Unsupported
    return directory, option


def read(git, cwd, *args, missing=False):
    p = subprocess.run([git, "--no-optional-locks", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=5)
    if missing and p.returncode == 1 and not p.stdout and not p.stderr:
        return b""
    require(not p.returncode and not p.stderr)
    return p.stdout


def settings(git, root):
    # Inspect effective settings through Git so that user includes and
    # repository settings have exactly the same precedence as usual.
    records = read(git, root, "config", "--null", "--get-regexp",
                   r"^(core\.|extensions\.|feature\.|submodule\.|index\.)", missing=True)
    for record in records.split(b"\0"):
        key = record.partition(b"\n")[0].lower()
        require(key not in (b"core.fsmonitor", b"core.fsmonitorhookversion", b"core.worktree",
                            b"core.sparsecheckout", b"core.splitindex", b"core.ignorestat",
                            b"index.sparse")
                and not key.startswith((b"extensions.", b"submodule.")))
    return hashlib.sha256(records).hexdigest()


class GitQuery:
    def __init__(self, args):
        directory, self.operation = target(args)
        require(not any(k in os.environ for k in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_CONFIG",
            "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY",
            "GIT_PREFIX", "GIT_OPTIONAL_LOCKS", "WSL_TURBO_GIT_ROOT")))
        git = selected("git") or shutil.which("git")
        require(git and os.path.isabs(git) and not os.path.realpath(git).startswith("/mnt/"))
        windows_paths([directory], default_modes=True)
        try:
            lines = read(git, directory, "rev-parse", "--show-toplevel", "--absolute-git-dir").splitlines()
            require(len(lines) == 2)
            root, gitdir = map(os.fsdecode, lines)
            require(gitdir == root + "/.git" and root.startswith("/mnt/"))
            index = gitdir + "/index"
            info = os.lstat(index)
            require(stat.S_ISREG(info.st_mode) and info.st_size >= MIN_INDEX)
            require(not any(os.path.lexists(os.path.join(root, p)) for p in (
                ".gitmodules", ".git/index.lock", ".git/config.worktree", ".git/info/sparse-checkout")))
            windows_paths([root, gitdir, index], default_modes=True)
            version = re.match(rb"git version (\d+)\.(\d+)", read(git, directory, "--version"))
            require(version and tuple(map(int, version.groups())) >= (2, 35))
            self.config = settings(git, root)
        except subprocess.SubprocessError as exc:
            raise Unsupported from exc
        require(os.path.isfile(HOOK))
        binary("gitmeta")
        self.root, self.git, self.args = root, git, args

    def run(self):
        # One invocation only. Git controls the index, all comparisons, pager,
        # locale, exit codes, filters, ignore rules and error reporting.
        hook = "/usr/bin/python3 -IBS " + shlex.quote(HOOK)
        env = dict(os.environ, WSL_TURBO_GIT_ROOT=self.root, WSL_TURBO_GIT_SETTINGS=self.config,
                   WSL_TURBO_GIT_OPERATION=self.operation, WSL_TURBO_GIT_EXE=self.git)
        trace("git fsmonitor")
        os.execve(self.git, ["git", "-c", "core.fsmonitor=" + hook,
                             "-c", "core.fsmonitorHookVersion=2", *self.args], env)

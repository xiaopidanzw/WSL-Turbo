"""Compare the actual Bash route against Ubuntu Git in disposable repositories."""
import os
from pathlib import Path
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from git_support import git, query, reference, repository
from routing import binary, windows_paths


class Checks:
    count = 0

    def __init__(self, repo, src, env):
        self.repo, self.src, self.env = repo, src, env

    def compare(self, *args, state=None, cwd=None, route="git fsmonitor", extra=None, tty=False):
        cwd = cwd or self.repo
        env = dict(self.env, **(extra or {}))
        original = env if route != "git fsmonitor" else reference(self.repo, env)
        _, _, expected = query(cwd, original, args, False, tty)
        _, events, actual = query(cwd, env, args, True, tty)
        if expected != actual:
            raise AssertionError((args, events, [(rc, out[:140], err[:140])
                                                  for rc, out, err in (expected, actual)]))
        if not route:
            assert not events, (args, events)
        else:
            assert events and events[0] == route, (args, events, route)
        if state:
            assert any(e.startswith("git monitor " + state) for e in events), (args, events, state)
        self.count += 1
        return actual

    def check_limits(self):
        drive, (root,) = windows_paths([str(self.repo)], default_modes=True)
        # Initial fixture has 950 test files, ten groups and two top-level files.
        for budget in (1, 950, 962):
            p = subprocess.run([binary("gitmeta"), drive, root[0], str(budget)],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
            if budget < 962:
                assert (p.returncode, p.stdout, p.stderr) == (125, b"", b"")
            else:
                assert p.returncode == 0 and not p.stderr
                assert struct.unpack_from("<4sI", p.stdout) == (b"WGM2", len(p.stdout) - 8)

    def check_case_rename(self):
        # DrvFs may still resolve the original index name to the new spelling.
        # Reporting only the on-disk name can make Git miss the following edit.
        config = self.repo / ".git/config"
        before = config.read_bytes()
        tracked = self.repo / "group0001/file 00.txt"
        renamed = tracked.with_name("FILE 00.txt")
        temp = tracked.with_name("intermediate.tmp")
        original = tracked.read_bytes()
        for value in ("true", "false"):
            git(self.repo, self.env, "config", "--local", "core.ignoreCase", value)
            current = config.read_bytes()
            self.compare("status", "-s")
            tracked.rename(temp)
            temp.rename(renamed)
            self.compare("status", "-s", state="full")
            self.compare("status", "-s", state="hit")
            renamed.write_bytes(b"changed after case-only rename\n")
            _, data, _ = self.compare("diff", "--name-only", state="full")
            assert b"group0001/file 00.txt" in data
            self.compare("status", "-s")
            self.compare("status", "-s", state="hit")
            renamed.write_bytes(original)
            renamed.rename(temp)
            temp.rename(tracked)
            self.compare("status", "-s", state="full")
            assert config.read_bytes() == current
        config.write_bytes(before)

    def run(self):
        repo, src, env = self.repo, self.src, self.env
        self.check_limits()
        conf = (repo / ".git/config").read_bytes()
        head = git(repo, env, "rev-parse", "HEAD")
        stage = git(repo, env, "--no-optional-locks", "ls-files", "--stage", "-z")
        self.compare("diff", "--name-only", state="cold diff")
        self.compare("status", "-s", state="full")
        self.compare("status", "-sb", state="hit")
        self.compare("status", state="hit", tty=True)
        self.compare("--no-pager", "status", "--porcelain=v2", "--branch", "-z", state="hit")
        self.compare("-C", str(repo), "status", "--short", cwd=src, state="hit")
        folder = repo / "group0000"
        sample = folder / "file 00.txt"
        original = sample.read_bytes()
        before = sample.stat()
        sample.write_bytes(b"Z" + original[1:])
        _, data, _ = self.compare("status", "--short", state="recheck")
        assert b"file 00.txt" in data
        self.compare("diff", "--name-only", state="hit")
        self.compare("diff", "--stat", state="hit")
        self.compare("diff", "--name-status", "-z", state="hit")
        self.compare("diff", "--shortstat", state="hit")
        self.compare("diff", "--numstat", state="hit")
        self.compare("diff", state="hit", tty=True)
        assert self.compare("diff", "--exit-code")[0] == 1
        assert self.compare("diff", "--quiet")[0] == 1
        self.compare("status", "--porcelain", "-z", cwd=folder)
        self.compare("status", "--short", cwd=folder)
        sample.write_bytes(original)
        self.compare("status", "--short", state="recheck")
        # Restore mtime after a same-size edit. NTFS ChangeTime still changes.
        sample.write_bytes(b"Y" + original[1:])
        os.utime(sample, ns=(before.st_atime_ns, before.st_mtime_ns))
        _, data, _ = self.compare("status", "--short")
        assert b"file 00.txt" in data
        sample.write_bytes(original)
        self.compare("status", "--short")
        with sample.open("r+b", buffering=0) as writer:
            writer.write(b"growing log\n")
            os.fsync(writer.fileno())
            self.compare("status", "--short")
        sample.write_bytes(original)
        self.compare("status", "--short")
        replacement = repo / "replacement.tmp"
        replacement.write_bytes(b"R" + original[1:])
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(replacement, sample)
        self.compare("status", "--short")
        sample.write_bytes(original)
        self.compare("status", "--short")
        self.check_case_rename()
        (folder / "file 02.txt").unlink()
        self.compare("status", "--short", state="full")
        self.compare("diff", "--name-only", state="hit")
        (repo / "中文 空格.txt").rename(repo / "renamed.txt")
        self.compare("status", "--porcelain=v1", "-z", state="full")
        (folder / "新文件.txt").write_text("new\n")
        self.compare("status", "-uall", state="full")
        self.compare("status", "-uno", state="hit")
        (repo / "ignored").mkdir()
        (repo / "ignored/test").write_text("hidden\n")
        self.compare("status", "--ignored", "--short")
        (repo / ".gitignore").write_text("*.tmp\n")
        self.compare("status", "-sb", state="full")
        (repo / ".gitattributes").write_text("*.txt text eol=lf\n")
        self.compare("status", "--short", state="full")
        link = repo / "link"
        link.symlink_to("group0000")
        self.compare("status", "--short", state="fallback")
        link.unlink()
        self.compare("status", "--short", state="full")
        nested = repo / "group0000" / ".git"
        nested.mkdir()
        self.compare("status", "--short", state="fallback")
        nested.rmdir()
        upper = nested.with_name(".GIT")
        upper.mkdir()
        self.compare("status", "--short", state="fallback")
        upper.rmdir()
        self.compare("status", "--short", state="full")
        assert (repo / ".git/config").read_bytes() == conf
        assert git(repo, env, "rev-parse", "HEAD") == head
        assert git(repo, env, "--no-optional-locks", "ls-files", "--stage", "-z") == stage
        print(self.count, "worktree comparisons OK, config, HEAD and staged entries intact", flush=True)

        # Only the explicitly requested native add in this temporary repo is
        # permitted to change the staging area.
        _, events, result = query(repo, env, ["add", "--", "renamed.txt"], True)
        assert events == ["system git"] and result[0] == 0, (events, result)
        assert b"renamed.txt\0" in git(repo, env, "ls-files", "-z", "--", "renamed.txt")
        self.compare("status", "--short")
        self.compare("diff", "--cached", "--stat", route="system git")
        self.compare("diff", "--staged", route="system git")
        self.compare("ls-files", "--modified", route="system git")
        self.compare("log", "-1", "--oneline", route="system git")
        self.compare("rev-parse", "--show-toplevel", route="system git")
        self.compare("status", "--short", "--", "renamed.txt", route="system git")
        self.compare("status", "-s", extra={"WSL_TURBO_DISABLE": "1"}, route=None)
        self.compare("status", "-s", extra={"GIT_OPTIONAL_LOCKS": "0"}, route="system git")
        self.compare("status", "-s", extra={"GIT_INDEX_FILE": str(repo / ".git/index")},
                     route="system git")
        self.compare("status", "--short", cwd=src, route="system git")
        self.compare("-C", str(src), "status", "--short", route="system git")
        self.compare("status", cwd=src.parent, route="system git")
        git(repo, env, "config", "--local", "core.fsmonitor", "false")
        self.compare("status", "-s", route="system git")
        git(repo, env, "config", "--local", "--unset", "core.fsmonitor")
        self.compare("status", "-s")
        git(repo, env, "config", "--local", "core.untrackedCache", "true")
        self.compare("status", "--short")
        (repo / "cache-event.txt").write_text("new\n")
        self.compare("status", "--short")
        (repo / "cache-event.txt").unlink()
        self.compare("status", "--short")
        git(repo, env, "config", "--local", "--unset", "core.untrackedCache")
        # Turning off the plugin must not leave native Git trusting stale data.
        (folder / "file 07.txt").write_text("post-cache\n")
        _, _, result = query(repo, env, ["status", "-s"], False)
        assert result[0] == 0 and b"file 07.txt" in result[1]
        self.compare("status", "-s")
        print(self.count, "total comparisons OK, including Linux, bypass and custom monitor", flush=True)


if __name__ == "__main__":
    with repository(950) as fixture:
        Checks(*fixture).run()

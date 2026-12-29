"""WSL end of the staged directory copy. Paths never enter a shell."""
import os
import re
import stat
import subprocess
import sys

from routing import Unsupported, require, selected, trace


def directory(path, ino):
    info = os.lstat(path)
    require(stat.S_ISDIR(info.st_mode) and info.st_ino == ino)
    return info


def absent(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return
    raise FileExistsError(f"destination appeared during copy: {path!r}")


def relative(raw):
    path = raw.decode("utf-8")
    parts = path.split("/")
    require(len(raw) < 4096 and len(parts) < 128)
    require(not re.search(r'[\x00-\x1f\\:*?"<>|\uf000-\uf0ff]', path))
    require(all(p and not p.endswith((".", " ")) for p in parts))
    return path


def read_plan(line, stream):
    """Validate the bounded NUL-separated list before agreeing to any writes."""
    match = re.fullmatch(rb"WT6 PLAN (\d+) (\d+) (\d+) (\d+)\n", line)
    require(match)
    fast, native, count, size = map(int, match.groups())
    require(0 < size <= 96 * 1024 and count <= 1024 and fast + native < 32768)
    body = stream.read(size)
    require(len(body) == size and body.endswith(b"\0"))
    fields = body[:-1].split(b"\0")
    require(len(fields) % 2 == 1)
    require(re.fullmatch(rb"\.wsl-turbo-[0-9a-f]{32}\.partial", fields[0]))
    tasks, links = {}, {}
    for record, value in zip(fields[1::2], fields[2::2], strict=True):
        require(record and record[:1] in (b"d", b"f", b"l", b"s"))
        require(value.isdigit() and 0 < len(value) <= 20 and 0 < int(value) < 2**64)
        path = relative(record[1:])
        require(path not in tasks and path not in links)
        if record[:1] != b"s":  # s is a symlink covered by a directory task.
            tasks[path] = (record[:1], int(value))
        if record[:1] in (b"s", b"l"):
            links[path] = int(value)
    require(len(tasks) == count and (count or not native))
    for path in tasks.keys() | links.keys():
        parent = os.path.dirname(path)
        while parent and parent not in tasks:
            parent = os.path.dirname(parent)
        if path in tasks:
            require(not parent)
        else:
            require(parent and tasks[parent][0] == b"d")
    return fields[0].decode("ascii"), fast, native, tasks, links


class TreeExchange:
    def __init__(self, source, source_id, parent, parent_id, name):
        self.source, self.source_id = source, source_id
        self.parent, self.parent_id = parent, parent_id
        self.target = os.path.join(parent, name)
        self.stage = None
        self.stage_id = None
        self.links = {}

    def check_roots(self):
        directory(self.source, self.source_id)
        directory(self.parent, self.parent_id)
        absent(self.target)

    def check_tasks(self, tasks, links):
        # The helper holds the entire path chain open without FILE_SHARE_DELETE.
        # Match what the kernel actually sees before handing any task to cp.
        for path, (kind, ino) in tasks.items():
            src = os.path.join(self.source, path)
            info = os.lstat(src)
            require(info.st_ino == ino)
            require({b"d": stat.S_ISDIR, b"f": stat.S_ISREG, b"l": stat.S_ISLNK}[kind](info.st_mode))
        for path, ino in links.items():
            src = os.path.join(self.source, path)
            info = os.lstat(src)
            require(stat.S_ISLNK(info.st_mode) and info.st_ino == ino)
            self.links[path] = os.readlink(src)

    def run_native(self, mode, tasks):
        for path in tasks:
            absent(os.path.join(self.stage, path))
        # A single invocation preserves hard-link groups across separate
        # subtrees for -a. -P copies symlinks themselves, never their targets.
        cp = selected("cp") or "/usr/bin/cp"
        args = ["cp", "-a" if mode == "archive" else "-r",
                "-P", "--parents", "--update=none-fail", "-t", self.stage, "--", *tasks]
        result = subprocess.run(args, executable=cp, cwd=self.source)
        if result.returncode:
            raise OSError(f"GNU cp returned {result.returncode}")
        for path, target in self.links.items():
            require(os.readlink(os.path.join(self.stage, path)) == target)

    def run(self, proc, mode, line):
        """Once a plan is received no failure can be retried as a full copy."""
        try:
            name, fast, native, tasks, links = read_plan(line, proc.stdout)
            self.stage = os.path.join(self.parent, name)
            require(self.stage != self.target)
            self.check_roots()
            absent(self.stage)
            self.check_tasks(tasks, links)
            message = f"NTFS cp {mode}"
            if tasks:
                message += f" + GNU (groups={len(tasks)} fast={fast} native={native})"
            trace(message)
            pending = bool(tasks)
            commits = 0
            while True:
                proc.stdin.write(b"G")
                proc.stdin.flush()
                line = proc.stdout.readline(96)
                if line == b"WT5 CONTINUE\n":
                    require(not commits)
                    continue
                if line == b"WT5 DONE\n" and commits and proc.wait() == 0:
                    return 0
                phase = re.fullmatch(rb"WT6 (NATIVE|COMMIT) (\d+)\n", line)
                if not phase:
                    break
                self.check_roots()
                identity = int(phase[2])
                require(identity and self.stage_id in (None, identity))
                self.stage_id = identity
                directory(self.stage, identity)
                if phase[1] == b"NATIVE":
                    require(pending and not commits)
                    self.run_native(mode, tasks)
                    pending = False
                else:
                    # Only the non-replacing final directory rename can retry.
                    require(not pending and commits < 5)
                    commits += 1
            failure = re.fullmatch(rb"WT6 ERROR (\d+) ([a-z]+)\n", line)
            if failure:
                code = int(failure[1])
                reason = {5: "access denied", 32: "file in use", 33: "file locked",
                          80: "destination exists", 112: "disk full", 183: "destination exists",
                          1006: "path or file changed", 1223: "cancelled"}.get(code, "failed")
                raise OSError(f"{failure[2].decode()}: {reason} (Windows {code})")
            raise OSError("unexpected or interrupted helper response")
        except (Unsupported, OSError, ValueError, KeyboardInterrupt) as error:
            cancelled = isinstance(error, KeyboardInterrupt)
            reason = "cancelled" if cancelled else str(error) or "path or plan changed"
            # EOF cancels a helper before its next acknowledgement. Let it
            # release its handles before checking for a recoverable partial.
            try:
                proc.stdin.close()
                proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
            print(f"cp: WSL Turbo: {reason}, stopped without replaying copy", file=sys.stderr)
            if self.stage is not None and os.path.lexists(self.stage):
                print(f"cp: check partial directory {self.stage!r}", file=sys.stderr)
            return 130 if cancelled else 1

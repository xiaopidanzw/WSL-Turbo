"""WSL-side admission checks and commit handshake for cp / mv on NTFS."""
import os
import re
import resource
import shutil
import signal
import stat
import struct
import subprocess
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from routing import Unsupported, binary, require, selected, system, trace, windows_paths

# The installed shell can outlive an incomplete update. Resolve the controller
# before starting a worker, while a fallback is still guaranteed read-only.
try:
    from copytree import TreeExchange
except (ImportError, OSError):
    TreeExchange = None

MIN_BYTES = 16 << 20
MIN_BATCH = 64
MAX_BATCH = 8192
MAX_SCAN = 65536
READY, CONTINUE, DONE = b"WT5 READY\n", b"WT5 CONTINUE\n", b"WT5 DONE\n"
ARCHIVE = ("-a", "--archive")


def arguments(command, args):
    """Only plain cp, recursive cp, and batch mv. Let the utility parse the rest."""
    require(command in ("cp", "mv"))
    recursive = bool(command == "cp" and args and args[0] in ("-r", "-R", "--recursive", *ARCHIVE))
    operands = args[1:] if recursive else args
    if operands[:1] == ["--"]:
        operands = operands[1:]
    else:
        require(all(not arg.startswith("-") for arg in operands))
    require(2 <= len(operands) <= MAX_BATCH + 1 and all(operands))
    n = len(operands) - 1
    require(n >= MIN_BATCH or command == "cp")
    require(not recursive or n == 1)
    return recursive, operands[:-1], operands[-1]


def absolute(label):
    require(not label.startswith("//") and ".." not in label.split("/"))
    full = os.path.abspath(label)
    require(re.match(r"^/mnt/[a-z](/|$)", full) and len(full) < 4096)
    require(not re.search(r'[\x00-\x1f\\:*?"<>|\ud800-\udfff\uf000-\uf0ff]', full))
    require(all(not part.endswith((".", " ")) for part in full.split("/")))
    return full


def linux_ids(folder, names):
    if len(names) < MIN_BATCH:
        # A handful of large files can be expensive even without a big glob.
        # For short lists stat just those files, not every name in the parent.
        entries = [os.lstat(os.path.join(folder, name)) for name in names]
        require(all(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 for info in entries))
        require(sum(info.st_size for info in entries) >= MIN_BYTES)
        return [info.st_ino for info in entries]
    # On DrvFs readdir supplies both the file type and the 9P inode. A stat
    # per file here would lose most of the speedup for shell-expanded globs.
    pending = set(names)
    found = {}
    with os.scandir(folder) as entries:
        for i, entry in enumerate(entries):
            require(i < MAX_SCAN)
            if entry.name in pending:
                require(entry.is_file(follow_symlinks=False))
                found[entry.name] = entry.inode()
                pending.remove(entry.name)
                if not pending:
                    break
    require(not pending and len(found) == len(names))
    return [found[name] for name in names]


def batch_destinations(folder, names):
    existing = {name.casefold() for name in names}
    require(len(existing) == len(names))
    with os.scandir(folder) as entries:
        for i, entry in enumerate(entries):
            require(i < MAX_SCAN and entry.name.casefold() not in existing)


def current_mask():
    with open("/proc/self/status", encoding="utf-8", errors="replace") as status:
        for line in status:
            if line.startswith("Umask:"):
                return int(line.split()[1], 8)
    raise Unsupported


def check_tree_cp():
    require(TreeExchange is not None)
    # Older cp versions can accept --no-clobber but return success after
    # skipping a collision. Decline before a worker starts or writes anything.
    cp = selected("cp") or "/usr/bin/cp"
    try:
        help_text = subprocess.run(["cp", "--help"], executable=cp, capture_output=True,
                                   env={**os.environ, "LC_ALL": "C"}, timeout=3)
    except subprocess.TimeoutExpired:
        raise Unsupported from None
    require(help_text.returncode == 0 and b"--parents" in help_text.stdout
            and b"none-fail" in help_text.stdout)


def plan(command, args):
    recursive, sources, dest = arguments(command, args)
    archive = recursive and args[0] in ARCHIVE
    context = None
    require(os.geteuid() != 0 and "POSIXLY_CORRECT" not in os.environ)
    tool = selected(command) or shutil.which(command)
    require(tool and os.path.isabs(tool))
    require(os.path.realpath(tool) in ("/usr/bin/" + command, "/usr/bin/gnu" + command))
    if command == "cp":
        require(not (current_mask() & 0o200))
        require(resource.getrlimit(resource.RLIMIT_FSIZE)[0] == resource.RLIM_INFINITY)

    # Reject source/. and source/.. semantics before normalizing any names.
    require(all(src.rstrip("/").split("/")[-1] not in ("", ".", "..") for src in sources))
    paths = list(map(absolute, sources))
    target = absolute(dest)
    srcdir = os.path.dirname(paths[0])
    require(all(os.path.dirname(path) == srcdir for path in paths))
    names = [os.path.basename(path) for path in paths]
    batch = len(names) > 1
    try:
        current = os.lstat(target)
    except FileNotFoundError:
        # GNU cp -r dir new/ can create new, while new/. must already exist.
        require(not batch and dest.rstrip("/").split("/")[-1] not in ("", "."))
        current = None
        destdir, name = os.path.split(target)
        outputs = [name]
    else:
        require(stat.S_ISDIR(current.st_mode))
        destdir = target
        outputs = names

    drive, mapped = windows_paths([srcdir] + ([] if batch else paths), default_modes=True)
    out_drive, (destination,) = windows_paths([destdir], default_modes=True)
    require(command == "cp" or drive == out_drive)
    source = mapped[0]
    require(stat.S_ISDIR(source[2].st_mode) and stat.S_ISDIR(destination[2].st_mode))
    require(os.access(destdir, os.W_OK | os.X_OK))
    if archive:
        # Only the ordinary, metadata-less DrvFs mapping verified above.
        # Owners from a different uid/gid mapping need the original utility.
        require(all((st.st_uid, st.st_gid) == (os.geteuid(), os.getegid())
                    for st in (mapped[1][2], destination[2])))
    mode = "move" if command == "mv" else "copy"
    if batch:
        require(drive != out_drive or source[2].st_ino != destination[2].st_ino)
        require(all(not arg.endswith("/") for arg in sources))
        ids = linux_ids(srcdir, names)
        batch_destinations(destdir, outputs)
    else:
        info = mapped[1][2]
        if stat.S_ISDIR(info.st_mode):
            require(recursive and os.path.commonpath([destdir, paths[0]]) != paths[0])
            check_tree_cp()
            mode = "archive" if archive else "tree"
            context = (paths[0], info.st_ino, destdir, destination[2].st_ino, outputs[0])
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size >= MIN_BYTES)
            require(not sources[0].endswith("/") and info.st_mode & stat.S_IWUSR)
            require(current is not None or not dest.endswith("/"))
            if archive:
                mode = "archive-file"
        try:
            os.lstat(os.path.join(destdir, outputs[0]))
        except FileNotFoundError:
            pass
        else:
            raise Unsupported
        ids = [info.st_ino]

    # No arguments enter a shell or a Windows command line. Send UTF-8 names
    # as NUL-terminated fields, along with the IDs actually resolved in WSL.
    version = "WT6.0" if context or archive else "WT5.3"
    fields = [version, mode, drive, os.stat("/mnt/" + drive.lower()).st_ino,
              out_drive, os.stat("/mnt/" + out_drive.lower()).st_ino,
              source[0], destination[0],
              source[2].st_ino, destination[2].st_ino, len(names)]
    for name, output, ino in zip(names, outputs, ids, strict=True):
        fields.extend((name, output, ino))
    payload = b"".join(str(field).encode("utf-8") + b"\0" for field in fields)
    require(len(payload) <= 4 << 20)
    return mode, struct.pack("<I", len(payload)) + payload, context


def exchange(proc, command, mode, request, context=None):
    """Only an explicit, completed read-only skip permits a native retry."""
    proc.stdin.write(request)
    proc.stdin.flush()
    line = proc.stdout.readline(96)
    skipped = re.fullmatch(rb"WT5 SKIP (\d+) 0\n", line)
    if skipped and proc.wait() == 125 and not proc.stdout.read(1):
        return None
    if context is not None and TreeExchange is not None and line.startswith(b"WT6 PLAN "):
        return TreeExchange(*context).run(proc, mode, line)
    if line == READY and context is None:
        trace(f"NTFS {command} {mode}")
        while True:
            proc.stdin.write(b"G")
            proc.stdin.flush()
            line = proc.stdout.readline(96)
            if line != CONTINUE:
                break
        if line == DONE and proc.wait() == 0:
            return 0
    error = re.fullmatch(rb"WT5 ERROR (\d+) (\d+)\n", line)
    if error:
        code, count = (int(n) for n in error.groups())
        reason = {5: "access denied", 32: "file in use", 80: "destination exists",
                  112: "not enough disk space", 183: "destination exists",
                  995: "cancelled", 1006: "path identity changed",
                  1223: "cancelled"}.get(code, "transfer failed")
        print(f"{command}: WSL Turbo: {reason} (Windows {code}), "
              f"{count} entries completed, stopped without retry", file=sys.stderr)
    else:
        print(f"{command}: WSL Turbo: transfer interrupted, check destination before retrying",
              file=sys.stderr)
    return 1


def native(command, args):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    system(command, args)


def main(command, args):
    try:
        path = binary("transfer")
        route = plan(command, args)
        proc = subprocess.Popen([path, "--protocol-1"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE)
    except (Unsupported, OSError, ValueError):
        native(command, args)

    # Ctrl+C closes the continuation channel. Never rerun cp or mv when the
    # child could have already created or moved even one entry.
    try:
        with proc:
            result = exchange(proc, command, *route)
    except OSError as exc:
        print(f"{command}: WSL Turbo: {exc}, check destination before retrying", file=sys.stderr)
        return 1
    if result is None:
        # Windows may have spent time checking a large tree before declining.
        # Do not let a newly occupied destination turn the native fallback
        # into an overwrite, or move a replacement with the original name.
        try:
            unchanged = plan(command, args) == route
        except (Unsupported, OSError, ValueError):
            unchanged = False
        if not unchanged:
            print(f"{command}: WSL Turbo: source or destination changed during preflight, "
                  "stopped without retry", file=sys.stderr)
            return 1
        native(command, args)
    return result


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("cp", "mv"):
        sys.exit(2)
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except KeyboardInterrupt:
        sys.exit(130)

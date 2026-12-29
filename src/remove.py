"""Opt-in rm -rf of one NTFS directory. Never retry an uncertain deletion."""
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from routing import (Unsupported, binary, require, selected, standard_mount, system, trace,
                     windows_paths)

MIN_ENTRIES, MAX_ENTRIES, BATCH = 128, 32768, 32


def rm_program():
    """Use the program Bash selected for rm, or a PATH lookup when run directly."""
    return selected("rm") or shutil.which("rm")


def reserved_device(component):
    # Match ntpath.hpp::leafAllowed before framing a user-supplied path.
    # An invalid component received by the worker must still be a hard error.
    stem = component.partition(".")[0].rstrip(" ").upper()
    return (stem in ("CON", "NUL", "AUX", "PRN", "CONIN$", "CONOUT$") or
            (len(stem) == 4 and stem[:3] in ("COM", "LPT") and stem[3] in "0123456789¹²³"))


def operand(args):
    """Accept exactly force + recursive, an optional --, and one operand."""
    if args and args[0] in ("-rf", "-fr", "-Rf", "-fR"):
        rest = args[1:]
    else:
        force = ("-f", "--force")
        recursive = ("-r", "-R", "--recursive")
        require(len(args) >= 3 and ((args[0] in force and args[1] in recursive) or
                                   (args[0] in recursive and args[1] in force)))
        rest = args[2:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    else:
        require(rest and not rest[0].startswith("-"))
    require(len(rest) == 1 and rest[0])
    return rest[0]


def plan(label):
    require(os.geteuid() != 0 and "POSIXLY_CORRECT" not in os.environ)
    tool = rm_program()
    require(tool and os.path.isabs(tool))
    require(os.path.realpath(tool) in ("/usr/bin/rm", "/usr/bin/gnurm"))
    require(label and "//" not in label and ".." not in label.split("/"))
    name = label.rstrip("/").rsplit("/", 1)[-1]
    require(name not in ("", ".", ".."))
    full = os.path.abspath(label)
    require(re.fullmatch(r"/mnt/[a-z]/.+", full) and len(full.encode()) < 4096)
    require(not re.search(r'[\x00-\x1f\\:*?"<>|\uf000-\uf0ff]', full))
    require(all(not part.endswith((".", " ")) and not reserved_device(part)
                for part in full[7:].split("/")))
    # A Windows process has a different current directory and root. Do not
    # use it for the current WSL directory, an ancestor or this installation.
    for protected in (os.getcwd(), os.path.dirname(os.path.dirname(os.path.realpath(__file__)))):
        require(not (protected.casefold() + "/").startswith(full.casefold() + "/"))
    parent = os.path.dirname(full)
    drive, (root, folder, target) = windows_paths([full[:6], parent, label], default_modes=True)
    require(target[0] == full[7:] and os.path.basename(full) == name)
    require(not os.statvfs(parent).f_flag & os.ST_RDONLY)
    for path, info in ((parent, folder[2]), (full, target[2])):
        require(stat.S_ISDIR(info.st_mode) and not info.st_mode & stat.S_ISVTX)
        require((info.st_uid, info.st_gid) == (os.geteuid(), os.getegid()))
        require(os.access(path, os.W_OK | os.X_OK))
    require(os.access(full, os.R_OK))
    ino = target[2].st_ino
    require(ino not in (root[2].st_ino, folder[2].st_ino))
    fields = ("WR1", drive, root[2].st_ino, folder[0], folder[2].st_ino, name, ino)
    body = b"".join(str(field).encode("utf-8") + b"\0" for field in fields)
    # Recheck the mount itself, even if a remount reuses the same drive
    # letter, device and directory numbers.
    mount = standard_mount(drive.lower(), default_modes=True)
    info = target[2]
    return (struct.pack("<I", len(body)) + body, ino, mount, info.st_dev,
            info.st_ctime_ns, info.st_mtime_ns)


def failure(message):
    print(f"rm: WSL Turbo: {message}, stopped without retry", file=sys.stderr)
    return 1


def exchange(proc, label, request, inspect):
    payload, ino, *_ = request
    require(proc.stdin.write(payload) == len(payload))
    line = proc.stdout.readline(96)
    skip = re.fullmatch(rb"WR1 SKIP (5|32|50)\n", line)
    if skip:
        # Only a *completed* read-only refusal allows the original rm. Check
        # identity again in case the operand was replaced during the scan.
        proc.stdin.close()
        require(proc.stdout.read(1) == b"" and proc.wait() == 125)
        require(plan(label) == request)
        if inspect:
            print(f"system rm (Windows {int(skip[1])}, check only)")
            return 1
        return None
    ready = re.fullmatch(rb"WR1 (READY|CHECK) (\d+) (\d+)\n", line)
    if ready:
        require(ready[1] == (b"CHECK" if inspect else b"READY") and int(ready[2]) == ino)
        count = int(ready[3])
        require(MIN_ENTRIES <= count <= MAX_ENTRIES and plan(label) == request)
        if inspect:
            proc.stdin.close()
            require(proc.stdout.read(1) == b"" and proc.wait() == 0)
            print(f"NTFS rm tree (entries={count}, check only)")
            return 0
        trace(f"NTFS rm tree (entries={count})")
        for done in range(0, count, BATCH):
            require(proc.stdin.write(b"G") == 1)
            line = proc.stdout.readline(96)
            if done + BATCH >= count:
                if line == f"WR1 DONE {count}\n".encode():
                    proc.stdin.close()
                    require(proc.stdout.read(1) == b"" and proc.wait() == 0)
                    return 0
                break
            if line != f"WR1 CONTINUE {done + BATCH}\n".encode():
                break
    error = re.fullmatch(rb"WR1 ERROR (\d+) (\d+)\n", line)
    if error:
        return failure(f"Windows {int(error[1])}, {int(error[2])} entries removed")
    return failure("unexpected helper response, check the directory")


def native(args, program=None):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    # Never resolve rm through PATH again after Bash (or the caller) named
    # the program: a hash override must survive a clean fallback.
    if program and os.path.isabs(program):
        trace("system rm")
        return os.execv(program, ["rm", *args])
    system("rm", args)


def main(args, inspect=False):
    program = rm_program()
    try:
        if inspect:
            require(len(args) == 1)
            label = args[0]
        else:
            require(os.environ.get("WSL_TURBO_ENABLE_RM") == "1")
            require(os.environ.get("WSL_TURBO_DISABLE") != "1" and
                    os.environ.get("WSL_TURBO_DISABLE_TRANSFERS") != "1")
            label = operand(args)
        helper = binary("rm")
        request = plan(label)
        # Never queue a grant in Python's write buffer. Closing stdin on
        # Ctrl+C must not flush a pending 'G' and authorize another batch.
        proc = subprocess.Popen([helper, "--check-1" if inspect else "--remove-1"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    except (Unsupported, OSError, ValueError):
        if inspect:
            print("system rm (check only, unsupported or unavailable)")
            return 1
        return native(args, program)

    # After spawn, a broken channel, Ctrl+C or failed recheck is never an
    # invitation to run rm again. Closing stdin cancels the next batch.
    try:
        with proc:
            result = exchange(proc, label, request, inspect)
    except (Unsupported, OSError, ValueError):
        return failure("path changed or helper interrupted, check the directory")
    if result is None and not inspect:
        return native(args, program)
    return result


def cli(args):
    """Keep interruption and exit status handling identical for both entry modes."""
    if len(args) < 2 or args[0] not in ("rm", "--check"):
        return 2
    try:
        return main(args[1:], args[0] == "--check")
    except KeyboardInterrupt:
        print("rm: WSL Turbo: interrupted, check the directory before retrying", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))

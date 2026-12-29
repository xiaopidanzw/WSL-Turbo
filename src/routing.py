"""Route only verified Windows drive operands to read-only native scanners."""
import os
import re
import stat
import sys


class Unsupported(Exception):
    pass


def require(condition):
    if not condition:
        raise Unsupported


def standard_mount(drive, default_modes=False):
    # Only the WSL default DrvFs drive mapping, without nested bind mounts.
    root = "/mnt/" + drive
    mount_id = None
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as mounts:
        for line in mounts:
            before, after = line.split(" - ", 1)
            fields = before.split()
            where = fields[4]
            require(not where.startswith(root + "/"))
            if where == root:
                fs, source, opts = after.split()[:3]
                require(mount_id is None and fields[3] == "/" and fs == "9p"
                        and source == drive.upper() + r":\134" and "aname=drvfs" in opts)
                if default_modes:
                    require(not re.search(r"\b(metadata|[ufd]mask|noexec)\b", line))
                mount_id = fields[0]
    require(mount_id is not None)
    return mount_id


def mounted_entry(label, mount_id):
    # Check the kernel's resolution of the original operand, not just its
    # normalized spelling. O_PATH never opens file contents or blocks on FIFOs.
    fd = os.open(label, os.O_PATH | os.O_NOFOLLOW)
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
            require(any(line.partition(":")[2].strip() == mount_id
                        for line in info if line.startswith("mnt_id:")))
        entry = os.fstat(fd)
        require(stat.S_ISDIR(entry.st_mode) or stat.S_ISREG(entry.st_mode))
        return entry
    finally:
        os.close(fd)


def windows_paths(paths, default_modes=False):
    require(os.environ.get("WSL_INTEROP") and os.path.isfile("/proc/sys/fs/binfmt_misc/WSLInterop"))
    require(len(paths) <= 256)
    mapped, drive = [], None
    for label in paths:
        require(label and not any(ord(c) < 32 or c in '\\:*?"<>|' for c in label))
        require(".." not in label.split("/"))
        full = os.path.abspath(label)
        require(re.match(r"^/mnt/[a-z](/|$)", full))
        require(not drive or drive == full[5])
        if not drive:
            drive = full[5]
            mount_id = standard_mount(drive, default_modes)
        entry = mounted_entry(label, mount_id)
        require(os.path.realpath(full, strict=True) == full)
        mapped.append((full[7:], label, entry))
    require(sum(len(s.encode("utf-8")) + 3 for path, label, _ in mapped for s in (path, label)) < 28000)
    return drive.upper(), mapped


def binary(name):
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "bin", "wsl-turbo-" + name + ".exe")
    require(os.access(path, os.X_OK))
    return path


def trace(message):
    if os.environ.get("WSL_TURBO_TRACE") == "1":
        print("wsl-turbo: " + message, file=sys.stderr)


def selected(command):
    """Absolute program path chosen by Bash, if the router supplied one."""
    value = os.environ.get("WSL_TURBO_PROGRAM")
    if command == "rm":
        value = value or os.environ.get("WSL_TURBO_RM_PROGRAM")
    return value or None


def system(command, args, program=None):
    trace("system " + command)
    if program is None:
        program = selected(command)
    if program and os.path.isabs(program):
        return os.execv(program, [command, *args])
    return os.execvp(command, [command, *args])

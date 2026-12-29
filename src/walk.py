"""Read a bounded, length-prefixed stream of NTFS directory batches."""
import os
import stat
import struct
import subprocess
from contextlib import contextmanager

from routing import Unsupported, binary, require

DIRECTORY = 0x10
REPARSE = 0x400
READONLY = 1
MAX_DEPTH = 2**31 - 1
_HEADER = struct.Struct("<II")
_DETAIL = struct.Struct("<IIQQQIII")


class Entry:
    __slots__ = ("name", "attributes", "size", "mtime", "allocated", "links", "error", "access")

    def __init__(self, name, attrs, size=0, mtime=0, allocated=0, links=1, error=0, access=0):
        self.name = name
        self.attributes = attrs
        self.size = 4096 if attrs & DIRECTORY else size
        self.mtime = mtime * 100 - 11644473600000000000  # FILETIME to Unix ns
        self.allocated = allocated
        self.links = links
        self.error = error
        self.access = access

    @property
    def directory(self):
        return (self.attributes & (DIRECTORY | REPARSE)) == DIRECTORY

    @property
    def reparse(self):
        return bool(self.attributes & REPARSE)

    def mode(self):
        # Use Linux stat for unusual ACLs and NTFS special cases. Only derive
        # the two common DrvFs modes from the Windows effective access mask.
        access = self.access & 0x27  # read, write, append/create-subdirectory, execute
        if self.error or self.reparse or access not in (0x21, 0x27) or self.attributes & READONLY:
            return None
        kind = stat.S_IFDIR if self.directory else stat.S_IFREG
        return kind | (0o777 if access == 0x27 else 0o555)


class Reader:
    def __init__(self, pipe, details):
        self.pipe = pipe
        self.record = _DETAIL if details else _HEADER

    def read(self, n):
        data = self.pipe.read(n)
        if len(data) != n:
            raise OSError("incomplete directory stream")
        return data

    def directory(self):
        err, length = _HEADER.unpack(self.read(_HEADER.size))
        data = self.read(length)
        entries = []
        pos = 0
        while pos < length:
            if pos + self.record.size > length:
                raise OSError("incomplete directory record")
            fields = self.record.unpack_from(data, pos)
            pos += self.record.size
            end = pos + fields[0]
            if end > length:
                raise OSError("invalid directory record")
            name = data[pos:end].decode("utf-8")
            entries.append(Entry(name, *fields[1:]))
            pos = end
        return err, entries


@contextmanager
def stream(drive, operand, depth, flags="", skip=()):
    rel, _, info = operand
    require(stat.S_ISDIR(info.st_mode))
    args = [binary("walk"), drive, rel, str(depth), "-" + flags, *skip]
    require(sum(len(a.encode()) + 3 for a in args) < 30000)
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=65536)
    except OSError as e:
        raise Unsupported from e
    with proc:
        try:
            # Only decline the invocation before the first output, never after
            # emitting partial paths that another process might consume.
            require(proc.stdout.read(4) == b"WT03")
            yield Reader(proc.stdout, "s" in flags or "p" in flags)
            if proc.stdout.read(1) or proc.wait() != 0:
                raise OSError("unexpected end of native traversal")
        finally:
            proc.stdout.close()


def join(parent, name):
    return parent + name if parent.endswith("/") else parent + "/" + name


def error_text(code):
    return {5: "Permission denied", 2: "No such file or directory",
            3: "No such file or directory"}.get(code, f"Windows error {code}")


def supported_locale():
    lang = os.environ.get("LC_ALL") or os.environ.get("LANG", "C")
    return lang.lower().replace("-", "") in ("c.utf8", "c", "posix")

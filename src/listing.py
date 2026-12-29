"""Common uutils ls formats on a standard WSL 9P drive."""
import grp
import os
import pwd
import stat
import sys
import time
from functools import lru_cache

from display import colors, link_info, paint, style
from routing import require, trace, windows_paths
from walk import join, stream, supported_locale


@lru_cache(maxsize=256)
def identity(uid, gid):
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = str(uid)
    try:
        group = grp.getgrgid(gid).gr_name
    except KeyError:
        group = str(gid)
    return user, group


def human(n):
    if n < 1024:
        return str(n)
    scale = (n.bit_length() - 1) // 10
    unit = 1 << (10 * scale)
    tenth = (10 * n + unit - 1) // unit
    value = f"{tenth//10}.{tenth%10}" if tenth < 100 else str((n + unit - 1) // unit)
    return value + " KMGTPE"[scale]


def quoted(name):
    # Defer names requiring shell-escape sequences to the original ls.
    require(name.isprintable())
    if not name.startswith(("#", "~")) and not any(c in name for c in " '\"!$&()*;<>?\\\x60|{}["):
        return name
    if "'" not in name:
        return "'" + name + "'"
    require(not any(c in name for c in '"$\x60\\'))
    return '"' + name + '"'


def stamp(ns, now):
    seconds = ns // 1_000_000_000
    fmt = "%b %e %H:%M" if now - 15778476 <= seconds <= now else "%b %e  %Y"
    return time.strftime(fmt, time.localtime(seconds))


class Row:
    def __init__(self, name, mode, size, mtime, count, allocated, uid, gid):
        self.name, self.mode, self.size = name, mode, size
        self.mtime, self.count, self.allocated = mtime, str(count), allocated
        self.user, self.group = identity(uid, gid)
        self.target, self.target_mode = None, 0

    @classmethod
    def local(cls, path, name):
        info = os.lstat(path)
        result = cls(name, info.st_mode, info.st_size, info.st_mtime_ns, info.st_nlink,
                     info.st_blocks * 512, info.st_uid, info.st_gid)
        if stat.S_ISLNK(info.st_mode):
            result.target, result.target_mode = link_info(path)
            require(result.target is not None)
        return result

    @classmethod
    def native(cls, parent, e, root):
        mode = e.mode()
        if mode is None:
            return cls.local(join(parent, e.name), e.name)
        return cls(e.name, mode, e.size, e.mtime, e.links, e.allocated, root.st_uid, root.st_gid)


class Listing:
    def __init__(self, args):
        require(supported_locale() and not any(k in os.environ for k in (
            "TIME_STYLE", "QUOTING_STYLE", "LS_BLOCK_SIZE", "BLOCK_SIZE", "BLOCKSIZE", "POSIXLY_CORRECT")))
        self.tty = sys.stdout.isatty()
        self.color = False
        paths, self.flags = [], set()
        args = iter(args)
        for word in args:
            if word == "--":
                paths.extend(args)
                break
            if word in ("--color=auto", "--color=never"):
                self.color = self.tty and word.endswith("auto")
            elif word.startswith("-"):
                # uutils' time sort has a version-specific tie order. Keep -t native.
                require(len(word) > 1 and set(word[1:]) <= set("aAlh1FSr"))
                self.flags.update(word[1:])
            else:
                paths.append(word)
        self.long = "l" in self.flags
        # Let the original program handle column width and recursive listings.
        require(not self.tty or self.long or "1" in self.flags)
        require(len(paths) <= 1 and not {"a", "A"} <= self.flags)
        self.root = paths[0] if paths else "."
        self.drive, (self.operand,) = windows_paths([self.root], default_modes=True)
        self.palette = colors() if self.color else {}

    def title(self, row, pad, first):
        mode = row.mode
        key = style(mode)
        if row.target is not None:
            key = "ln" if row.target_mode or "or" not in self.palette else "or"
        padding = " " if pad and row.shown == row.name else ""
        prefix = "\033[0m" if first and self.color else ""
        text = padding + prefix + paint(row.shown, self.palette, key)
        if self.long and row.target is not None:
            target = quoted(row.target) if self.tty else row.target
            mode = row.target_mode
            text += " -> " + paint(target, self.palette, style(mode) if mode else "or")
        if "F" in self.flags:
            if stat.S_ISDIR(mode):
                text += "/"
            elif stat.S_ISLNK(mode):
                text += "@"
            elif stat.S_ISREG(mode) and mode & 0o111:
                text += "*"
        return text

    def render(self, rows):
        if "S" in self.flags:
            key = lambda r: (-r.size, r.name)
        else:
            key = lambda r: r.name
        rows.sort(key=key)
        if "r" in self.flags:
            rows.reverse()
        pretty = "h" in self.flags
        for r in rows:
            r.shown = quoted(r.name) if self.tty else r.name
            r.amount = human(r.size) if pretty else str(r.size)
        pad = self.long and any(r.shown != r.name for r in rows)
        output = []
        if self.long:
            allocated = sum(r.allocated for r in rows)
            output.append("total " + (human(allocated) if pretty else str((allocated + 1023) // 1024)))
            count, user, group, amount = [max((len(getattr(r, k)) for r in rows), default=0)
                                          for k in ("count", "user", "group", "amount")]
        now = time.time()
        for i, row in enumerate(rows):
            line = self.title(row, pad, not i)
            if self.long:
                line = (f"{stat.filemode(row.mode)} {row.count:>{count}} {row.user:<{user}} "
                        f"{row.group:<{group}} {row.amount:>{amount}} {stamp(row.mtime, now)} " + line)
            output.append(line)
        return output

    def run(self):
        flags = "p" if self.long or self.palette or set("SF") & self.flags else ""
        if not set("aA") & self.flags:
            flags += "h"
        with stream(self.drive, self.operand, 1, flags) as reader:
            err, entries = reader.directory()
            require(not err)
            rows = []
            try:
                if "a" in self.flags:
                    rows.extend(Row.local(join(self.root, n), n) for n in (".", ".."))
                for e in entries:
                    if "p" in flags:
                        rows.append(Row.native(self.root, e, self.operand[2]))
                    else:
                        rows.append(Row(e.name, 0, 0, 0, 0, 0, 0, 0))
                lines = self.render(rows)
            except (OSError, OverflowError, ValueError):
                require(False)
        trace("NTFS")
        for line in lines:
            print(line)
        return 0

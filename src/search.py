"""Positive, read-only predicates for GNU find. Everything else stays on Linux."""
import fnmatch
import os
import re
import stat
import sys

from routing import require, trace, windows_paths
from walk import MAX_DEPTH, error_text, join, stream, supported_locale


def matcher(pattern, insensitive=False):
    # GNU character classes, ranges, escapes and locale collation belong to find.
    require(not any(c in pattern for c in "[\\") and "\n" not in pattern)
    if insensitive:
        pattern = pattern.lower()
    match = re.compile(fnmatch.translate(pattern)).match
    return (lambda s: match(s.lower())) if insensitive else match


def size_match(value):
    parsed = re.fullmatch(r"([+-]?)([0-9]{1,16})([bcwkMG]?)", value)
    require(parsed)
    sign, number, suffix = parsed.groups()
    n = int(number)
    unit = {"": 512, "b": 512, "c": 1, "w": 2, "k": 1024, "M": 1024**2, "G": 1024**3}[suffix]
    if sign == "+":
        return lambda size: size > n * unit
    if sign == "-":
        return lambda size: n > 0 and size <= (n - 1) * unit
    return lambda size: (size + unit - 1) // unit == n


class Search:
    def __init__(self, args):
        require(supported_locale() and "POSIXLY_CORRECT" not in os.environ)
        self.minimum, self.maximum = 0, MAX_DEPTH
        self.names, self.paths, self.sizes, self.types = [], [], [], []
        self.nul = False
        self.failed = False
        args = list(args)
        if args[:1] == ["-P"]:
            args.pop(0)
        self.root = "."
        if args and not args[0].startswith("-") and args[0] not in ("!", "(", ")"):
            self.root = args.pop(0)
        seen_depth = set()
        predicates = iter(args)
        can_and = False
        for op in predicates:
            if op in ("-a", "-and"):
                require(can_and)
                can_and = False
                continue
            can_and = True
            if op in ("-print", "-print0"):
                require(next(predicates, None) is None)
                self.nul = op == "-print0"
                break
            value = next(predicates, None)
            require(value is not None)
            if op in ("-maxdepth", "-mindepth"):
                require(op not in seen_depth and re.fullmatch("[0-9]{1,8}", value))
                seen_depth.add(op)
                if op == "-maxdepth":
                    self.maximum = int(value)
                else:
                    self.minimum = int(value)
            elif op in ("-name", "-iname", "-path", "-ipath"):
                match = matcher(value, op.startswith("-i"))
                if op.endswith("name"):
                    require("/" not in value)
                    self.names.append(match)
                else:
                    self.paths.append(match)
            elif op == "-type":
                require(value in ("f", "d", "l"))
                self.types.append(value)
            elif op == "-size":
                self.sizes.append(size_match(value))
            else:
                require(False)
        require(not args or can_and)
        self.drive, (self.operand,) = windows_paths([self.root])
        self.terminal = sys.stdout.isatty() and not self.nul

    def visit(self, path, name, kind, size):
        if self.types and not all(kind == t for t in self.types):
            return
        if self.names and not all(match(name) for match in self.names):
            return
        if self.paths and not all(match(path) for match in self.paths):
            return
        if self.sizes and not all(match(size) for match in self.sizes):
            return
        if self.terminal and not path.isprintable():
            path = "".join(c if c.isprintable() else "?" for c in path)
        sys.stdout.write(path + ("\0" if self.nul else "\n"))

    def error(self, path, reason):
        self.failed = True
        quote = ("'", "'") if os.environ.get("LC_ALL", os.environ.get("LANG")) == "C" else ("‘", "’")
        print(f"find: {quote[0]}{path}{quote[1]}: {reason}", file=sys.stderr)

    def children(self, reader, parent):
        err, entries = reader.directory()
        if err:
            self.error(parent, error_text(err))
        return iter(entries)

    def run(self):
        with stream(self.drive, self.operand, self.maximum, "s" if self.sizes else "") as reader:
            trace("NTFS")
            root = self.root
            if not self.minimum:
                self.visit(root, os.path.basename(root.rstrip("/")), "d", self.operand[2].st_size)
            stack = [(root, self.children(reader, root))] if self.maximum else []
            while stack:
                parent, children = stack[-1]
                item = next(children, None)
                if item is None:
                    stack.pop()
                    continue
                path = join(parent, item.name)
                if len(stack) >= self.minimum:
                    kind, size = ("d" if item.directory else "f"), item.size
                    if item.reparse and (self.types or self.sizes):
                        try:
                            info = os.lstat(path)
                            kind = "l" if stat.S_ISLNK(info.st_mode) else "d" if stat.S_ISDIR(info.st_mode) else "f"
                            size = info.st_size
                        except OSError as e:
                            self.error(path, e.strerror)
                            continue
                    if item.error:
                        self.error(path, error_text(item.error))
                    else:
                        self.visit(path, item.name, kind, size)
                if item.directory and len(stack) < self.maximum:
                    stack.append((path, self.children(reader, path)))
        return int(self.failed)

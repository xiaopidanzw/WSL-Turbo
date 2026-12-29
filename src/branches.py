"""Render tree's common read-only display options using preorder directory batches."""
import os
import re
import stat
import sys

from display import colors, link_info, paint, style
from routing import require, trace, windows_paths
from walk import MAX_DEPTH, join, stream, supported_locale


def escape(text):
    if text.isprintable():
        return text
    return "".join(c if c.isprintable() else "\\%03o" % ord(c) for c in text)


class Tree:
    def __init__(self, args):
        require(supported_locale() and not os.environ.get("TREE_CHARSET"))
        self.flags = set()
        self.limit = MAX_DEPTH
        self.skip = []
        self.order = None
        paths = []
        args = iter(args)
        for word in args:
            if word == "--":
                paths.extend(args)
                break
            if word in ("--dirsfirst", "--filesfirst"):
                require(self.order is None)
                self.order = word
            elif word == "--noreport":
                self.flags.add(word)
            elif word.startswith("-"):
                require(len(word) > 1)
                letters = word[1:]
                while letters:
                    ch, letters = letters[0], letters[1:]
                    if ch in "adfin":
                        self.flags.add(ch)
                    elif ch == "L":
                        n, letters = letters or next(args, ""), ""
                        require(self.limit == MAX_DEPTH and re.fullmatch("[1-9][0-9]{0,7}", n))
                        self.limit = int(n)
                    elif ch == "I":
                        pattern, letters = letters or next(args, ""), ""
                        require(not self.skip)
                        self.skip = pattern.split("|")
                        require(all(p and not any(c in p for c in "*?[]/\\") for p in self.skip))
                    else:
                        require(False)
            else:
                paths.append(word)
        require(len(paths) <= 1)
        self.root = paths[0] if paths else "."
        self.palette = colors(tree=True) if "n" not in self.flags and sys.stdout.isatty() else {}
        self.drive, (self.operand,) = windows_paths([self.root], default_modes=bool(self.palette))
        self.dirs = self.files = 0

    def children(self, reader, parent):
        err, entries = reader.directory()
        shown = []
        for item in entries:
            target, mode = None, 0
            directory = item.directory
            if item.reparse:
                target, mode = link_info(join(parent, item.name))
                directory = stat.S_ISDIR(mode)
            if directory or "d" not in self.flags:
                shown.append((item, target, mode, directory))
        shown.sort(key=lambda row: row[0].name)
        if self.order:
            shown.sort(key=lambda row: row[3], reverse=self.order == "--dirsfirst")
        return err, shown

    def report(self):
        if "--noreport" in self.flags:
            return
        text = f"{self.dirs} " + ("directory" if self.dirs == 1 else "directories")
        if "d" not in self.flags:
            text += f", {self.files} " + ("file" if self.files == 1 else "files")
        print("\n" + text)

    def run(self):
        flags = "t" if "a" in self.flags else "th"
        if self.palette:
            flags += "p"
        failed = False
        with stream(self.drive, self.operand, self.limit, flags, self.skip) as reader:
            root = self.root.rstrip("/") if "f" in self.flags else self.root
            err, rows = self.children(reader, root)
            require(not err)
            trace("NTFS")
            print(paint(escape(root), self.palette, style(self.operand[2].st_mode)))
            self.dirs = int(bool(rows))
            # Keep only ancestors and their remaining siblings, not the whole tree.
            stack = [(root, "", iter(enumerate(rows)), len(rows))]
            while stack:
                parent, prefix, siblings, count = stack[-1]
                row = next(siblings, None)
                if row is None:
                    stack.pop()
                    continue
                index, (item, target, mode, directory) = row
                path = join(parent, item.name)
                last = index == count - 1
                branch = "" if "i" in self.flags else prefix + ("└── " if last else "├── ")
                name = escape(path if "f" in self.flags else item.name)
                if directory:
                    self.dirs += 1
                else:
                    self.files += 1
                if target is not None:
                    key = "ln" if mode else "or"
                    text = (paint(name, self.palette, key) + " -> " +
                            paint(escape(target), self.palette, style(mode) if mode else "mi"))
                elif self.palette:
                    mode = item.mode()
                    if mode is None:
                        try:
                            mode = os.lstat(path).st_mode
                        except OSError:
                            mode = 0
                    text = paint(name, self.palette, style(mode))
                else:
                    text = name
                if item.directory and len(stack) < self.limit:
                    err, children = self.children(reader, path)
                    if err:
                        text += "  [error opening dir]"
                        failed = True
                    if children:
                        pad = "" if "i" in self.flags else prefix + ("    " if last else "│\u00a0\u00a0 ")
                        stack.append((path, pad, iter(enumerate(children)), len(children)))
                print(branch + text)
        self.report()
        return 2 if failed else 0

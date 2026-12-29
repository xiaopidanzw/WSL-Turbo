"""Safe handoff of recursive text searches to local Windows programs."""
from fnmatch import fnmatchcase
from itertools import islice
import os
import re
import select
import signal
import stat
import subprocess
import sys

from routing import Unsupported, binary, require, selected, trace, windows_paths
from walk import stream

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
LIMIT = 16 * 1024 * 1024
MIN_BYTES = 16 * 1024 * 1024
RECHECK_BATCH = 16
RECHECK_WORKERS = 6
PATH_BUDGET = 26000
# See linuxName in ntfs.hpp. Apply only to the filename part of the record.
DRVFS = {0xf000 + i: i for i in (*range(1, 32), *map(ord, '"*:<>?\\|'))}
WINDOWS_NAME = {v: k for k, v in DRVFS.items()}


def worth_scanning(label, info):
    """Avoid launching Windows tools for tiny trees. Bound this check on
    large trees and defer all per-file stat calls until the tree looks small."""
    if stat.S_ISREG(info.st_mode):
        return info.st_size >= MIN_BYTES
    stack, files, folders = [label], [], 1
    while stack:
        with os.scandir(stack.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    folders += 1
                    if folders > 6:
                        return True
                    stack.append(entry.path)
                else:
                    files.append(entry)
                    if len(files) > 24:
                        return True
    size = 0
    for entry in files:
        size += entry.stat(follow_symlinks=False).st_size
        if size >= MIN_BYTES:
            return True
    return False


class ResultTooLarge(Unsupported):
    pass


def capture(argv, cwd=None, pattern=None, stderr_only=False, executable=None):
    """Stage a single expected output channel. Fall back before the first
    visible byte on any unexpected output, status or excessive result size."""
    require(sum(len(s.encode()) + 3 for s in argv) < 28000)
    if pattern is not None:
        require(len(pattern) < 4096)
    stdin = subprocess.DEVNULL if pattern is None else subprocess.PIPE
    with subprocess.Popen(argv, executable=executable, cwd=cwd, stdin=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0) as proc:
        data = bytearray()
        pipes = [proc.stdout, proc.stderr]
        expected = proc.stderr if stderr_only else proc.stdout
        try:
            if pattern is not None:
                # One bounded write, below Linux PIPE_BUF. Never let MSYS
                # expand the user's pattern as a Windows filename wildcard.
                require(proc.stdin.write(pattern + b"\n") == len(pattern) + 1)
                proc.stdin.close()
            while pipes:
                for pipe in select.select(pipes, [], [])[0]:
                    piece = os.read(pipe.fileno(), 65536)
                    if not piece:
                        pipes.remove(pipe)
                    else:
                        require(pipe is expected)
                        if len(data) + len(piece) > LIMIT:
                            raise ResultTooLarge
                        data.extend(piece)
            require(proc.wait() in (0, 1))
            require(bool(data) == (proc.returncode == 0))
            return data
        finally:
            if proc.poll() is None:
                proc.kill()


def parse(args, flags, switches, valued):
    """Only accept exact spellings. Never pass arbitrary CLI options through."""
    options, operands = [], []
    it = iter(args)
    for arg in it:
        if arg == "--":
            operands.extend(it)
            break
        if arg.startswith("--"):
            key, eq, value = arg.partition("=")
            if key in switches and not eq:
                options.append((switches[key], None))
            else:
                require(key in valued)
                options.append((valued[key], value if eq else next(it, None)))
                require(options[-1][1])
        elif arg.startswith("-") and arg != "-":
            for index, letter in enumerate(arg[1:], 2):
                if "-" + letter in valued:
                    value = arg[index:] or next(it, None)
                    require(value)
                    options.append((valued["-" + letter], value))
                    break
                require(letter in flags)
                options.append((letter, None))
        else:
            operands.append(arg)
    patterns = [value for key, value in options if key == "e"]
    if not patterns and operands:
        patterns.append(operands.pop(0))
    require(len(patterns) == 1 and len(operands) <= 1)
    pattern = patterns[0]
    require(pattern and len(pattern) <= 4096 and not any(ord(c) < 32 for c in pattern))
    return options, pattern, operands


COMMON = {
    "--line-number": "n", "--ignore-case": "i", "--fixed-strings": "F",
    "--files-with-matches": "l", "--with-filename": "H",
    "--word-regexp": "w", "--line-regexp": "x",
}


class TextSearch:
    path_start = path_end = b""
    diagnostics = b""
    separator = b":"
    heading = False

    def prepare(self, operands, color, flags, recursive=True):
        require(not os.environ.get("POSIXLY_CORRECT"))
        require(color in ("auto", "always", "never"))
        self.color = color == "always" or (color == "auto" and os.isatty(1)
                                           and os.environ.get("TERM") != "dumb")
        label = operands[0] if operands else "."
        require(label != "-" and "//" not in label)
        self.drive, (self.operand,) = windows_paths([label], default_modes=True)
        rel, _, info = self.operand
        self.single = stat.S_ISREG(info.st_mode)
        require(self.single or recursive)
        self.show_name = not self.single or "H" in flags or "l" in flags
        # Normal Win32 paths may resolve trailing periods/spaces and DOS names
        # differently. Keep those and links on the Linux side.
        require(not any(s.endswith((" ", ".")) or
                        re.match(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)", s)
                        for s in rel.split("/")))
        require(not any(ord(c) < 32 or c in '\\:*?"<>|' for c in rel))
        self.root = self.drive + ":/" + rel
        self.source = (self.root.rstrip("/") + "/").encode()
        self.prefix = (label.rstrip("/") + "/").encode() if operands else b""
        # Avoid reading a redirected output file as search input.
        if stat.S_ISREG(os.fstat(1).st_mode):
            dest = os.readlink("/proc/self/fd/1")
            base = os.path.abspath(label).rstrip("/") + "/"
            require(not dest.casefold().startswith(base.casefold()) and
                    not os.path.samestat(info, os.fstat(1)))
        require(worth_scanning(label, info))

    def path(self, raw):
        if self.single:
            require(raw == self.root.encode())
            return self.operand[1].encode()
        require(raw.startswith(self.source))
        name = raw[len(self.source):]
        require(name and b"\\" not in name and b"/../" not in b"/" + name + b"/")
        if b"\xef" in name:
            name = name.decode().translate(DRVFS).encode()
        return self.prefix + name

    def render(self, data, skip=()):
        # Both programs emit a NUL immediately after each filename. Never split
        # a path on ':' or a newline, and never rewrite bytes in matching text.
        out = bytearray()
        pos = 0
        previous = None
        while pos < len(data):
            cut = data.find(b"\0", pos)
            require(cut > pos and data.startswith(self.path_start, pos))
            end = cut - len(self.path_end)
            require(end > pos and data.startswith(self.path_end, end))
            raw = bytes(data[pos + len(self.path_start):end])
            pos = cut + 1
            if not self.list_only:
                end = data.find(b"\n", pos)
                require(end >= pos)
            if raw in skip:
                if not self.list_only:
                    pos = end + 1
                continue
            path = self.path(raw)
            if self.show_name and (self.list_only or not self.heading or path != previous):
                if self.heading and not self.list_only and previous is not None:
                    out.extend(b"\n")
                out.extend(self.path_start + path + self.path_end)
                out.extend(b"\0" if self.null else b"\n" if self.list_only or self.heading
                           else self.separator)
            previous = path
            if not self.list_only:
                out.extend(data[pos:end+1])
                pos = end + 1
            require(len(out) <= LIMIT)
        return out

    def run(self):
        try:
            # Depth zero checks that this drive is local, fixed and NTFS.
            root = "/mnt/" + self.drive.lower()
            with stream(self.drive, ("", root, os.stat(root)), 0):
                pass
            result = self.results()
        except (OSError, UnicodeError) as exc:
            raise Unsupported from exc
        trace("NTFS")
        if self.diagnostics:
            sys.stderr.buffer.write(self.diagnostics)
            sys.stderr.buffer.flush()
        self.write_result(result)
        return 0 if result or self.diagnostics else 1

    def write_result(self, result):
        sys.stdout.buffer.write(result)
        sys.stdout.buffer.flush()

    def results(self):
        return self.render(self.search())


class Grep(TextSearch):
    def __init__(self, args):
        # In GNU grep the optional color value requires an equals sign.
        require("--color" not in args and "--colour" not in args)
        options, self.pattern, operands = parse(
            args, "rniIHFlwxZ", {**COMMON, "--recursive": "r", "--null": "Z"},
            {"--color": "color", "--colour": "color", "-e": "e", "--regexp": "e",
             "--include": "--include", "--exclude": "--exclude", "--exclude-dir": "--exclude-dir"})
        flags = {key for key, value in options if value is None}
        require("r" in flags or operands)
        # Different GNU versions and locale tables. Restrict the Windows
        # matcher to literals and keep regular expressions on Ubuntu.
        require("F" in flags or not any(c in r".\^$*[]" for c in self.pattern))
        require("i" not in flags or self.pattern.isascii())
        require(not any(ord(c) > 0xffff for c in self.pattern))
        lang = os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE") or os.environ.get("LANG", "")
        require(lang.lower().replace("-", "") == "c.utf8")
        require(not any(os.environ.get(k) for k in
                        ("GREP_OPTIONS", "GREP_COLORS", "GREP_COLOR", "NO_COLOR")))
        color = "never"
        self.filters = []
        for key, value in options:
            if key == "color":
                color = value
            elif key.startswith("--"):
                require(re.fullmatch(r"[\w.*? -]+", value))
                self.filters.append(key + "=" + value)
        self.prepare(operands, color, flags, recursive="r" in flags)
        require(not self.single or not self.filters)
        # The original starting directory can be "." or implicit while
        # the backend always receives an absolute Windows directory name.
        for key, value in options:
            if key == "--exclude-dir":
                require(not any(fnmatchcase(s, value) for s in
                                (".", os.path.basename(self.root), self.operand[1].rstrip("/"))))
        self.list_only = "l" in flags
        self.null = "Z" in flags
        self.ignore_binary = "I" in flags
        self.check_binary = not self.list_only or self.ignore_binary
        self.candidates = {}
        self.flags = "-aUHFZ" + "".join(sorted(flags & set("rnilwx")))
        self.native_flags = "-F" + ("H" if self.show_name else "")
        self.native_flags += "".join(sorted(flags & set("niIlwxZ")))
        if self.color:
            self.path_start, self.path_end = b"\033[35m\033[K", b"\033[m\033[K"
            self.separator = b"\033[36m\033[K:\033[m\033[K"
        with open(os.path.join(BIN, "grep.path"), encoding="utf-8") as f:
            win = f.read(4096).strip()
        require(re.fullmatch(r"(?i)[a-z]:\\.+\\grep\.exe", win))
        self.exe = "/mnt/" + win[0].lower() + win[2:].replace("\\", "/")
        require(os.access(self.exe, os.X_OK))

    def path(self, raw):
        label = super().path(raw)
        if self.check_binary:
            self.candidates[raw] = label
        return label

    def results(self):
        # -U preserves CRLF. Use text mode for candidate matches because GNU
        # grep versions disagree on how early a NUL makes a file binary.
        cwd = os.path.dirname(self.exe)
        data = capture([self.exe, self.flags, "--color=" + ("always" if self.color else "never"),
                        *self.filters, "-f", "-", "--", self.root], cwd, self.pattern.encode())
        result = self.render(data)
        if self.candidates:
            binary_names, review = self.find_binary(cwd)
            if review:
                self.recheck_binary(review)
            if binary_names:
                result = self.render(data, skip=binary_names)
            # Invalid UTF-8 can trigger GNU grep's binary diagnostic too.
            result.decode("utf-8")
        return result

    @staticmethod
    def first_nul_lines(data):
        """Parse path NUL offset ':' line LF for the first NUL hit per file.
        A filename may contain either a newline or a colon."""
        pos = 0
        while pos < len(data):
            cut = data.find(b"\0", pos)
            require(cut > pos)
            name = bytes(data[pos:cut])
            end = data.find(b"\n", cut + 1)
            require(end > cut)
            colon = data.find(b":", cut + 1, end)
            require(colon > cut and data[cut+1:colon].isdigit())
            nul = data.find(b"\0", colon + 1, end)
            require(nul >= 0)
            # Only short-circuit -I for a NUL near the start of the very
            # first line. Later NULs may leave printable matches on Linux.
            early = data[cut+1:colon] == b"0" and nul - colon - 1 < 512
            yield name, early
            pos = end + 1

    def find_binary(self, cwd):
        found, early = set(), set()

        def check(batch):
            args = ["-f", "-", "--", *batch]
            if self.ignore_binary:
                # -b reports the line's starting byte, -m1 limits output
                # to one matching line per file. No filename heuristics.
                try:
                    data = capture([self.exe, "-aUHFZbm1", *args], cwd, b"\0")
                except ResultTooLarge:
                    # A very long binary record can exceed the staging budget.
                    # Retry just this batch with the old names-only probe.
                    pass
                else:
                    for raw, skip in self.first_nul_lines(data):
                        found.add(raw)
                        if skip:
                            early.add(raw)
                    return
            data = capture([self.exe, "-aUFlZ", *args], cwd, b"\0")
            if data:
                require(data.endswith(b"\0"))
                found.update(bytes(data[:-1]).split(b"\0"))

        paths, size = [], 0
        for raw in self.candidates:
            # MSYS decodes most DrvFs escapes on output. Re-encode reserved
            # filename characters before using the name as a Windows operand.
            name = raw.decode()
            name = name[:3] + name[3:].translate(WINDOWS_NAME)
            cost = len(name.encode()) + 3
            if paths and size + cost > PATH_BUDGET:
                check(paths)
                paths, size = [], 0
            paths.append(name)
            size += cost
        if paths:
            check(paths)
        require(found <= self.candidates.keys())
        return found, found - early

    def binary_batches(self, found):
        # Bound the operand count and encoded size per invocation. The
        # routing checks account for both physical and displayed names.
        labels, size = [], 0
        for raw, label in self.candidates.items():
            if raw not in found:
                continue
            require(label != b"-")
            cost = len(raw) + len(label) + 6
            if labels and (len(labels) >= RECHECK_BATCH or size + cost > PATH_BUDGET):
                yield labels
                labels, size = [], 0
            labels.append(os.fsdecode(label))
            size += cost
        if labels:
            yield labels

    def recheck_binary(self, found):
        # Keep Linux diagnostics in scan order, private until every batch
        # succeeds. If a late NUL also yields text, capture declines the scan.
        program = selected("grep")
        args = ["grep", self.native_flags, "--", self.pattern]

        def check(batch):
            drive, mapped = windows_paths(batch, default_modes=True)
            require(drive == self.drive and all(stat.S_ISREG(s.st_mode) for _, _, s in mapped))
            if program:
                return capture([*args, *batch], stderr_only=True, executable=program)
            return capture([*args, *batch], stderr_only=True)

        batches = self.binary_batches(found)
        window = list(islice(batches, RECHECK_WORKERS))
        if len(window) == 1:
            self.diagnostics = check(window[0])
            return
        # Overlap DrvFs I/O, but never queue the entire directory. map
        # yields results in input order even if later checks finish first.
        from concurrent.futures import ThreadPoolExecutor
        diagnostics = bytearray()
        with ThreadPoolExecutor(max_workers=RECHECK_WORKERS) as pool:
            while window:
                for messages in pool.map(check, window):
                    require(len(diagnostics) + len(messages) <= LIMIT)
                    diagnostics.extend(messages)
                window = list(islice(batches, RECHECK_WORKERS))
        self.diagnostics = diagnostics


class Ripgrep(TextSearch):
    def __init__(self, args):
        require(not os.environ.get("RIPGREP_CONFIG_PATH") and "NO_COLOR" not in os.environ)
        options, self.pattern, operands = parse(
            args, "nNiSsFHl0wxc",
            {**COMMON, "--no-line-number": "N", "--smart-case": "S", "--case-sensitive": "s",
             "--count": "c", "--null": "0", "--heading": "heading", "--no-heading": "no-heading",
             "--hidden": "--hidden", "--no-ignore": "--no-ignore", "--no-config": "no-config"},
            {"--color": "color", "-e": "e", "--regexp": "e", "-g": "--glob", "--glob": "--glob",
             "-t": "--type", "--type": "--type", "-T": "--type-not", "--type-not": "--type-not",
             "--sort": "--sort"})
        if not operands and not os.isatty(0):
            # rg consumes piped/redirected stdin without a path, but treats
            # /dev/null as absent. Never run a directory search in its place.
            require(os.path.samestat(os.fstat(0), os.stat("/dev/null")))
        self.operands = operands
        self.filters = []
        self.match = []
        self.ordered = False
        self.heading = number = os.isatty(1)
        color = "auto"
        flags = {key for key, value in options if value is None}
        require(not {"l", "c"} <= flags)
        # These regexes print every line. Stream them with Linux rg from the
        # start instead of filling the staging buffer and repeating the search.
        if not flags.intersection({"F", "w", "x", "l", "c"}):
            require(self.pattern not in {"^", "$", ".*", "^.*", ".*$", "^.*$"})
        self.list_only = "l" in flags
        self.null = "0" in flags
        for key, value in options:
            if key.startswith("--"):
                if key == "--sort":
                    require(value == "path")
                    self.ordered = True
                if value is not None:
                    require(not value.startswith("-") and all(ord(c) >= 32 for c in value))
                self.filters.append(key if value is None else key + "=" + value)
            elif key in ("heading", "no-heading"):
                self.heading = key == "heading"
            elif key in ("n", "N"):
                number = key == "n"
            elif key == "color":
                color = value
            elif key not in ("0", "H", "no-config", "e"):
                self.match.append("-" + key)
        if "c" in flags:
            self.heading = False
        self.prepare(operands, color, flags)
        self.exe = binary("rg")
        self.match += ["-n" if number else "-N", "--color=" + ("always" if self.color else "never")]
        if self.color:
            self.match += ["--colors=path:fg:magenta"]
            self.path_start, self.path_end = b"\033[0m\033[35m", b"\033[0m"

    def write_result(self, result):
        # rg treats a closed reader as success after a match. Use unbuffered
        # writes so Python cannot flush the broken pipe again during shutdown.
        previous = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
        try:
            data = memoryview(result)
            while data:
                data = data[os.write(sys.stdout.fileno(), data):]
        except BrokenPipeError:
            pass
        finally:
            signal.signal(signal.SIGPIPE, previous)

    def search(self):
        # Ask the user's Linux rg for the authoritative list. A global ignore,
        # hidden attribute or different glob implementation can change the set.
        # Compare names before asking Windows to read any matching file contents.
        common = ["--no-config", "--null", *self.filters]
        windows = [self.exe, *common, "--no-ignore-global", "--path-separator=/"]
        cwd = os.path.dirname(self.exe)
        if not self.single:
            self.verify_files(common, windows, cwd)
        return capture([*windows, "--no-heading", "-H", *self.match, "--", self.pattern, self.root], cwd)

    def verify_files(self, common, windows, cwd):
        linux = capture(["rg", *common, "--files", "--", *self.operands],
                        executable=selected("rg"))
        files = capture([*windows, "--files", "--", self.root], cwd)
        require(linux.count(0) == files.count(0) <= 200000)
        require(linux.endswith(b"\0") and files.endswith(b"\0"))
        names = [self.path(bytes(s)) for s in files[:-1].split(b"\0")]
        expected = bytes(linux[:-1]).split(b"\0")
        if self.ordered:
            require(names == expected)
        self.allowed = set(expected)
        require(len(self.allowed) == len(names) and self.allowed == set(names))

    def path(self, raw):
        name = super().path(raw)
        if hasattr(self, "allowed"):
            require(name in self.allowed)
        return name

"""Conservative Linux launcher. Unsupported invocations run the original du."""
import os
import re
import stat
import subprocess
import sys

# Python -I omits the script directory. Import only from this installation.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from routing import Unsupported, binary, require, system, trace, windows_paths


LONG = {
    "--all": "a", "--human-readable": "h", "--summarize": "s",
    "--count-links": "l", "--null": "0", "--total": "c",
    "--no-dereference": "P", "--max-depth": "d", "--block-size": "B",
}


def options(args):
    flags, paths = set(), []
    unit, depth = None, None
    args = iter(args)
    for word in args:
        if word == "--":
            paths.extend(args)
            break
        if not word.startswith("-") or word == "-":
            paths.append(word)
            continue
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            require(name in LONG and (not eq or (LONG[name] in "dB" and value)))
            letters = LONG[name] + value
        else:
            letters = word[1:]
        while letters:
            ch, letters = letters[0], letters[1:]
            if ch in "acs0lP":
                flags.add(ch)
            elif ch == "d":
                number, letters = letters or next(args, ""), ""
                require(depth is None and re.fullmatch("[0-9]{1,8}", number))
                depth = int(number)
            elif ch in "hkmB":
                require(unit is None)
                if ch == "B":
                    size, letters = letters or next(args, ""), ""
                    require(re.fullmatch("[1-9][0-9]{0,12}", size))
                    unit = int(size)
                else:
                    unit = {"h": 0, "k": 1024, "m": 1048576}[ch]
            else:
                raise Unsupported
    if "s" in flags:
        require("a" not in flags and depth is None)
        depth = 0
    return (str(unit if unit is not None else 1024),
            str(depth if depth is not None else 2**31), "-" + "".join(sorted(flags)),
            paths or ["."])


def invocation(args):
    require(not any(k in os.environ for k in (
        "DU_BLOCK_SIZE", "BLOCK_SIZE", "BLOCKSIZE", "POSIXLY_CORRECT")))
    unit, depth, flags, paths = options(args)
    drive, operands = windows_paths(paths)
    cmd = [binary("du"), drive, unit, depth, flags]
    for rel, label, entry in operands:
        if stat.S_ISDIR(entry.st_mode):
            # O_PATH can succeed where listing the directory is denied. Check
            # only explicit roots before any output, including multi-root du.
            # The native tool then handles inaccessible roots and totals.
            fd = os.open(label, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            os.close(fd)
            kind = "dir"
        else:
            kind = str(entry.st_blocks * 512)
        cmd.extend([rel, label, kind])
    return cmd


def main():
    try:
        cmd = invocation(sys.argv[1:])
        trace("NTFS")
        status = subprocess.call(cmd)
        if status != 125:
            return status if status >= 0 else 128 - status
    except (Unsupported, OSError, UnicodeError):
        pass
    except KeyboardInterrupt:
        return 130
    system("du", sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())

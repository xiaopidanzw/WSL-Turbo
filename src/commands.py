"""Dispatch only recognized read-only invocations; never replay a partial scan."""
import os
import signal
import sys

# Bash uses -I -S. Check the standard library before probing DrvFs for
# every Python import, and never import modules from the user's current path.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from routing import Unsupported, system


def main(command, args):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    try:
        try:
            if command == "find":
                from search import Search as Handler
            elif command == "tree":
                from branches import Tree as Handler
            elif command == "ls":
                from listing import Listing as Handler
            elif command == "grep":
                from textsearch import Grep as Handler
            elif command == "rg":
                from textsearch import Ripgrep as Handler
            elif command == "git":
                from gitquery import GitQuery as Handler
            else:
                raise Unsupported
            job = Handler(args)
        except (OSError, UnicodeError):
            raise Unsupported
        return job.run()
    except Unsupported:
        system(command, args)
    except KeyboardInterrupt:
        return 130
    except OSError as e:
        print(f"{command}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("find", "tree", "ls", "grep", "rg", "git"):
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2:]))

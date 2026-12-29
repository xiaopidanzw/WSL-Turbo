"""Install/uninstall the Bash integration inside WSL. No root privileges required."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
START = b"# >>> WSL Turbo du >>>\n"
END = b"# <<< WSL Turbo du <<<\n"
HELPERS = ("du", "walk", "gitmeta", "transfer", "rm")


def verify_helpers():
    directory = ROOT / "bin"
    manifest = directory / "SHA256SUMS.txt"
    release = ROOT / "RELEASE.json"
    if not os.path.lexists(release) and not os.path.lexists(manifest):
        # Developer builds can intentionally include only a subset of the helpers.
        for name in ("du", "walk"):
            if not os.access(directory / f"wsl-turbo-{name}.exe", os.X_OK):
                raise SystemExit("Missing Windows helpers. Extract the complete Windows x64 ZIP "
                                 "or build from source with build.ps1.")
        return

    def fail(path):
        raise SystemExit(f"Release verification failed for {path.name}. "
                         "Extract the complete Windows x64 ZIP into a new folder.")

    def read(path):
        if path.is_symlink() or not path.is_file():
            fail(path)
        try:
            return path.read_bytes()
        except OSError:
            fail(path)

    if directory.is_symlink() or not directory.is_dir():
        fail(directory)
    sums = read(manifest)
    try:
        info = json.loads(read(release))
    except (ValueError, RecursionError):
        fail(release)
    if not isinstance(info, dict) or info.get("manifest_sha256") != hashlib.sha256(sums).hexdigest():
        fail(manifest)

    # Never interpret a path from the checksum file. Check the fixed set in build order.
    lines = sums.splitlines()
    if len(lines) != len(HELPERS):
        fail(manifest)
    for name, line in zip(HELPERS, lines):
        path = directory / f"wsl-turbo-{name}.exe"
        digest = hashlib.sha256(read(path)).hexdigest()
        if line != f"{digest}  {path.name}".encode("ascii"):
            fail(path)
        if not os.access(path, os.X_OK):
            raise SystemExit(f"Cannot execute {path.name}. Check WSL mount permissions.")
    print("SHA-256 OK: all five Windows helpers verified.")


def configure(action, rc):
    if rc.is_symlink() or not rc.is_file() or rc.stat().st_nlink != 1:
        raise SystemExit("Expected a regular, unlinked ~/.bashrc")
    old = rc.read_bytes()
    if old.count(START) != old.count(END) or old.count(START) > 1:
        raise SystemExit("Unexpected WSL Turbo markers. Left ~/.bashrc unchanged.")
    if START in old:
        begin = old.index(START)
        end = old.index(END) + len(END)
        if end < begin or (begin and old[begin-1:begin] != b"\n"):
            raise SystemExit("Malformed WSL Turbo block. Left ~/.bashrc unchanged.")
        new = old[:begin] + old[end:]
    else:
        begin, new = len(old), old
    if action == "install":
        src = ROOT / "shell/du.bash"
        scripts = ["shell/du.bash", "shell/commands.bash", "src/du.py", "src/commands.py",
                   "src/routing.py", "src/walk.py", "src/search.py", "src/branches.py",
                   "src/listing.py", "src/display.py", "src/textsearch.py",
                   "src/gitquery.py", "src/gitmonitor.py", "src/transfer.py", "src/copytree.py",
                   "src/remove.py"]
        if not all((ROOT / path).is_file() for path in scripts):
            raise SystemExit("Incomplete WSL Turbo source tree.")
        verify_helpers()
        if begin and not new[:begin].endswith(b"\n"):
            new += b"\n"
            begin += 1
        shell = shlex.quote(str(src))
        block = START + f"if [ -r {shell} ]; then . {shell}; fi\n".encode() + END
        new = new[:begin] + block + new[begin:]
    if new == old:
        print("No changes needed.")
        return
    backup = rc.with_name(rc.name + ".wsl-turbo-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    with backup.open("xb") as copy:
        os.fchmod(copy.fileno(), 0o600)
        copy.write(old)
    print("Backup:", backup)
    with tempfile.NamedTemporaryFile(dir=rc.parent, delete=False) as tmp:
        tmp.write(new)
    try:
        shutil.copystat(rc, tmp.name)
        os.chmod(tmp.name, stat.S_IMODE(rc.stat().st_mode))
        if rc.read_bytes() != old:
            raise SystemExit("~/.bashrc changed concurrently. Aborting.")
        os.replace(tmp.name, rc)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    print("Updated:", rc, "Open a new Bash session for the change to take effect.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("install", "uninstall"):
        raise SystemExit("Usage: python3 setup.py install|uninstall")
    if sys.platform != "linux" or sys.version_info < (3, 10):
        raise SystemExit("Run in WSL with Python 3.10 or later.")
    if os.getuid() == 0:
        raise SystemExit("Run as your normal WSL user, without sudo.")
    configure(sys.argv[1], Path.home() / ".bashrc")

"""Git fsmonitor hook v2. Report possible changes, never Git status or file contents."""
import base64
import hashlib
import os
import struct
import subprocess
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from routing import Unsupported, binary, require, windows_paths

RECORD = struct.Struct("<IIQQQQII")
DIRECTORY = 0x10
BUCKETS = 128
PREFIX = b"wsl4.2."
INVALID = b"wsl4.reset\0/\0"


def covers_index(names):
    """Prove that NTFS spellings cover Git's exact index names before narrowing.

    On a case-insensitive drive, after a case-only rename Linux Git may
    still stat the old spelling. A hint for only the new spelling can then
    hide an edit, particularly with core.ignoreCase=false. Ask Git for its
    actual tracked names, without inheriting our per-command monitor.
    """
    env = dict(os.environ, WSL_TURBO_GIT_OPERATION="index")
    env.pop("GIT_CONFIG_PARAMETERS", None)
    env.pop("GIT_CONFIG_COUNT", None)
    git = env["WSL_TURBO_GIT_EXE"]
    p = subprocess.run([git, "--no-optional-locks", "ls-files", "--cached", "--full-name", "-z"],
                       stdin=subprocess.DEVNULL, env=env, capture_output=True, timeout=5)
    require(not p.returncode and not p.stderr and p.stdout.endswith(b"\0"))
    return all(name in names for name in p.stdout[:-1].split(b"\0"))


def compare(data, prior, identity, check_names):
    """Names are checked globally. A changed file invalidates its entire bucket.

    Each bucket covers every BUCKETS-th file in the native traversal. The
    layout hash includes the order, so no old-to-new path mapping is assumed.
    The token contains only digests, never paths or file contents.
    """
    require(len(data) <= 32 * 1024 * 1024)
    layout = hashlib.sha256(identity)
    hashes = [hashlib.sha256() for _ in range(BUCKETS)]
    paths, rules = [], []
    pos = 0
    while pos < len(data):
        require(len(data) - pos >= RECORD.size)
        length, attrs = struct.unpack_from("<II", data, pos)
        start = pos + RECORD.size
        end = start + length
        require(0 < length < 4096 and end <= len(data))
        path = data[start:end]
        require(not path.startswith(b"/") and b"\0" not in path and b"\\" not in path
                and not any(s.lower() in (b"", b".", b"..", b".git") for s in path.split(b"/"))
                and not attrs & 0x1400)
        layout.update(data[pos:pos + 4])
        layout.update(path)
        metadata = data[pos + 4:start]
        # A changed directory or rule file may affect any path below it.
        if attrs & DIRECTORY:
            layout.update(b"D" + metadata)
        elif path.rsplit(b"/", 1)[-1].lower() in (b".gitattributes", b".gitignore", b".gitmodules"):
            layout.update(b"R" + metadata)
            rules.append(path)
        else:
            layout.update(b"F")
            hashes[len(paths) % BUCKETS].update(metadata)
            paths.append(path)
        pos = end

    groups = [h.digest() for h in hashes]
    signature = layout.digest()
    token = PREFIX + base64.urlsafe_b64encode(signature + b"".join(groups))
    prefix = token + b"\0"
    if token == prior:
        return prefix, "hit"
    if len(prior) == len(token) and prior.startswith(PREFIX):
        try:
            previous = base64.b64decode(prior[len(PREFIX):], altchars=b"-_", validate=True)
        except ValueError:
            previous = b""
        if previous[:32] == signature and len(previous) == (BUCKETS + 1) * 32:
            dirty = [i for i, value in enumerate(groups)
                     if previous[(i + 1) * 32:(i + 2) * 32] != value]
            if 0 < len(dirty) < BUCKETS // 2:
                affected = [p for i in dirty for p in paths[i::BUCKETS]]
                names = set(paths)
                names.update(rules)
                if affected and check_names(names):
                    return prefix + b"\0".join(affected) + b"\0", f"recheck {len(affected)}"
    # Git interprets / as "check the whole tree". This also covers cold start,
    # additions, deletions, renames, changed rules and unknown token formats.
    return prefix + b"/\0", "full"


def query(prior):
    # diff normally reads the index without writing a new monitor token.
    # Until status has saved one there is nothing useful to compare against.
    operation = os.environ.get("WSL_TURBO_GIT_OPERATION")
    require(operation in ("status", "diff"))
    if operation == "diff" and not prior.startswith(PREFIX):
        return INVALID, "cold diff"
    root = os.getcwd()
    require(root == os.environ.get("WSL_TURBO_GIT_ROOT"))
    drive, (target, _, index) = windows_paths([".", ".git", ".git/index"], default_modes=True)
    limit = min(250000, max(4096, index[2].st_size // 16))
    args = [binary("gitmeta"), drive, target[0], str(limit)]
    p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    require(p.returncode == 0 and not p.stderr and len(p.stdout) >= 8)
    magic, length = struct.unpack_from("<4sI", p.stdout)
    require(magic == b"WGM2" and length == len(p.stdout) - 8)
    identity = os.fsencode(root) + b"\0" + os.environ["WSL_TURBO_GIT_SETTINGS"].encode()
    return compare(p.stdout[8:], prior, identity, covers_index)


def main():
    if len(sys.argv) != 3 or sys.argv[1] != "2":
        return 1
    try:
        output, state = query(os.fsencode(sys.argv[2]))
    except (Unsupported, OSError, ValueError, KeyError, subprocess.SubprocessError, struct.error):
        # Always invalidate the previous token as well as all current paths.
        output, state = INVALID, "fallback"
    if os.environ.get("WSL_TURBO_TRACE") == "1":
        print("wsl-turbo: git monitor " + state, file=sys.stderr)
    sys.stdout.buffer.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Combine a Git snapshot and a clean Windows helper build into an installable ZIP."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "v0.1.1"
NAME = f"WSL-Turbo-{VERSION}-windows-x64.zip"
HELPERS = [f"wsl-turbo-{n}.exe" for n in ("du", "walk", "gitmeta", "transfer", "rm")]
MANIFEST = "SHA256SUMS.txt"


def snapshot(ref):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    tree = git("rev-parse", "--verify", "--end-of-options", ref + "^{tree}").decode().strip()
    with zipfile.ZipFile(io.BytesIO(git("archive", "--format=zip", tree))) as source:
        files = {}
        for entry in source.infolist():
            if entry.is_dir():
                continue
            name = entry.filename
            if (name.startswith(("work/", "bin/", ".git/")) or "\\" in name or
                    name.lower().endswith((".exe", ".path", ".zip", ".pyc")) or
                    stat.S_ISLNK(entry.external_attr >> 16) or name == "RELEASE.json"):
                raise ValueError(f"Unexpected source entry: {name}")
            files[name] = source.read(entry)
    if not {"setup.py", "shell/du.bash", "src/commands.py", "LICENSE", "README.md",
            "README.en.md", "build.ps1"} <= files.keys():
        raise ValueError("Incomplete source archive")
    return files


def helpers(directory):
    if {p.name for p in directory.iterdir()} != set(HELPERS + [MANIFEST]):
        raise ValueError("Use a fresh build.ps1 -PackageDirectory output directory")
    files = {}
    for name in HELPERS + [MANIFEST]:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected regular file: {name}")
        files["bin/" + name] = path.read_bytes()
    lines = []
    for name in HELPERS:
        data = files["bin/" + name]
        pe = int.from_bytes(data[60:64], "little")
        if not data.startswith(b"MZ") or data[pe:pe+6] != b"PE\0\0\x64\x86":
            raise ValueError(f"Expected Windows x64 helper: {name}")
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    sums = files["bin/" + MANIFEST]
    if sums != "".join(lines).encode("ascii"):
        raise ValueError("Helper checksums do not match the build manifest")
    info = {"version": VERSION, "manifest_sha256": hashlib.sha256(sums).hexdigest()}
    files["RELEASE.json"] = (json.dumps(info, indent=2) + "\n").encode("ascii")
    return files


def package(files, output):
    output.mkdir(parents=True, exist_ok=False)
    archive = output / NAME
    built = time.localtime()[:6]
    with zipfile.ZipFile(archive, "x") as bundle:
        for name, data in sorted(files.items()):
            # Keep setup.py at the root and executable bits for unzip on Linux.
            entry = zipfile.ZipInfo(name, built)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith(".exe") else 0o100644) << 16
            bundle.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(archive) as bundle:
        if len(bundle.namelist()) != len(files) or any(bundle.read(n) != v for n, v in files.items()):
            raise ValueError("ZIP verification failed")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (output / (NAME + ".sha256")).write_bytes(f"{digest}  {NAME}\n".encode("ascii"))
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD", help="Git snapshot used for the build")
    parser.add_argument("--helpers", type=Path, default=ROOT / "work/windows-x64")
    parser.add_argument("--output", type=Path, default=ROOT / "work/release")
    args = parser.parse_args()
    print(package(snapshot(args.ref) | helpers(args.helpers), args.output))

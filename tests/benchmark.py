"""Time real scans without writing file lists to disk. Run from WSL."""
from pathlib import Path
import subprocess
import sys
import time

SHELL = Path(__file__).resolve().parents[1] / "shell/du.bash"


def scan(path, turbo):
    start = time.perf_counter()
    cmd = ['du', '-a0B1', '-d2']
    if turbo:
        cmd = ['bash', '--norc', '-c', 'source "$0"; WSL_TURBO_TRACE=1 du -a0B1 -d2', str(SHELL)]
    proc = subprocess.run(cmd, capture_output=True, cwd=path)
    elapsed = time.perf_counter() - start
    if turbo:
        marker = b"wsl-turbo: NTFS\n"
        if not proc.stderr.startswith(marker) or b"wsl-turbo: system du\n" in proc.stderr:
            raise SystemExit("Native acceleration unavailable for this path.")
        proc.stderr = proc.stderr[len(marker):]
    data = {row.split(b'\t', 1)[1]: int(row.split(b'\t', 1)[0])
            for row in proc.stdout.split(b'\0') if row}
    if b'.' not in data:
        raise SystemExit('Scan failed: ' + proc.stderr.decode(errors="replace")[:240])
    print('turbo' if turbo else 'system', f"{elapsed:.3f}s", data[b'.'], 'bytes,',
          len(data), 'entries,', 'status', proc.returncode, flush=True)
    return data, proc.stderr, elapsed, proc.returncode


def compare(path):
    before, _, _, _ = scan(path, True)
    ref, errors, baseline, code = scan(path, False)
    after, new_errors, elapsed, new_code = scan(path, True)
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    diff = {p for p in ref.keys() | after.keys() if ref.get(p) != after.get(p)}
    mismatch = diff - changed
    print(f'{baseline/elapsed:.1f}x speedup, {len(changed)} entries changed during test, '
          f'{len(mismatch)} stable mismatches, errors match: {errors == new_errors}')
    for p in sorted(mismatch)[:10]:
        print('depth', p.count(b'/'), 'system', ref.get(p), 'turbo', after.get(p))
    return int(bool(mismatch or errors != new_errors or code != new_code))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        raise SystemExit("Usage: python3 tests/benchmark.py /mnt/d")
    sys.exit(compare(sys.argv[1]))

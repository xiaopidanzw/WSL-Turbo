"""Portable, read-only checks. Keep fixture and benchmark suites opt-in."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("grep_readonly", "rg_readonly", "git_monitor", "rm_safety", "test_rm_scale")


def main():
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python3 -IBS tests/run_checks.py")
    if sys.platform != "linux" or sys.version_info < (3, 10):
        raise SystemExit("Run on Linux or WSL with Python 3.10+ and Bash.")

    sources = [ROOT / "setup.py", *sorted((ROOT / "tools").glob("*.py")),
               *sorted((ROOT / "src").glob("*.py")),
               *sorted((ROOT / "tests").glob("*.py"))]
    for path in sources:
        compile(path.read_bytes(), str(path.relative_to(ROOT)), "exec")
    for script in sorted((ROOT / "shell").glob("*.bash")):
        subprocess.run(["bash", "--noprofile", "--norc", "-n", script], check=True, cwd=ROOT)
    print(f"Syntax OK ({len(sources)} Python files and Bash entry points)", flush=True)

    for name in SUITES:
        print(f"Running {name}", flush=True)
        result = subprocess.run([sys.executable, "-IBS", f"tests/{name}.py"], cwd=ROOT)
        if result.returncode:
            return 1
    print("All read-only checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Measure the same Linux Git on the same files, alternating independent indexes."""
import argparse
from pathlib import Path
import shutil
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from git_support import query, reference, repository
from gitquery import MIN_INDEX


def measure(repo, env, original, label, args, repeats, expected="system git", edit=False):
    times = [[], []]
    states = []
    for i in range(repeats):
        if edit:
            # Change one tracked file without changing its length.
            path = repo / "group0000" / "file 00.txt"
            path.write_bytes(f"new sample\nsecond lin{i % 10}\n".encode())
        pair = {}
        for turbo in ((True, False) if i % 2 else (False, True)):
            t, events, pair[turbo] = query(repo, env if turbo else original, args, turbo)
            times[turbo].append(t)
            if turbo:
                if not any(e.startswith(expected) for e in events):
                    raise AssertionError((label, args, "unexpected route", events, expected))
                states.append("/".join(events))
        if pair[True] != pair[False] or pair[False][0] != 0:
            raise AssertionError((label, args, [tuple(map(len, p[1:])) for p in pair.values()]))
    slow, fast = map(median, times)
    print(f"{label:12} {' '.join(args):23} {slow:.4f}s -> {fast:.4f}s saved {slow-fast:+.4f}s "
          f"{' | '.join(sorted(set(states)))} OK", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, default=6000)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.files <= 100000 or not 1 <= args.repeats <= 20:
        parser.error("files must be 1..100000 and repeats 1..20")
    print("Preparing", args.files, "files", flush=True)
    with repository(args.files) as (repo, src, env):
        baseline = reference(repo, env)
        tuned = repo / ".git" / "tuned-index"
        shutil.copy2(repo / ".git" / "index", tuned)
        size = (repo / ".git" / "index").stat().st_size
        print("Index bytes", size, flush=True)
        cold, warm, changed = (("git monitor full", "git monitor hit", "git monitor recheck ")
                               if size >= MIN_INDEX else ("system git",) * 3)
        measure(repo, env, baseline, "cold", ["status", "--short"], 1, cold)
        measure(repo, env, baseline, "warm", ["status"], args.repeats, warm)
        measure(repo, env, baseline, "warm", ["status", "--short"], args.repeats, warm)
        options = ["-c", "core.preloadIndex=true", "-c", "core.untrackedCache=true"]
        tuned_env = dict(env, GIT_INDEX_FILE=str(tuned))
        durations = []
        for i in range(args.repeats + 1):
            t, _, result = query(repo, tuned_env, [*options, "status", "--short"], False)
            if result != (0, b"", b""):
                raise AssertionError("native tuning failed")
            if i:
                durations.append(t)
        print(f"Git preload + untracked cache: {median(durations):.4f}s", flush=True)
        measure(repo, env, baseline, "one edit", ["status", "--short"], args.repeats, changed, edit=True)
        measure(repo, env, baseline, "modified", ["diff", "--stat"], args.repeats, warm)
        measure(repo, env, baseline, "modified", ["diff", "--name-only"], args.repeats, warm)
        measure(repo, env, baseline, "staged only", ["diff", "--cached", "--stat"], args.repeats)
        measure(src, env, env, "Linux", ["status", "--short"], args.repeats)


if __name__ == "__main__":
    main()

"""Local tests of the WSL review harness. No Windows programs or rm commands."""
from contextlib import contextmanager, nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rm_native as native
import rm_regression as regression
import rm_review as review
import remove


class Isolation(unittest.TestCase):
    def test_direct_run_rejected(self):
        with patch.object(native, "fixture") as create, self.assertRaises(RuntimeError):
            native.main()
        create.assert_not_called()

    def test_wrong_marker_rejected(self):
        root = Path("/mnt/d/project/work/rm-review-0123456789abcdef/app")
        with patch.object(native, "ROOT", root), patch.object(native, "WORK", root / "work"), \
                patch.object(native, "windows_paths"), patch.object(native, "binary", return_value="test"), \
                patch.object(Path, "cwd", return_value=root), patch.object(os, "geteuid", return_value=1000), \
                patch.object(Path, "is_file", return_value=True), patch.object(Path, "is_dir", return_value=True), \
                patch.object(Path, "is_mount", return_value=False), patch.object(Path, "stat", return_value=Mock(st_nlink=1)), \
                patch.object(Path, "read_bytes", return_value=b"other"), self.assertRaises(RuntimeError):
            native.check_workspace()

    def test_cli_rejects_external_paths(self):
        with patch.object(review, "preflight") as check, patch.object(sys, "stderr", io.StringIO()):
            for args in (["some-path"], ["--suite", "unknown"], ["--repeats", "2"]):
                with self.assertRaises(SystemExit) as err:
                    review.main(args)
                self.assertEqual(err.exception.code, 2)
            check.assert_not_called()

    def test_build_targets_only_review_copy(self):
        app = Path("/mock/app")
        for suite, targets in (("safety", ["rm", "peer"]), ("regression", ["rm", "transfer"]),
                               ("smoke", ["rm"])):
            with patch.object(subprocess, "run") as run, patch.object(os, "access", return_value=True), \
                    patch.object(Path, "is_file", return_value=True), patch.object(sys, "stdout", io.StringIO()):
                review.build(app, "g++.exe", suite)
                self.assertEqual(len(run.call_args_list), len(targets))
                for call, target in zip(run.call_args_list, targets):
                    self.assertEqual(call.kwargs["cwd"], app)
                    args = call.args[0]
                    output = "rm-peer" if target == "peer" else "wsl-turbo-" + target
                    self.assertEqual(args[args.index("-o") + 1], "bin/" + output + ".exe")


class Verification(unittest.TestCase):
    @contextmanager
    def workspace(self):
        native.WORK.mkdir(exist_ok=True)
        self.assertEqual(native.WORK.resolve(strict=True), native.WORK)
        self.assertFalse(native.WORK.is_mount())
        with tempfile.TemporaryDirectory(dir=native.WORK, prefix="rm-fixture-") as tmp:
            yield Path(tmp)

    def test_disabled_copy_and_move(self):
        with self.workspace() as base, redirect_stdout(io.StringIO()):
            regression.check_transfers(base, fallback=True)

    @contextmanager
    def sample(self):
        with self.workspace() as base:
            tree = base / "tree"
            (tree / "branch").mkdir(parents=True)
            (tree / "branch/pinned.bin").write_bytes(b"original")
            (tree / "sibling").write_bytes(b"untouched")
            (tree.parent / "outside.bin").write_bytes(b"guard")
            yield tree, native.inventory(tree)

    def test_control_moves_file_then_directory(self):
        with self.sample() as (tree, before):
            def rename(root, mode):
                branch = root / "branch"
                if mode == "--rename-file":
                    (branch / "pinned.bin").rename(branch / "moved.bin")
                else:
                    self.assertEqual(mode, "--rename-dir")
                    self.assertFalse((branch / "pinned.bin").exists())
                    branch.rename(root / "moved-dir")
                return b"MOVED\n"

            with patch.object(native, "move_attempt", side_effect=rename):
                native.run_case("rename-control", tree, before)
            self.assertEqual((tree / "moved-dir/moved.bin").read_bytes(), b"original")

    def test_link_refusal_checks_siblings_and_outside_guard(self):
        def changed(tree, statuses):
            self.assertEqual(statuses, (50,))
            (tree / "sibling").write_bytes(b"changed")

        for kind in ("hardlink", "symlink"):
            with self.subTest(kind=kind), self.sample() as (tree, before):
                with patch.object(native, "check_probe") as probe:
                    native.run_case(kind, tree, before)
                    probe.assert_called_once_with(tree, (50,))
                self.assertEqual((tree.parent / "outside.bin").read_bytes(), b"guard")
            with self.subTest(kind=kind, change=True), self.sample() as (tree, before):
                with patch.object(native, "check_probe", side_effect=changed), \
                        self.assertRaisesRegex(RuntimeError, "fixture file changed"):
                    native.run_case(kind, tree, before)

    def test_remaining_tree_rejects_lost_added_or_changed_files(self):
        before = {Path("."): None, Path("a"): b"one", Path("b"): b"two"}
        ids = {p: (1, i) for i, p in enumerate(before)}
        for actual in (before, {Path("."): None}, {Path("."): None, Path("b"): b"new"},
                       {Path("."): None, Path("x"): b"one"}):
            with patch.object(native, "inventory", return_value=(actual, ids)), \
                    self.assertRaises(RuntimeError):
                native.remaining(None, (before, ids), 1)

    def test_same_bytes_swapped_names_change_inventory(self):
        with self.sample() as (tree, _):
            a, b = tree / "sibling", tree / "twin"
            native.create(b, a.read_bytes())
            before = native.inventory(tree)
            a.rename(tree / "tmp")
            b.rename(a)
            (tree / "tmp").rename(b)
            after = native.inventory(tree)
            self.assertEqual(before[0], after[0])
            self.assertEqual(set(before[1].values()), set(after[1].values()))
            self.assertNotEqual(before, after)
            with self.assertRaisesRegex(RuntimeError, "identities"):
                native.remaining(tree, before, 0)

    def test_partial_removal_requires_original_survivors(self):
        with self.sample() as (tree, before):
            # Move entries aside to simulate loss without deleting any files.
            (tree / "branch/pinned.bin").rename(tree.parent / "removed")
            native.remaining(tree, before, 1)
            native.create(tree / "late.bin", b"keep")
            native.remaining(tree, before, 1, extra=True)
            sibling = tree / "sibling"
            sibling.rename(tree.parent / "previous")
            native.create(sibling, b"untouched")
            with self.assertRaisesRegex(RuntimeError, "identities"):
                native.remaining(tree, before, 1, extra=True)

    def test_stale_request_checks_both_trees_by_identity(self):
        for change in (None, "previous/sibling", "tree/new.bin"):
            with self.subTest(change=change), self.sample() as (tree, before):
                def worker(cmd, **kwargs):
                    self.assertEqual(kwargs["input"], b"OLD REQUEST")
                    if change:
                        target = tree.parent / change
                        target.rename(tree.parent / "displaced")
                        native.create(target, (tree.parent / "displaced").read_bytes())
                    return subprocess.CompletedProcess(cmd, 1, b"WR1 ERROR 1006 0\n", b"")

                with patch.object(native, "plan", return_value=(b"OLD REQUEST",)), \
                        patch.object(native, "binary", return_value="dummy"), \
                        patch.object(subprocess, "run", side_effect=worker):
                    if change:
                        with self.assertRaisesRegex(RuntimeError, "identities|stale target"):
                            native.run_case("replace-root", tree, before)
                    else:
                        native.run_case("replace-root", tree, before)

    def test_read_only_probe_must_preserve_attribute(self):
        with self.sample() as (tree, before):
            file = tree / "branch/pinned.bin"
            try:
                with patch.object(native, "check_probe") as probe:
                    native.run_case("readonly", tree, before)
                    probe.assert_called_once_with(tree, (50,))
                    probe.side_effect = lambda *_: file.chmod(0o644)
                    with self.assertRaisesRegex(RuntimeError, "read-only attribute cleared"):
                        native.run_case("readonly", tree, before)
            finally:
                file.chmod(0o644)

    def test_pinned_eof_requires_nonzero_error_and_zero_removals(self):
        proc = Mock(returncode=1)
        with patch.object(native, "pinned", return_value=nullcontext(proc)), \
                patch.object(native, "move_attempt", return_value=b"BLOCKED 32\n"):
            proc.communicate.return_value = b"WR1 ERROR 109 0\n", b""
            native.rename_blocked(None)
            for response in (b"WR1 ERROR 0 0\n", b"WR1 ERROR 109 1\n", b"WR1 ERROR 109 0\nextra"):
                proc.communicate.return_value = response, b""
                with self.assertRaisesRegex(RuntimeError, "cancel"):
                    native.rename_blocked(None)

    def simulate_add(self, after, lines):
        child = Mock(stdin=io.BytesIO())

        @contextmanager
        def worker(tree):
            yield child

        with patch.object(native, "pinned", worker), patch.object(native, "finish"), \
                patch.object(native, "create"), patch.object(native, "identity", return_value=(1, 2)), \
                patch.object(native, "receive", side_effect=lines), \
                patch.object(Path, "read_bytes", return_value=b"keep"):
            return native.late_entry(Path("tree"), after), child.stdin.getvalue()

    def test_new_entry_stops_before_first_deletion(self):
        self.assertEqual(self.simulate_add(0, [b"WR1 ERROR 1006 0\n"]), (0, b"G"))
        for invalid in (b"WR1 CONTINUE 32\n", b"WR1 DONE 129\n", b"WR1 ERROR 1006 1\n"):
            with self.assertRaises(RuntimeError):
                self.simulate_add(0, [invalid])

    def test_new_entry_after_first_batch(self):
        lines = [f"WR1 CONTINUE {n}\n".encode() for n in range(32, 129, 32)]
        self.assertEqual(self.simulate_add(32, lines + [b"WR1 ERROR 145 128\n"]), (128, b"GGGGG"))
        for invalid in (b"WR1 DONE 129\n", b"WR1 ERROR 145 129\n"):
            with self.assertRaises(RuntimeError):
                self.simulate_add(32, lines + [invalid])

    def test_terminal_interrupts(self):
        # Report the actual grants on a separate pipe. Exit 130 alone wouldn't
        # detect a pending grant flushed while closing the launcher's stdin.
        code = r'''
import os, signal, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)
report = int(sys.argv[1])
assert sys.stdin.buffer.read(7) == b"REQUEST"
print("WR1 READY 104 129", flush=True)
for n in (32, 64, 96, 128, 129):
    grant = sys.stdin.buffer.read(1)
    os.write(report, grant or b"EOF")
    if not grant:
        sys.exit(1)
    print(f"WR1 CONTINUE {n}" if n < 129 else "WR1 DONE 129", flush=True)
'''
        class FakeWorker(subprocess.Popen):
            def __init__(self, command, **kwargs):
                if command != ["dummy", "--remove-1"]:
                    raise RuntimeError("unexpected worker")
                super().__init__([sys.executable, "-IBS", "-c", code, str(report)],
                                 pass_fds=(report,), **kwargs)

        with patch.object(subprocess, "Popen", FakeWorker), \
                patch.object(remove, "plan", return_value=(b"REQUEST", 104)), \
                patch.object(remove, "binary", return_value="dummy"), \
                patch.dict(os.environ, {"WSL_TURBO_DISABLE": "0", "WSL_TURBO_DISABLE_TRANSFERS": "0"}):
            for count in (0, 32, 64, 96, 128):
                with self.subTest(removed=count):
                    line = f"WR1 CONTINUE {count}\n".encode() if count else b"WR1 READY 104 129\n"
                    reader, report = os.pipe()
                    with os.fdopen(reader, "rb") as observed:
                        try:
                            native.interrupt(native.ROOT, line)
                        finally:
                            os.close(report)
                        os.set_blocking(reader, False)
                        self.assertEqual(observed.read(), b"G" * (count // 32) + b"EOF")


if __name__ == "__main__":
    unittest.main()

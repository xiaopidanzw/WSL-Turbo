"""Read-only tests of scale selection, benchmark routing and safety checks."""
from contextlib import redirect_stderr
import io
from pathlib import Path
from subprocess import CompletedProcess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rm_scale as scale
import rm_backups as backups


class ScaleTests(unittest.TestCase):
    def test_sizes_count_directories_and_files(self):
        self.assertEqual(scale.SUITES["smoke"], (127, 128, 129))
        for size in {n for sizes in scale.SUITES.values() for n in sizes}:
            groups, files = scale.layout(size)
            self.assertEqual(groups + files + 2, size)
            self.assertLessEqual(groups, files)
            self.assertLessEqual(files, 16 * groups)
        for size in (127, 32769):
            self.assertFalse(scale.accelerated(size))
        for size in (128, 129, 32768):
            self.assertTrue(scale.accelerated(size))

    def test_no_directory_inputs_or_unbounded_repeats(self):
        with redirect_stderr(io.StringIO()):
            for args in (["."], ["--suite", ".."], ["--repeats", "0"], ["--repeats", "6"]):
                with self.assertRaises(SystemExit) as error:
                    scale.main(args)
                self.assertEqual(error.exception.code, 2)

    def test_reject_checkout_before_creating_work(self):
        guard = Mock(side_effect=RuntimeError("outside review copy"))
        with patch.dict(sys.modules, {"rm_native": SimpleNamespace(check_workspace=guard)}), \
                patch.object(Path, "mkdir") as mkdir:
            with self.assertRaisesRegex(RuntimeError, "outside review"):
                scale.main([])
            mkdir.assert_not_called()

    def test_probe_checks_reason_and_exact_count(self):
        with patch.object(scale.subprocess, "run") as run:
            for n in (127, 32769):
                run.return_value = CompletedProcess([], 1, b"system rm (Windows 50, check only)\n", b"")
                scale.check_probe(Path("backup"), n, {})
                run.return_value = CompletedProcess([], 1, b"system rm (check only, unsupported or unavailable)\n", b"")
                with self.assertRaises(RuntimeError):
                    scale.check_probe(Path("backup"), n, {})
            run.return_value = CompletedProcess([], 0, b"NTFS rm tree (entries=128, check only)\n", b"")
            scale.check_probe(Path("backup"), 128, {})
            with self.assertRaises(RuntimeError):
                scale.check_probe(Path("backup"), 129, {})
            for extra, err in ((b"extra\n", b""), (b"", b"warning")):
                run.return_value = CompletedProcess([], 0, b"NTFS rm tree (entries=128, check only)\n" + extra, err)
                with self.assertRaises(RuntimeError):
                    scale.check_probe(Path("backup"), 128, {})

    def test_no_grant_requires_one_error_and_zero_removed(self):
        ready = b"WR1 READY 104 128\n"
        error = b"WR1 ERROR 109 0\n"
        before = ({Path("."): None, Path("file"): b"digest"},
                  {Path("."): (1, 1), Path("file"): (1, 2)})
        launcher = SimpleNamespace(plan=Mock(return_value=(b"REQUEST", 104)))
        with patch.dict(sys.modules, {"remove": launcher}), patch.object(backups, "probe"), \
                patch.object(backups, "inventory", return_value=before), \
                patch.object(backups.subprocess, "run") as run:
            run.return_value = CompletedProcess([], 1, ready + error, b"")
            backups.preflight(Path("backup"), 128, {}, before)
            self.assertEqual(run.call_args.kwargs["input"], b"REQUEST")
            for response, stderr in ((error + error, b""), (error, b"warning"),
                                     (b"WR1 ERROR 109 1\n", b""), (b"WR1 ERROR 0 0\n", b"")):
                run.return_value = CompletedProcess([], 1, ready + response, stderr)
                with self.assertRaisesRegex(RuntimeError, "cancellation"):
                    backups.preflight(Path("backup"), 128, {}, before)

    def test_routing_must_match_and_exit_cleanly(self):
        trace = b"wsl-turbo: system rm\n"
        self.assertEqual(scale.check_route(CompletedProcess([], 0, b"", trace), 127, True), "system rm")
        for proc in [CompletedProcess([], 0, b"", trace), CompletedProcess([], 1, b"", b""),
                     CompletedProcess([], 0, b"extra", b""), CompletedProcess([], 0, b"", b"")]:
            with self.assertRaises(RuntimeError):
                scale.check_route(proc, 128, True)

    def test_no_speedup_for_fallback(self):
        samples = ([4, 3, 8], [3, 2, 1])
        for n in (127, 32769):
            self.assertNotIn("speedup", scale.summary(n, samples))
        self.assertEqual(scale.summary(128, samples)["speedup"], 2)

    def simulate(self, entries=128, changed_source=False, shared=False, after_probe=None):
        base = scale.WORK / "rm-scale-mock"
        root, first, second = Path("."), Path("a"), Path("b")
        data = {root: None, first: b"digest", second: b"digest"}
        original = (data, {root: (1, 1), first: (1, 2), second: (1, 7)})
        ids = {root: (1, 3), first: (1, 2 if shared else 4), second: (1, 6)}

        def inventory(path):
            if changed_source and path.name.startswith("source-"):
                return {}, {}
            return original if path.name.startswith("source-") else (data, ids)

        def run(cmd, **kwargs):
            self.assertEqual(kwargs["cwd"], base)
            self.assertRegex(cmd[-1], rf"^backup-{entries}-[0-2]-[01]$")
            native = 'command rm -rf -- "$1"' in cmd[4]
            self.assertEqual(native, cmd[-1].endswith("-0"))
            route = "system rm" if entries == 127 else f"NTFS rm tree (entries={entries})"
            trace = f"wsl-turbo: {route}\n".encode()
            return CompletedProcess(cmd, 0, b"", b"" if native else trace)

        def probe(*args):
            nonlocal ids
            if after_probe:
                ids = {root: ids[root], first: (1, after_probe[0]), second: (1, after_probe[1])}

        self.emit = Mock()
        with patch.object(scale.subprocess, "run", side_effect=run) as self.run_mock, \
                patch.object(scale, "generate", return_value=original), \
                patch.object(scale, "inventory", side_effect=inventory), \
                patch.object(backups, "inventory", side_effect=inventory), \
                patch.object(scale, "identity", side_effect=lambda p: (1, 5 if p == base else 3)), \
                patch.object(scale, "check_probe", side_effect=probe) as self.probe_mock, \
                patch.object(scale.shutil, "copytree"), \
                patch.object(Path, "resolve", lambda p, strict: p), \
                patch.object(scale.os.path, "lexists", return_value=False):
            scale.compare(base, (1, 5), entries, 3, {}, self.emit)

    def test_no_execution_after_source_change(self):
        with self.assertRaisesRegex(RuntimeError, "source"):
            self.simulate(changed_source=True)
        self.run_mock.assert_not_called()

    def test_no_execution_with_shared_ids(self):
        with self.assertRaisesRegex(RuntimeError, "shares an identity"):
            self.simulate(shared=True)
        self.probe_mock.assert_not_called()
        self.run_mock.assert_not_called()

    def test_no_execution_after_probe_changes_backup(self):
        for ids in ((8, 6), (6, 4)):  # Same bytes with a new ID, or two IDs exchanged.
            with self.subTest(ids=ids):
                with self.assertRaisesRegex(RuntimeError, "backup changed during inspection"):
                    self.simulate(after_probe=ids)
                self.probe_mock.assert_called_once()
                self.run_mock.assert_not_called()

    def test_unique_backups_alternate_order(self):
        self.simulate()
        calls = self.emit.call_args_list
        trials = [c.kwargs for c in calls if c.args == ("trial",)]
        self.assertEqual([r["plugin"] for r in trials], [False, True, True, False, False, True])
        self.assertEqual(len({r["backup"] for r in trials}), 6)
        self.assertEqual(calls[-1].args, ("median",))

    def test_below_threshold_trials(self):
        self.simulate(entries=127)
        calls = self.emit.call_args_list
        routes = {c.kwargs["route"] for c in calls if c.args == ("trial",)}
        self.assertEqual(routes, {"command rm", "system rm"})
        self.assertFalse(calls[-1].kwargs["accelerated"])
        self.assertNotIn("speedup", calls[-1].kwargs)


if __name__ == "__main__":
    unittest.main()

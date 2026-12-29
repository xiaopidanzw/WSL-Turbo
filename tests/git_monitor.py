"""In-memory checks of fsmonitor v2 snapshots and dispatch boundaries."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import gitmonitor as monitor
from gitquery import target
from routing import Unsupported


def entry(path, **patches):
    data = dict(attrs=32, ino=100, size=76, mtime=10000, change=20000, links=1, access=39)
    data.update(patches)
    raw = path.encode()
    return monitor.RECORD.pack(len(raw), *data.values()) + raw


def check(data, old=b"none", identity=b"repo", check_names=lambda names: True):
    value, state = monitor.compare(data, old, identity, check_names)
    token, _, names = value.partition(b"\0")
    assert not names or names.endswith(b"\0")
    return token, set(names.split(b"\0")[:-1]), state


class SnapshotTests(unittest.TestCase):
    def test_hit_and_settings(self):
        data = entry("data") + entry("中文 空格")
        token, paths, state = check(data)
        self.assertEqual((paths, state), ({b"/"}, "full"))
        self.assertEqual(check(data, token), (token, set(), "hit"))
        self.assertEqual(check(data, token, b"new settings")[1], {b"/"})
        for unknown in (b"", b"builtin:untested", token[:-1], token[:12] + b"!" + token[13:]):
            self.assertEqual(check(data, unknown)[1], {b"/"})

    def test_edit_fields(self):
        token = check(entry("file") + entry("stable"))[0]
        for field in ("ino", "size", "mtime", "change", "links", "access", "attrs"):
            with self.subTest(field=field):
                data = entry("file", **{field: 8}) + entry("stable")
                self.assertEqual(check(data, token)[1], {b"file"})

    def test_exact_index_spelling_for_partial_hints_only(self):
        from unittest.mock import Mock
        stable = entry("src", attrs=16) + entry("src/.gitignore")
        data = stable + entry("src/FILE.txt")
        confirm = Mock(return_value=False)
        token = check(data, check_names=confirm)[0]
        self.assertEqual(check(data, token, check_names=confirm)[2], "hit")
        confirm.assert_not_called()
        edited = stable + entry("src/FILE.txt", size=91)
        self.assertEqual(check(edited, token, check_names=confirm)[1], {b"/"})
        confirm.assert_called_once_with({b"src/.gitignore", b"src/FILE.txt"})
        confirm.return_value = True
        self.assertEqual(check(edited, token, check_names=confirm)[1], {b"src/FILE.txt"})

    def test_index_query_is_independent(self):
        from types import SimpleNamespace
        result = SimpleNamespace(returncode=0, stdout=b"one\0dir/Two\0", stderr=b"")
        env = dict(WSL_TURBO_GIT_EXE="/usr/bin/git", GIT_CONFIG_PARAMETERS="hook options",
                   GIT_CONFIG_COUNT="1")
        with patch.dict(monitor.os.environ, env), \
             patch.object(monitor.subprocess, "run", return_value=result) as run:
            self.assertFalse(monitor.covers_index({b"one", b"dir/two"}))
            self.assertTrue(monitor.covers_index({b"one", b"dir/Two", b"untracked"}))
            command = run.call_args.args[0]
            self.assertEqual(command[:3], ["/usr/bin/git", "--no-optional-locks", "ls-files"])
            child = run.call_args.kwargs["env"]
            self.assertNotIn("GIT_CONFIG_PARAMETERS", child)
            self.assertNotIn("GIT_CONFIG_COUNT", child)
            self.assertEqual(child["WSL_TURBO_GIT_OPERATION"], "index")
            result.stdout = b"one\0dir/T"
            with self.assertRaises(Unsupported):
                monitor.covers_index({b"one", b"dir/T"})

    def test_bucket_collisions_never_hide_edits(self):
        names = [f"item {i}" for i in range(3 * monitor.BUCKETS + 1)]
        old = check(b"".join(map(entry, names)))[0]
        indices = {0, 17, monitor.BUCKETS, 2 * monitor.BUCKETS + 7}
        changed = b"".join(entry(n, size=15) if i in indices else entry(n)
                                     for i, n in enumerate(names))
        new, paths, _ = check(changed, old)
        self.assertTrue({names[i].encode() for i in indices} <= paths)
        self.assertEqual(check(changed, new)[1], set())

    def test_layout_rules_and_directories(self):
        old = check(entry("a") + entry("b"))[0]
        for data in [entry("a"), entry("c") + entry("b"), entry("b") + entry("a"),
                     entry("a") + entry("b") + entry("c")]:
            self.assertEqual(check(data, old)[1], {b"/"})
        for name, flag in [("sub", 16), (".gitattributes", 32), ("sub/.gitignore", 32)]:
            old = check(entry(name, attrs=flag))[0]
            self.assertEqual(check(entry(name, attrs=flag, change=5), old)[1], {b"/"})

    def test_reject_bad_records(self):
        for data in (b"x", entry("a")[:-1], entry("x", attrs=0x400),
                     entry("/abs"), entry("a/../b"), entry("a/.GIT/HEAD"), entry("a\0b")):
            with self.assertRaises(Unsupported):
                check(data)

    def test_cold_diff_skips_windows(self):
        with patch.dict(monitor.os.environ, WSL_TURBO_GIT_OPERATION="diff"), \
             patch.object(monitor.subprocess, "run") as start:
            self.assertEqual(monitor.query(b"cold"), (monitor.INVALID, "cold diff"))
            start.assert_not_called()

    def test_incomplete_helper_result(self):
        from types import SimpleNamespace
        import struct
        root = monitor.os.getcwd()
        paths = ("D", (("repo",), None, (None, None, SimpleNamespace(st_size=65536))))
        body = entry("file")
        with patch.dict(monitor.os.environ, WSL_TURBO_GIT_OPERATION="status",
                        WSL_TURBO_GIT_ROOT=root, WSL_TURBO_GIT_SETTINGS="abc"), \
             patch.object(monitor, "windows_paths", return_value=paths), \
             patch.object(monitor, "binary", return_value="helper"), \
             patch.object(monitor.subprocess, "run") as run:
            for magic, size, rc in ((b"WGM2", len(body) + 1, 0), (b"WGM1", len(body), 0),
                                    (b"WGM2", len(body), 125)):
                data = struct.pack("<4sI", magic, size) + body
                run.return_value = SimpleNamespace(returncode=rc, stdout=data, stderr=b"")
                with self.assertRaises(Unsupported):
                    monitor.query(b"old")

    def test_hook_fails_open(self):
        from io import BytesIO
        from types import SimpleNamespace
        for ex in (Unsupported(), OSError(), subprocess.TimeoutExpired("helper", 30), ValueError()):
            stream = BytesIO()
            with patch.object(sys, "argv", ["hook", "2", "bad"]), \
                 patch.object(sys, "stdout", SimpleNamespace(buffer=stream)), \
                 patch.object(monitor, "query", side_effect=ex):
                self.assertEqual(monitor.main(), 0)
            self.assertEqual(stream.getvalue(), monitor.INVALID)
            self.assertTrue(stream.getvalue().endswith(b"\0/\0"))

    def test_dispatch_scope(self):
        self.assertEqual(target(["status", "-sb"]), (".", "status"))
        self.assertEqual(target(["--no-pager", "-C", "repo", "diff", "--stat"]), ("repo", "diff"))
        for args in ([], ["init"], ["config"], ["commit"], ["add", "."], ["rebase"],
                     ["push"], ["reset"], ["status", "--", "file"], ["ls-files", "-m"],
                     ["-c", "core.fsmonitor=false", "status"], ["diff", "--cached"],
                     ["diff", "--staged"], ["diff", "--no-index"], ["diff", "HEAD"],
                     ["--git-dir=elsewhere", "status"], ["-C", "repo", "-C", "a", "status"]):
            with self.subTest(args=args), self.assertRaises(Unsupported):
                target(args)


if __name__ == "__main__":
    unittest.main()

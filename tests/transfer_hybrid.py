"""Regression coverage for the directory planner, publication and GNU batches."""
from contextlib import contextmanager, redirect_stderr
import io
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from transfer_support import MIB, fixture, inventory, make_file, make_flat, run
from transfer_safety import helper, response, advance
from transfer import CONTINUE, exchange, main, plan
from copytree import TreeExchange, read_plan
from routing import Unsupported

STAMP = 1_602_000_000


def reset_readonly(root):
    for p in root.rglob("*"):
        if not p.is_symlink() and not p.lstat().st_mode & stat.S_IWUSR:
            p.chmod(0o700)


def timestamps(folder):
    # Keep the same whole-second dates on independent NTFS/ext4 fixtures.
    for i, p in enumerate([folder, *sorted(folder.rglob("*"))]):
        value = STAMP + i
        os.utime(p, (value, value), follow_symlinks=False)


def details(folder):
    return {str(p.relative_to(folder)): (s.st_mode, s.st_uid, s.st_gid, s.st_mtime_ns)
            for p in [folder, *folder.rglob("*")] if (s := p.lstat())}


def mixed(src):
    src.mkdir()
    make_flat(src / "fast", 64)
    (src / "empty").mkdir()
    # Two unsupported subtrees, including nested exceptions. An unrelated
    # branch of the same parent must stay on the fast path.
    x = src / "branch" / "a's #1"
    y = src / "材料 😃" / "-second"
    x.mkdir(parents=True)
    y.mkdir(parents=True)
    (src / "branch/normal").write_bytes(b"fast sibling")
    (x / "regular").write_bytes(b"normal file in delegated subtree")
    (x / "linked").write_bytes(b"cross task hardlink")
    os.link(x / "linked", y / "peer")
    os.link(x / "linked", src / "-outside")
    (x / "child").mkdir()
    (x / "child/sub").symlink_to("../../normal")
    (y / "readonly").write_bytes(b"do not write")
    (y / "readonly").chmod(0o444)
    (y / "bad").symlink_to("missing")
    (src / "root-link").symlink_to("fast", target_is_directory=True)
    (src / "direct").write_bytes(b"single leaf")
    (src / "direct").chmod(0o444)
    timestamps(src)


class TreeResults(unittest.TestCase):
    def compare(self, option, existing, fs="windows"):
        with fixture(fs) as root:
            outputs = []
            try:
                for turbo in (False, True):
                    home = root / ("fast" if turbo else "reference")
                    home.mkdir()
                    src = home / "-source"
                    mixed(src)
                    before = inventory(src), details(src)
                    out = home / "nested"
                    if existing:
                        out.mkdir()
                        (out / "sibling").write_bytes(b"leave alone")
                    dst = out / src.name if existing else out
                    args = ["cp", option, "--", "-source", "nested/"]
                    _, route, result = run(home, args, turbo)
                    self.assertEqual(result, (0, b"", b""))
                    archive = option in ("-a", "--archive")
                    expected = ("NTFS cp " + ("archive" if archive else "tree") +
                                " + GNU (groups=5 fast=65 native=9)")
                    self.assertEqual(route, (expected if fs == "windows" else "system cp")
                                     if turbo else "")
                    self.assertEqual((inventory(src), details(src)), before)
                    self.assertEqual((dst / "branch/a's #1/linked").samefile(dst / "-outside"),
                                     archive)
                    self.assertFalse((src / "-outside").samefile(dst / "-outside"))
                    self.assertEqual(os.readlink(dst / "root-link"), "fast")
                    self.assertEqual(os.readlink(dst / "材料 😃/-second/bad"), "missing")
                    self.assertEqual(list(home.rglob("*.partial")), [])
                    if archive:
                        self.assertEqual(details(src), details(dst))
                    outputs.append(inventory(home))
                self.assertEqual(*outputs)
            finally:
                reset_readonly(root)

    def test_mixed(self):
        for opt, existing in [("-r", False), ("-R", True), ("--recursive", True),
                              ("-a", False), ("-a", True), ("--archive", False)]:
            with self.subTest(opt=opt, existing=existing):
                self.compare(opt, existing)

    def test_ext4(self):
        for opt in ["-r", "-a"]:
            self.compare(opt, True, "linux")

    def test_cross_filesystem(self):
        with fixture() as win, fixture("linux") as lin:
            try:
                for srcdir, target in [(win, lin), (lin, win)]:
                    src = srcdir / "original"
                    mixed(src)
                    for opt in ["-r", "-a"]:
                        dest = target / ("out" + opt)
                        _, route, result = run(srcdir, ["cp", opt, "original", str(dest)], True)
                        self.assertEqual(route, "system cp")
                        self.assertEqual(result, (0, b"", b""))
                        self.assertEqual(os.readlink(dest / "root-link"), "fast")
                        self.assertEqual((dest / "direct").read_bytes(), b"single leaf")
                        self.assertTrue((src / "direct").exists())
            finally:
                reset_readonly(win)
                reset_readonly(lin)

    def test_threshold_uses_only_accelerated_entries(self):
        for n in [30, 31]:
            with self.subTest(fast=n), fixture() as root:
                src = root / "in"
                make_flat(src, n)
                (src / "link").symlink_to("absent")
                _, route, result = run(root, ["cp", "-a", "in", "out"], True)
                self.assertEqual(result, (0, b"", b""))
                self.assertEqual(route, "system cp" if n < 31 else
                                 "NTFS cp archive + GNU (groups=1 fast=31 native=1)")
                self.assertEqual(os.readlink(root / "out/link"), "absent")

    def test_large_file_small_tree(self):
        with fixture(reserve=48*MIB) as root:
            src = root / "images"
            src.mkdir()
            make_file(src / "one", 16*MIB)
            (src / "link").symlink_to("one")
            timestamps(src)
            for opt, mode in [("-a", "archive"), ("-r", "tree")]:
                dst = root / ("new" + opt)
                _, route, result = run(root, ["cp", opt, "images", dst.name], True)
                self.assertEqual(result, (0, b"", b""))
                self.assertEqual(route, f"NTFS cp {mode} + GNU (groups=1 fast=1 native=1)")
                self.assertEqual(inventory(src), inventory(dst))
                if opt == "-a":
                    self.assertEqual(details(src), details(dst))


class Watch:
    """Interpose only on the test controller; the actual worker is unmodified."""
    def __init__(self, stream, hook):
        self.stream, self.hook = stream, hook
        self.native = self.commits = 0

    def readline(self, n):
        line = self.stream.readline(n)
        if line.startswith(b"WT6 COMMIT "):
            self.commits += 1
            self.hook(self.commits)
        if line.startswith(b"WT6 NATIVE "):
            self.native += 1
        return line

    def read(self, n):
        return self.stream.read(n)

    def close(self):
        self.stream.close()


class Failures(unittest.TestCase):
    def setUp(self):
        f = fixture()
        self.root = f.__enter__()
        self.addCleanup(f.__exit__, None, None, None)
        self.addCleanup(reset_readonly, self.root)
        self.src, self.dst = self.root / "src", self.root / "out"
        self.src.mkdir()
        self.data = make_flat(self.src / "fast", 66)
        (self.src / "sub").mkdir()
        self.ro = self.src / "sub/file"
        self.ro.write_bytes(b"original")
        self.ro.chmod(0o444)

    def staged(self):
        stages = list(self.root.glob(".wsl-turbo-*.partial"))
        self.assertEqual(len(stages), 1)
        return stages[0]

    def check_exchange(self, hook, status=1, option="-a"):
        import transfer
        route = plan("cp", [option, str(self.src), str(self.dst)])
        errors = io.StringIO()
        with subprocess.Popen([transfer.binary("transfer"), "--protocol-1"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
            watcher = p.stdout = Watch(p.stdout, hook)
            with redirect_stderr(errors):
                result = exchange(p, "cp", *route)
            self.assertEqual(result, status, errors.getvalue())
        self.assertEqual(watcher.native, 1)
        self.assertEqual(self.ro.read_bytes(), b"original")
        self.assertTrue(all((self.src / "fast" / k).read_bytes() == v for k,v in self.data.items()))
        if status:
            self.assertIn("stopped without replaying copy", errors.getvalue())
            self.assertIn(self.staged().name, errors.getvalue())
        return watcher

    def transient_lock(self, option):
        locked = []
        def hook(n):
            if n == 1:
                locked.append((self.staged() / "sub/file").open("rb"))
                self.addCleanup(locked[0].close)
            elif n == 2:
                locked[0].close()
        watcher = self.check_exchange(hook, 0, option)
        self.assertIn(watcher.commits, (1, 2))
        self.assertEqual(inventory(self.src), inventory(self.dst))
        self.assertFalse(list(self.root.glob("*.partial")))

    def test_transient_lock_only_retries_rename(self):
        self.transient_lock("-a")

    def test_transient_lock_recursive(self):
        self.transient_lock("-r")

    def test_changed_while_waiting_to_publish(self):
        locks = []
        def hook(n):
            if n == 1:
                locks.append((self.staged() / "sub/file").open("rb"))
                self.addCleanup(locks[0].close)
            elif n == 2:
                locks[0].close()
                entry = self.staged() / "fast" / next(iter(self.data))
                entry.write_bytes(b"x" * entry.stat().st_size)
                os.utime(entry, (STAMP, STAMP))
        self.assertEqual(self.check_exchange(hook).commits, 2)
        self.assertFalse(self.dst.exists())

    def test_requires_safe_gnu_options(self):
        for opt in ("-r", "-a"):
            with patch("transfer.subprocess.run", return_value=subprocess.CompletedProcess(
                    [], 0, b"cp --parents --no-clobber")):
                with self.assertRaises(Unsupported):
                    plan("cp", [opt, str(self.src), str(self.dst)])
            self.assertEqual(list(self.root.iterdir()), [self.src])

    def test_interrupt_during_real_gnu_copy(self):
        import transfer
        large = self.src / "sub" / "large"
        make_file(large, 32 * MIB)
        before = inventory(self.src)
        # Signal only this fixture's isolated process group while the real
        # GNU process is populating the delegated directory.
        with subprocess.Popen([sys.executable, "-IBS", transfer.__file__, "cp", "-a",
                               str(self.src), str(self.dst)], start_new_session=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            limit = time.monotonic() + 20
            while p.poll() is None and time.monotonic() < limit:
                if any(self.root.glob(".wsl-turbo-*.partial/sub")):
                    os.killpg(p.pid, signal.SIGINT)
                    break
                time.sleep(0.005)
            out, err = p.communicate(timeout=20)
            self.assertEqual(p.returncode, 130, err)
            self.assertEqual(out, b"")
            self.assertIn(b"cancelled", err)
            self.assertNotIn(b"Traceback", err)
            self.assertIn(self.staged().name.encode(), err)
        self.assertEqual(inventory(self.src), before)
        self.assertFalse(self.dst.exists())

    def test_persistent_lock_or_clean_publication(self):
        def hook(n):
            if n == 1:
                f = (self.staged() / "sub/file").open("rb")
                self.addCleanup(f.close)
        watcher = self.check_exchange(hook)
        self.assertEqual(watcher.commits, 5)
        self.assertFalse(self.dst.exists())
        self.assertEqual(inventory(self.src), inventory(self.staged()))

    def test_late_competitor(self):
        def hook(n):
            self.dst.mkdir()
            (self.dst / "mine").write_bytes(b"other")
        self.assertEqual(self.check_exchange(hook).commits, 1)
        self.assertEqual(list(self.dst.iterdir()), [self.dst / "mine"])
        self.assertEqual((self.dst / "mine").read_bytes(), b"other")

    def test_unexpected_staged_file(self):
        def hook(n):
            (self.staged() / "keep").write_bytes(b"not ours")
        self.check_exchange(hook)
        self.assertFalse(self.dst.exists())
        self.assertEqual((self.staged() / "keep").read_bytes(), b"not ours")

    def test_new_source_entry(self):
        os.utime(self.src / "fast", (STAMP, STAMP))
        initial = (self.src / "fast").stat()
        def hook(n):
            (self.src / "fast/late").write_bytes(b"not in plan")
            os.utime(self.src / "fast", ns=(initial.st_atime_ns, initial.st_mtime_ns))
        self.check_exchange(hook)
        self.assertFalse(self.dst.exists())
        self.assertEqual((self.src / "fast/late").read_bytes(), b"not in plan")

    def test_native_failure_cannot_replay(self):
        def fail(job, mode, tasks):
            self.assertEqual(set(tasks), {"sub"})
            Path(job.stage, "partial").write_bytes(b"prefix")
            raise OSError("native copy failed")
        with patch.object(TreeExchange, "run_native", fail), patch("transfer.native") as retry, \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main("cp", ["-a", str(self.src), str(self.dst)]), 1)
            retry.assert_not_called()
            self.assertIn("native copy failed", err.getvalue())
        self.assertFalse(self.dst.exists())
        self.assertEqual((self.staged() / "partial").read_bytes(), b"prefix")

    def test_cancel_before_native(self):
        for opt in ("-r", "-a"):
            payload = plan("cp", [opt, str(self.src), str(self.dst)])[1]
            with helper(payload) as p:
                name, fast, native, tasks, _ = read_plan(response(p), p.stdout)
                self.assertEqual((fast, native, set(tasks)), (66, 1, {"sub"}))
                self.assertEqual(set(self.root.iterdir()), {self.src})
                self.assertIn(b"1223", advance(p, b"N"))
            self.assertFalse((self.root / name).exists())
            self.assertFalse(self.dst.exists())

    def test_cancel_windows_only_tree(self):
        payload = plan("cp", ["-r", str(self.src/"fast"), str(self.dst)])[1]
        with helper(payload) as p:
            name = read_plan(response(p), p.stdout)[0]
            self.assertEqual(advance(p), CONTINUE)
            self.assertFalse(self.dst.exists())
            self.assertIn(b"1223", advance(p, b"N"))
        self.assertFalse((self.root / name).exists())
        self.assertFalse(self.dst.exists())

    def test_competitor_in_staging_directory(self):
        # The directory itself belongs to the worker. An entry created by
        # someone else must neither be overwritten nor removed on failure.
        payload = plan("cp", ["-r", str(self.src / "fast"), str(self.dst)])[1]
        with helper(payload) as p:
            name = read_plan(response(p), p.stdout)[0]
            self.assertEqual(advance(p), CONTINUE)
            stage = self.root / name
            collision = next(stage / k for k in self.data if not (stage / k).exists())
            collision.write_bytes(b"theirs")
            line = advance(p)
            while line == CONTINUE:
                line = advance(p)
            self.assertRegex(line, rb"^WT6 ERROR (80|183) copy\n$")
        self.assertFalse(self.dst.exists())
        self.assertEqual(list(stage.iterdir()), [collision])
        self.assertEqual(collision.read_bytes(), b"theirs")
        self.assertTrue(all((self.src / "fast" / k).read_bytes() == v for k, v in self.data.items()))

    def test_competitor_before_gnu(self):
        original = TreeExchange.run_native
        def compete(job, mode, tasks):
            Path(job.stage, "sub").write_bytes(b"keep")
            return original(job, mode, tasks)
        with patch.object(TreeExchange, "run_native", compete):
            self.assertEqual(self.check_exchange(lambda _: None).commits, 0)
        self.assertFalse(self.dst.exists())
        self.assertEqual((self.staged() / "sub").read_bytes(), b"keep")

    def test_malformed_native_list(self):
        stage = b".wsl-turbo-" + b"b" * 32 + b".partial\0"
        for paths in [(b"d../else",), (b"d/else",), (b"dx\\else",), (b"fx/./z",),
                      (b"d",), (b"d-1", b"d-1"), (b"dsub", b"fsub/file"), (b"slink",)]:
            body = stage + b"".join(p+b"\0"+b"10\0" for p in paths)
            line = f"WT6 PLAN 64 1 {len(paths)} {len(body)}\n".encode()
            with self.subTest(paths=paths), self.assertRaises(Unsupported):
                read_plan(line, io.BytesIO(body))


if __name__ == "__main__":
    unittest.main()

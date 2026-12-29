"""Exercise the write boundary, race handling and interrupted transfers."""
from contextlib import contextmanager, redirect_stderr
import io
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from transfer_support import MIB, fixture, make_file, make_flat, digest
from routing import Unsupported, binary, standard_mount
from transfer import READY, CONTINUE, DONE, arguments, exchange, main, plan
from copytree import read_plan


def response(proc):
    assert select.select([proc.stdout], [], [], 15)[0], "transfer helper timeout"
    return proc.stdout.readline(96)


def advance(proc, action=b"G"):
    proc.stdin.write(action)
    proc.stdin.flush()
    return response(proc)


@contextmanager
def helper(request):
    with subprocess.Popen([binary("transfer"), "--protocol-1"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            view = memoryview(request)
            while view:
                view = view[proc.stdin.write(view):]
            yield proc
        finally:
            proc.stdin.close()
            proc.wait(timeout=15)


class Protocol(unittest.TestCase):
    def test_parser(self):
        self.assertEqual(arguments("cp", ["-r", "--", "-folder", "new"]),
                         (True, ["-folder"], "new"))
        self.assertEqual(arguments("cp", ["--", "one", "two", "out"]),
                         (False, ["one", "two"], "out"))
        for option in ("-a", "--archive"):
            self.assertEqual(arguments("cp", [option, "dir", "out"]), (True, ["dir"], "out"))
        for args in (["-r", "dir1", "dir2", "out"], ["-a", "dir", "dir2", "dst"],
                     ["--no-clobber", "a", "b"], ["-Lr", "a", "b"], ["-i", "a", "b"],
                     ["a", "-p", "b"], ["--reflink", "a", "b"], ["-t", "d", "a"],
                     ["a", ""], ["a"], [], ["a"] * 8194):
            with self.subTest(args=args[:3]), self.assertRaises(Unsupported):
                arguments("cp", args)
        self.assertEqual(len(arguments("mv", ["x"] * 64 + ["dest"])[1]), 64)
        for words in (["a", "b"], ["a"] * 64, ["-f"] + ["a"] * 66):
            with self.assertRaises(Unsupported):
                arguments("mv", words)

    def test_replay_requires_clean_preflight_skip(self):
        for result, output, allowed in (
                (125, b"WT5 SKIP 5 0\n", True), (1, b"WT5 SKIP 5 0\n", False),
                (125, b"WT5 SKIP 5 1\n", False), (125, b"WT5 SKIP 5 0\nbad", False),
                (125, READY + b"WT5 SKIP 5 0\n", False), (0, b"", False),
                (1, READY + CONTINUE + b"WT5 ERROR 183 3\n", False),
                (125, READY + DONE, False), (1, b"WT5 ERROR 80 0\n", False)):
            proc = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(output),
                                   wait=lambda: result)
            with self.subTest(output=output, result=result), redirect_stderr(io.StringIO()):
                self.assertEqual(exchange(proc, "mv", "move", b"request"), None if allowed else 1)
                if allowed:
                    self.assertEqual(proc.stdin.getvalue(), b"request")

    def test_invalid_manifest(self):
        for body in (b"WT5.3\0invalid\0", b"old\0", b"WT5.3\0copy\0?\0"):
            with helper(struct.pack("<I", len(body)) + body) as proc:
                self.assertTrue(response(proc).startswith(b"WT5 SKIP "))
                self.assertEqual(proc.wait(timeout=5), 125)

    def test_mount_compatibility(self):
        # Emulate a different WSL mount without changing /etc/wsl.conf or
        # requiring access to a second filesystem.
        normal = r"17 1 0:23 / /mnt/d rw - 9p D:\134 rw,aname=drvfs"
        with patch("routing.open", return_value=io.StringIO(normal), create=True):
            self.assertEqual(standard_mount("d", default_modes=True), "17")
        for data in (normal.replace(" 9p ", " virtiofs "), normal + ";metadata",
                     normal + ";umask=022", normal + ",noexec",
                     normal + "\n" + normal.replace("/mnt/d ", "/mnt/d/other ")):
            with self.subTest(data=data), patch("routing.open", return_value=io.StringIO(data),
                                                create=True), self.assertRaises(Unsupported):
                standard_mount("d", default_modes=True)

    def test_missing_interop_keeps_native_cp(self):
        with fixture() as root:
            original = make_flat(root / "src", 40)
            for opt in ("-r", "-a"):
                args = [opt, str(root / "src"), str(root / "out")]
                with patch.dict(os.environ, WSL_INTEROP=""), \
                        patch("transfer.subprocess.Popen") as start, \
                        patch("transfer.native", side_effect=Unsupported) as native:
                    with self.assertRaises(Unsupported):
                        main("cp", args)
                    start.assert_not_called()
                    native.assert_called_once_with("cp", args)
            self.assertEqual(list(root.iterdir()), [root / "src"])
            self.assertEqual({p.name: p.read_bytes() for p in (root / "src").iterdir()}, original)

    def test_changed_drive_inode_convention(self):
        with fixture() as root:
            make_flat(root / "src", 40)
            args = ["-a", str(root / "src"), str(root / "out")]
            fields = plan("cp", args)[1][4:].split(b"\0")
            self.assertEqual(fields[:2], [b"WT6.0", b"archive"])
            for idx in (3, 5):  # Linux drive root inode for source and destination.
                changed = fields.copy()
                changed[idx] = str(int(fields[idx]) + 1).encode()
                data = b"\0".join(changed)
                with helper(struct.pack("<I", len(data)) + data) as proc:
                    self.assertRegex(response(proc), rb"^WT5 SKIP \d+ 0\n$")
                    self.assertEqual(proc.wait(timeout=5), 125)
                self.assertEqual(list(root.iterdir()), [root / "src"])

    def test_respect_shell_policy(self):
        with fixture(reserve=24 * MIB) as root:
            make_file(root / "src", 16 * MIB)
            args = [str(root / "src"), str(root / "dst")]
            self.assertEqual(plan("cp", args)[0], "copy")
            with patch("transfer.resource.getrlimit", return_value=(1024, 1024)):
                with self.assertRaises(Unsupported):
                    plan("cp", args)
            with patch.dict(os.environ, POSIXLY_CORRECT="1"):
                with self.assertRaises(Unsupported):
                    plan("cp", args)
            with patch("transfer.shutil.which", return_value="/usr/local/bin/custom-copy"):
                with self.assertRaises(Unsupported):
                    plan("cp", args)
            self.assertFalse((root / "dst").exists())

    def test_selected_program_from_bash(self):
        with fixture(reserve=24 * MIB) as root:
            make_file(root / "src", 16 * MIB)
            args = [str(root / "src"), str(root / "dst")]
            with patch.dict(os.environ, {"WSL_TURBO_PROGRAM": "/usr/bin/cp"}), \
                    patch("transfer.shutil.which", side_effect=AssertionError("PATH lookup")):
                self.assertEqual(plan("cp", args)[0], "copy")
            for program in ("/bin/echo", "cp"):
                with self.subTest(program=program), \
                        patch.dict(os.environ, {"WSL_TURBO_PROGRAM": program}), \
                        self.assertRaises(Unsupported):
                    plan("cp", args)
            self.assertFalse((root / "dst").exists())

    def test_selected_program_for_system_fallback(self):
        from routing import system as route_system
        with patch.dict(os.environ, {"WSL_TURBO_PROGRAM": "/usr/bin/cp"}), \
                patch("routing.os.execv") as execv:
            route_system("cp", ["a", "b"])
            execv.assert_called_once_with("/usr/bin/cp", ["cp", "a", "b"])
        with patch.dict(os.environ, {}, clear=True), \
                patch("routing.os.execvp") as execvp:
            route_system("cp", ["a", "b"])
            execvp.assert_called_once_with("cp", ["cp", "a", "b"])


class Interruptions(unittest.TestCase):
    def setUp(self):
        context = fixture(reserve=96 * MIB)
        self.root = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.src = self.root / "flat"
        self.dst = self.root / "out"
        self.dst.mkdir()

    def batch(self, command):
        data = make_flat(self.src, 70)
        ids = {name: (self.src / name).stat().st_ino for name in data}
        args = [*(str(self.src / name) for name in data), str(self.dst)]
        return data, ids, plan(command, args)[1]

    def check_batch(self, data, ids, count, move):
        for i, (name, content) in enumerate(data.items()):
            src, dst = self.src / name, self.dst / name
            if i < count:
                self.assertEqual(dst.read_bytes(), content)
                self.assertEqual(dst.stat().st_ino == ids[name], move)
            if move and i < count:
                self.assertFalse(src.exists())
            else:
                self.assertEqual(src.stat().st_ino, ids[name])
                self.assertEqual(src.read_bytes(), content)
        self.assertFalse(list(self.root.rglob(".wsl-turbo-*.tmp")))

    def test_no_write_without_confirmation(self):
        data, ids, request = self.batch("mv")
        with helper(request) as proc:
            self.assertEqual(response(proc), READY)
            self.assertEqual(list(self.dst.iterdir()), [])
            self.assertTrue(advance(proc, b"N").startswith(b"WT5 ERROR "))
            self.assertEqual(proc.wait(timeout=5), 1)
        self.check_batch(data, ids, 0, True)
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_drive_root_as_target_preflight_only(self):
        drive = Path(*self.root.parts[:3])
        if not os.access(drive, os.W_OK | os.X_OK):
            self.skipTest("drive root is not writable by this user")
        src = self.root / (self.root.name + ".bin")
        make_file(src, 16 * MIB)
        dest = drive / src.name
        self.assertFalse(dest.exists())
        request = plan("cp", [str(src), str(drive) + "/"])[1]
        # Exercise handle validation at a real drive root, but always decline
        # the write. There must never be any test output outside the fixture.
        with helper(request) as proc:
            self.assertEqual(response(proc), READY)
            self.assertEqual(advance(proc, b"N"), b"WT5 ERROR 1223 0\n")
        self.assertFalse(dest.exists())

    def test_replaced_source_id(self):
        data, ids, request = self.batch("mv")
        src = self.src / next(iter(data))
        src.rename(self.root / "original")
        src.write_bytes(b"new occupant")
        with helper(request) as proc:
            self.assertEqual(response(proc), b"WT5 ERROR 1006 0\n")
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(src.read_bytes(), b"new occupant")
        self.assertEqual((self.root / "original").stat().st_ino, ids[src.name])

    def test_reject_ambiguous_components(self):
        data, ids, request = self.batch("mv")
        names = list(data)
        for bad in (b"..", b"bad\\leaf", b"illegal:stream", b"NUL.txt", b"end."):
            body = request[4:].replace(names[0].encode() + b"\0", bad + b"\0")
            with helper(struct.pack("<I", len(body)) + body) as proc:
                self.assertTrue(response(proc).startswith(b"WT5 SKIP "))
        self.check_batch(data, ids, 0, True)
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_replaced_target_directory_id(self):
        data, ids, request = self.batch("mv")
        self.dst.rename(self.root / "old")
        self.dst.mkdir()
        with helper(request) as proc:
            self.assertEqual(response(proc), b"WT5 ERROR 1006 0\n")
        self.assertEqual(list(self.dst.iterdir()), [])
        self.check_batch(data, ids, 0, True)

    def test_existing_after_plan(self):
        data, ids, request = self.batch("mv")
        collision = self.dst / list(data)[10]
        collision.write_bytes(b"keep")
        with helper(request) as proc:
            self.assertEqual(response(proc), b"WT5 ERROR 80 0\n")
        self.check_batch(data, ids, 0, True)
        self.assertEqual(list(self.dst.iterdir()), [collision])
        self.assertEqual(collision.read_bytes(), b"keep")

    def test_fallback_after_late_collision(self):
        data, ids, _ = self.batch("mv")
        names = list(data)
        # The read-only source makes the Windows helper decline this batch.
        # Create a destination after Linux's initial check but before the skip.
        blocked = self.src / names[0]
        blocked.chmod(0o444)
        self.addCleanup(blocked.chmod, 0o666)
        collision = self.dst / names[-1]
        popen = subprocess.Popen

        def start(*args, **kwargs):
            collision.write_bytes(b"keep")
            return popen(*args, **kwargs)

        args = [*(str(self.src / name) for name in names), str(self.dst)]
        with patch("transfer.subprocess.Popen", side_effect=start), patch("transfer.native") as retry, \
             redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main("mv", args), 1)
            retry.assert_not_called()
        self.assertIn("changed during preflight", errors.getvalue())
        self.assertEqual(collision.read_bytes(), b"keep")
        self.check_batch(data, ids, 0, True)

    def test_fallback_after_source_replacement(self):
        data, _, _ = self.batch("cp")
        names = list(data)
        blocked = self.src / names[0]
        blocked.chmod(0o444)
        self.addCleanup(blocked.chmod, 0o666)
        changed = self.src / names[-1]
        saved = self.root / "saved"
        popen = subprocess.Popen

        def start(*args, **kwargs):
            changed.rename(saved)
            changed.write_bytes(b"new occupant")
            return popen(*args, **kwargs)

        args = [*(str(self.src / name) for name in names), str(self.dst)]
        with patch("transfer.subprocess.Popen", side_effect=start), patch("transfer.native") as retry, \
             redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main("cp", args), 1)
            retry.assert_not_called()
        self.assertIn("changed during preflight", errors.getvalue())
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(changed.read_bytes(), b"new occupant")
        self.assertEqual(saved.read_bytes(), data[names[-1]])

    def test_move_conflict_after_confirmation(self):
        data, ids, request = self.batch("mv")
        collision = self.dst / list(data)[3]
        with helper(request) as proc:
            self.assertEqual(response(proc), READY)
            collision.write_bytes(b"do not replace")
            self.assertRegex(advance(proc), rb"^WT5 ERROR (80|183) 3\n$")
            self.assertEqual(proc.wait(timeout=5), 1)
        self.assertEqual(collision.read_bytes(), b"do not replace")
        self.assertEqual(len(list(self.dst.iterdir())), 4)
        self.check_batch(data, ids, 3, True)

    def test_copy_conflict_after_confirmation(self):
        data, ids, request = self.batch("cp")
        collision = self.dst / list(data)[2]
        with helper(request) as proc:
            self.assertEqual(response(proc), READY)
            collision.write_bytes(b"do not replace")
            self.assertRegex(advance(proc), rb"^WT5 ERROR (80|183) 2\n$")
        self.assertEqual(collision.read_bytes(), b"do not replace")
        self.assertEqual(len(list(self.dst.iterdir())), 3)
        self.check_batch(data, ids, 2, False)

    def test_interrupted_batch(self):
        data, ids, request = self.batch("mv")
        with helper(request) as proc:
            self.assertEqual(response(proc), READY)
            self.assertEqual(advance(proc), CONTINUE)
            self.assertEqual(advance(proc, b"N"), b"WT5 ERROR 1223 32\n")
        self.check_batch(data, ids, 32, True)
        self.assertEqual(len(list(self.dst.iterdir())), 32)

    def test_tree_collision(self):
        data = make_flat(self.src, 70)
        target = self.dst / "copy"
        request = plan("cp", ["-r", str(self.src), str(target)])[1]
        with helper(request) as proc:
            name, count, native, tasks, _ = read_plan(response(proc), proc.stdout)
            self.assertEqual((count, native, tasks), (70, 0, {}))
            self.assertFalse((self.dst / name).exists())
            self.assertEqual(advance(proc), CONTINUE)
            self.assertFalse(target.exists())
            self.assertEqual(len(list((self.dst / name).iterdir())), 31)
            target.mkdir()
            collision = target / "keep.txt"
            collision.write_bytes(b"keep")
            line = advance(proc)
            while line == CONTINUE:
                line = advance(proc)
            self.assertRegex(line, rb"^WT6 COMMIT \d+\n$")
            # Even a controller that missed the collision cannot overwrite it.
            self.assertRegex(advance(proc), rb"^WT6 ERROR (5|80|183) publish\n$")
        self.assertEqual(collision.read_bytes(), b"keep")
        self.assertEqual(list(target.iterdir()), [collision])
        self.assertTrue(all((self.src / n).read_bytes() == data[n] for n in data))
        self.assertFalse(list(self.root.rglob(".wsl-turbo-*.tmp")))

    def test_interrupted_large_copy(self):
        source = self.root / "source.bin"
        original = make_file(source, 33 * MIB)
        item = self.dst / "target.bin"
        request = plan("cp", [str(source), str(item)])[1]
        with helper(request) as proc:
            self.assertEqual(response(proc), READY)
            self.assertEqual(advance(proc), CONTINUE)
            self.assertFalse(item.exists())
            proc.stdin.close()  # Controller exits while the helper has a private partial copy.
            self.assertTrue(response(proc).startswith(b"WT5 ERROR "))
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(digest(source), original)


if __name__ == "__main__":
    unittest.main()

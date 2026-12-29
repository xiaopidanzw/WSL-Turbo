"""Read-only protocol tests. Both the native rm and Windows worker are doubles."""
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import remove
from routing import Unsupported


class Arguments(unittest.TestCase):
    def test_shell_filter(self):
        # Invoke the predicate directly, never rm, even for malformed inputs.
        script = r'''
            source "$0"
            ! _wsl_turbo_rm_candidate -rf backup || exit 1
            export WSL_TURBO_ENABLE_RM=1
            _wsl_turbo_rm_candidate -rf -- -backup || exit 2
            _wsl_turbo_rm_candidate --force --recursive backup || exit 3
            _wsl_turbo_rm_candidate -R -f -- backup || exit 4
            ! _wsl_turbo_rm_candidate -r -f || exit 5
            ! _wsl_turbo_rm_candidate -rf one two || exit 6
            ! _wsl_turbo_rm_candidate -f one || exit 7
            ! _wsl_turbo_rm_candidate -rf -i || exit 8
            ! _wsl_turbo_rm_candidate -rf -- || exit 9
            ! _wsl_turbo_rm_candidate -rf "" || exit 10
            export WSL_TURBO_DISABLE_TRANSFERS=1
            ! _wsl_turbo_rm_candidate -rf backup || exit 11
        '''
        subprocess.run(["bash", "--noprofile", "--norc", "-uc", script, str(ROOT / "shell/du.bash")],
                       check=True, env={"PATH": "/usr/bin:/bin"})

    def test_exact_flags(self):
        for flags in ("-fr", "-rf", "-Rf", "-fR", "-r -f", "-f -R",
                      "--recursive --force", "--force -r", "-f --recursive"):
            self.assertEqual(remove.operand(flags.split() + ["./folder"]), "./folder")
            self.assertEqual(remove.operand(flags.split() + ["--", "-two words"]), "-two words")

    def test_native_only(self):
        for args in ([], ["-rf"], ["-rf", "--"], ["-rf", ""], ["-rf", "a", "b"],
                     ["--", "-rf", "a"], ["-rf", "--", "a", "b"], ["-rf", "-file"],
                     ["-rf", "x", "-i"], ["--recursive", "--force", "--", "a", "b"]):
            with self.assertRaises(Unsupported):
                remove.operand(args)
        for flag in ("-i", "-I", "-r", "-f", "-d", "-rfi", "-rvf", "--interactive",
                     "--no-preserve-root", "--one-file-system", "--version", "--help"):
            with self.assertRaises(Unsupported):
                remove.operand([flag, "x"])

    def test_alias_and_function(self):
        for before, expected in (("alias rm='rm -i'", "! declare -F rm"),
                                 ("function rm { echo CUSTOM; }", '[[ $(rm) == CUSTOM ]]'),
                                 (":", "declare -F rm")):
            script = before + '\nsource "$0" && ' + expected
            subprocess.run(["bash", "--noprofile", "--norc", "-c", script, str(ROOT / "shell/du.bash")],
                           check=True, capture_output=True, env={"PATH": "/usr/bin:/bin"})


class Admission(unittest.TestCase):
    def setUp(self):
        self.enter(patch.dict(os.environ, {}, clear=True))
        self.enter(patch.object(remove.shutil, "which", return_value="/usr/bin/rm"))
        for name in ("geteuid", "getegid"):
            self.enter(patch.object(os, name, return_value=1000))
        self.enter(patch.object(os, "getcwd", return_value="/mnt/d/project/src"))
        self.flags = SimpleNamespace(f_flag=0)
        self.enter(patch.object(os, "statvfs", return_value=self.flags))
        self.access = self.enter(patch.object(os, "access", return_value=True))

        def folder(n):
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=1000, st_gid=1000,
                                   st_dev=11, st_ino=n, st_ctime_ns=12, st_mtime_ns=15)

        self.target = folder(104)
        self.path = "/mnt/d/project/备份 1"
        mapping = [("", "/mnt/d", folder(102)), ("project", "/mnt/d/project", folder(103)),
                   ("project/备份 1", self.path, self.target)]
        self.paths = self.enter(patch.object(remove, "windows_paths", return_value=("D", mapping)))
        self.mount = self.enter(patch.object(remove, "standard_mount", return_value="17"))

    def enter(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_frame(self):
        data, ino, *_ = remove.plan(self.path)
        self.paths.assert_called_once_with(["/mnt/d", "/mnt/d/project", self.path], default_modes=True)
        self.assertEqual(ino, 104)
        self.assertEqual(struct.unpack("<I", data[:4]), (len(data) - 4,))
        self.assertEqual(data[4:].decode().split("\0"),
                         ["WR1", "D", "102", "project", "103", "备份 1", "104", ""])

    def test_selected_program_from_bash(self):
        for variable in ("WSL_TURBO_RM_PROGRAM", "WSL_TURBO_PROGRAM"):
            with self.subTest(variable=variable), \
                    patch.dict(os.environ, {variable: "/usr/bin/rm"}), \
                    patch.object(remove.shutil, "which",
                                 side_effect=AssertionError("PATH lookup")):
                data, ino, *_ = remove.plan(self.path)
                self.assertEqual(ino, 104)
        for program in ("/bin/echo", "rm"):
            with self.subTest(program=program), \
                    patch.dict(os.environ, {"WSL_TURBO_RM_PROGRAM": program}), \
                    self.assertRaises(Unsupported):
                remove.plan(self.path)

    def test_unsafe_paths(self):
        for path in ("/", ".", "..", "/mnt/d", "/mnt/d/", "/mnt/d/project", "/mnt/d/project/src",
                     "/mnt/d/dir/.", "/mnt/d/../d/a", "/mnt/d//a", "/mnt/d/x.", "/mnt/d/x ",
                     "/mnt/d/a:b", "/mnt/d/a\uf023", "/mnt/d/a\\b", "/mnt/d/\n", "/home/a"):
            with self.subTest(path=path), self.assertRaises(Unsupported):
                remove.plan(path)
        self.paths.assert_not_called()

    def test_device_operands_stay_in_wsl(self):
        # A reserved target or ancestor must not become a malformed WR1
        # request. Neither a real Windows process nor rm runs in this test.
        for component in ("CON", "aux.txt", "NuL .log", "prn", "CONIN$", "conout$.tmp",
                          "COM0", "com9.log", "LPT1", "lpt².txt", "COM³", "LPT¹"):
            for path in (f"/mnt/d/project/{component}", f"/mnt/d/{component}/backup"):
                with self.subTest(path=path), self.assertRaises(Unsupported):
                    remove.plan(path)
        self.paths.assert_not_called()
        args = ["-rf", "--", "/mnt/d/aux.txt/backup"]
        with patch.dict(os.environ, WSL_TURBO_ENABLE_RM="1"), \
                patch.object(remove, "binary", return_value="helper"), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("worker launched")), \
                patch.object(remove, "native", return_value=77) as native, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(remove.main([args[-1]], inspect=True), 1)
            native.assert_not_called()
            self.assertEqual(remove.main(args), 77)
            native.assert_called_once_with(args, "/usr/bin/rm")

    def test_similar_names_still_admitted(self):
        drive, (root, parent, _) = self.paths.return_value
        for name in ("auxiliary", "console", ".aux", "COM10.txt", "lpt1a", "file.aux"):
            path = "/mnt/d/project/" + name
            self.paths.return_value = (drive, [root, parent, ("project/" + name, path, self.target)])
            with self.subTest(name=name):
                self.assertEqual(remove.plan(path)[1], self.target.st_ino)

    def test_permissions_and_types(self):
        for key, value in (("st_ino", 102), ("st_ino", 103), ("st_uid", 0), ("st_gid", 10),
                           ("st_mode", stat.S_IFREG), ("st_mode", stat.S_IFLNK),
                           ("st_mode", stat.S_IFDIR | stat.S_ISVTX)):
            with patch.object(self.target, key, value), self.assertRaises(Unsupported):
                remove.plan(self.path)
        self.flags.f_flag = os.ST_RDONLY
        with self.assertRaises(Unsupported):
            remove.plan(self.path)
        self.flags.f_flag = 0
        self.access.return_value = False
        with self.assertRaises(Unsupported):
            remove.plan(self.path)

    def test_mount_refusal(self):
        request = remove.plan(self.path)
        self.mount.return_value = "18"
        self.assertNotEqual(request, remove.plan(self.path))
        self.paths.side_effect = Unsupported
        with self.assertRaises(Unsupported):
            remove.plan(self.path)


class Input(io.BytesIO):
    def close(self):
        self.saved = self.getvalue()
        super().close()


class Worker:
    def __init__(self, output, status):
        self.stdin = Input()
        self.stdout = io.BytesIO(output)
        self.status = status

    def wait(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if not self.stdin.closed:
            self.stdin.close()


class Protocol(unittest.TestCase):
    request = (b"REQUEST", 104, "17", 11, 12, 15)
    ready = b"WR1 READY 104 128\n"
    complete = (ready + b"WR1 CONTINUE 32\nWR1 CONTINUE 64\nWR1 CONTINUE 96\nWR1 DONE 128\n")
    args = ["-rf", "--", "backup"]

    def simulate(self, output, status=0, *, inspect=False, recheck=None, env=None, short=None):
        worker = Worker(output, status)
        if short is not None:
            write = worker.stdin.write
            worker.stdin.write = lambda data: write(data[:-1] if data == short else data)
        settings = {"WSL_TURBO_ENABLE_RM": "1"} if env is None else env
        with patch.dict(os.environ, settings, clear=True), \
                patch.object(remove, "rm_program", return_value="/usr/bin/rm"), \
                patch.object(remove, "plan", side_effect=[self.request, recheck or self.request]), \
                patch.object(remove, "binary", return_value="helper"), \
                patch.object(remove, "native", return_value=77) as native, \
                patch.object(subprocess, "Popen", return_value=worker) as launch, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = remove.main(["backup"] if inspect else self.args, inspect)
            if result == 77:
                native.assert_called_once_with(self.args, "/usr/bin/rm")
            else:
                native.assert_not_called()
            if launch.called:
                self.assertEqual(launch.call_args.args[0],
                                 ["helper", "--check-1" if inspect else "--remove-1"])
                self.assertEqual(launch.call_args.kwargs["bufsize"], 0)
                payload = self.request[0]
                sent = payload[:-1] if payload == short else payload
                self.assertTrue(worker.stdin.saved.startswith(sent))
                return result, worker.stdin.saved[len(sent):]
            return result, None

    def test_disabled(self):
        for env in ({}, {"WSL_TURBO_ENABLE_RM": "0"},
                    {"WSL_TURBO_ENABLE_RM": "1", "WSL_TURBO_DISABLE": "1"},
                    {"WSL_TURBO_ENABLE_RM": "1", "WSL_TURBO_DISABLE_TRANSFERS": "1"}):
            self.assertEqual(self.simulate(self.complete, env=env), (77, None))

    def test_clean_skip_only(self):
        skip = b"WR1 SKIP 50\n"
        self.assertEqual(self.simulate(skip, 125), (77, b""))
        for line, status in ((skip, 0), (skip + b"x", 125), (b"WR1 SKIP 1006\n", 125),
                             (b"WR1 SKIP 13\n", 125),
                             (b"", 125), (b"WR1 ERROR 5 0\n", 1), (b"WR1 SKIP 0\n", 125)):
            self.assertEqual(self.simulate(line, status), (1, b""))

    def test_changed_before_go_or_fallback(self):
        for output, status in ((self.ready, 0), (b"WR1 SKIP 50\n", 125)):
            for changed in ((b"OTHER", 104), (b"REQUEST", 104, "17", 11, 12, 16),
                            (b"REQUEST", 104, "18", 11, 12, 15),
                            Unsupported(), FileNotFoundError()):
                self.assertEqual(self.simulate(output, status, recheck=changed), (1, b""))

    def test_bad_plan(self):
        for line in (b"WR1 READY 105 128\n", b"WR1 READY 104 127\n", b"WR1 READY 104 32769\n",
                     b"WR1 CHECK 104 128\n", b"WR1 DONE 128\n", b"WR1 READY 104 128"):
            self.assertEqual(self.simulate(line), (1, b""))

    def test_no_replay(self):
        for line in (b"WR1 SKIP 50\n", b"WR1 ERROR 32 3\n", b"", b"WR1 CONTINUE 64\n",
                     b"WR1 DONE 128\n", self.ready):
            self.assertEqual(self.simulate(self.ready + line, 125), (1, b"G"))
        self.assertEqual(self.simulate(self.complete, 1), (1, b"GGGG"))
        self.assertEqual(self.simulate(self.complete + b"x"), (1, b"GGGG"))

    def test_short_writes_never_grant_or_retry(self):
        self.assertEqual(self.simulate(b"WR1 SKIP 50\n", 125, short=self.request[0]), (1, b""))
        self.assertEqual(self.simulate(self.complete, short=b"G"), (1, b""))
        self.assertEqual(self.simulate(b"WR1 CHECK 104 128\n", inspect=True,
                                       short=self.request[0]), (1, b""))

    def test_batches(self):
        self.assertEqual(self.simulate(self.complete), (0, b"GGGG"))
        odd = self.complete.replace(b"128", b"129").replace(b"WR1 DONE", b"WR1 CONTINUE 128\nWR1 DONE")
        self.assertEqual(self.simulate(odd), (0, b"GGGGG"))

    def test_inspect_never_removes(self):
        self.assertEqual(self.simulate(b"WR1 CHECK 104 128\n", inspect=True), (0, b""))
        self.assertEqual(self.simulate(self.complete, inspect=True), (1, b""))
        self.assertEqual(self.simulate(b"WR1 SKIP 50\n", 125, inspect=True), (1, b""))
        with patch.object(remove, "binary", side_effect=Unsupported), \
                patch.object(remove, "native") as native, redirect_stdout(io.StringIO()):
            self.assertEqual(remove.main(["backup"], inspect=True), 1)
            native.assert_not_called()

    def test_native_uses_selected_program(self):
        with patch.object(remove.signal, "signal"), \
                patch.object(remove.os, "execv") as execv, \
                patch.object(remove, "trace") as trace:
            remove.native(["-rf", "backup"], "/usr/bin/rm")
            trace.assert_called_once_with("system rm")
            execv.assert_called_once_with("/usr/bin/rm", ["rm", "-rf", "backup"])
        with patch.object(remove.signal, "signal"), \
                patch.object(remove, "system") as system:
            remove.native(["-rf", "backup"], None)
            system.assert_called_once_with("rm", ["-rf", "backup"])


if __name__ == "__main__":
    unittest.main()

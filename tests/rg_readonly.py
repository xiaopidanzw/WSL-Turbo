"""Read-only boundary tests for ripgrep selection, candidate lists and staged output."""
from contextlib import nullcontext
import os
import signal
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import textsearch as search


class RipgrepBoundaries(unittest.TestCase):
    def test_short_write_and_closed_reader(self):
        job = search.Ripgrep.__new__(search.Ripgrep)
        previous = signal.getsignal(signal.SIGPIPE)
        with patch.object(search.os, "write", side_effect=[2, BrokenPipeError()]) as write:
            job.write_result(b"abcdef")
            self.assertEqual([bytes(call.args[1]) for call in write.call_args_list],
                             [b"abcdef", b"cdef"])
        self.assertEqual(signal.getsignal(signal.SIGPIPE), previous)
        # Other errors, such as a full output device, must not be swallowed.
        with patch.object(search.os, "write", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                job.write_result(b"test")
        self.assertEqual(signal.getsignal(signal.SIGPIPE), previous)

    def test_file_and_directory_thresholds(self):
        minimum = search.MIN_BYTES
        for size in (minimum - 1, minimum, minimum + 1):
            info = SimpleNamespace(st_mode=stat.S_IFREG, st_size=size)
            self.assertEqual(search.worth_scanning("file", info), size >= minimum)

        def check(files, dirs, size, expected):
            # Directories exclude the root. Only the last file contributes bytes.
            rows = [SimpleNamespace(path="sub", is_dir=lambda **kw: True) for _ in range(dirs)]
            for i in range(files):
                info = SimpleNamespace(st_size=size if i + 1 == files else 0)
                rows.append(SimpleNamespace(is_dir=lambda **kw: False,
                                            stat=lambda info=info, **kw: info))

            def scan(path):
                return nullcontext(rows if path == "root" else [])

            with patch.object(search.os, "scandir", scan):
                result = search.worth_scanning("root", SimpleNamespace(st_mode=stat.S_IFDIR))
            self.assertEqual(result, expected)

        for case in [(0, 0, 0, False), (24, 0, 0, False), (25, 0, 0, True),
                     (0, 5, 0, False), (0, 6, 0, True), (24, 5, minimum - 1, False),
                     (24, 5, minimum, True), (1, 0, minimum + 1, True)]:
            with self.subTest(case=case):
                check(*case)

    def test_output_limit(self):
        for size in (search.LIMIT - 1, search.LIMIT, search.LIMIT + 1):
            argv = [sys.executable, "-IBS", "-c", f"import sys; sys.stdout.buffer.write(b'x'*{size})"]
            with self.subTest(size=size):
                if size > search.LIMIT:
                    with self.assertRaises(search.ResultTooLarge):
                        search.capture(argv)
                else:
                    self.assertEqual(len(search.capture(argv)), size)

    def verify(self, linux, windows, ordered=False):
        job = search.Ripgrep.__new__(search.Ripgrep)
        job.operands, job.single, job.ordered = ["."], False, ordered
        job.root, job.source, job.prefix = "D:/test", b"D:/test/", b"./"
        with patch.object(search, "capture", side_effect=[linux, windows]):
            job.verify_files([], [], "")
        return job

    def test_candidate_limits(self):
        for count in (199999, 200000, 200001):
            linux = b"".join(f"./{i}\0".encode() for i in range(count))
            windows = linux.replace(b"./", b"D:/test/")
            with self.subTest(count=count):
                if count > 200000:
                    with self.assertRaises(search.Unsupported):
                        self.verify(linux, windows)
                else:
                    self.assertEqual(len(self.verify(linux, windows).allowed), count)

    def test_names_order_and_membership(self):
        linux = b"./a\0./b\0"
        reverse = b"D:/test/b\0D:/test/a\0"
        job = self.verify(linux, reverse)
        self.assertEqual(job.path(b"D:/test/a"), b"./a")
        with self.assertRaises(search.Unsupported):
            job.path(b"D:/test/new")
        with self.assertRaises(search.Unsupported):
            self.verify(linux, reverse, ordered=True)
        for invalid in (b"D:/test/a\0D:/test/c\0", b"D:/test/a\0D:/test/a\0",
                        b"D:/test/a\0D:/test/../b\0", reverse[:-1]):
            with self.subTest(invalid=invalid), self.assertRaises(search.Unsupported):
                self.verify(linux, invalid)
        name = "资料/目录 名".encode()
        job = self.verify(b"./" + name + b"\0", b"D:/test/" + name + b"\0", ordered=True)
        self.assertEqual(job.path(b"D:/test/" + name), b"./" + name)


if __name__ == "__main__":
    unittest.main()

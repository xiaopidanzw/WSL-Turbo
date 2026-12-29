"""Read-only regression tests for binary grep. No on-disk fixtures."""
import os
import stat
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(ROOT, "src"))
import textsearch as search
from routing import Unsupported


def job(count, prefix=""):
    obj = search.Grep.__new__(search.Grep)
    obj.drive, obj.exe, obj.pattern = "D", "grep.exe", "main"
    obj.native_flags, obj.ignore_binary = "-FHnI", True
    labels = [f"{prefix}item-{i}".encode() for i in range(count)]
    obj.candidates = {b"D:/work/" + label: label for label in labels}
    return obj


def verified(labels, default_modes):
    assert default_modes
    return "D", [("", name, SimpleNamespace(st_mode=stat.S_IFREG)) for name in labels]


class BinaryRecheck(unittest.TestCase):
    def test_count_boundary_and_order(self):
        for count in (1, 15, 16, 17, 63, 64, 65, 73, 96, 97, 128, 129, 340):
            with self.subTest(count=count):
                g = job(count)
                g.native_flags = "-FHn"
                g.candidates[b"D:/work/text"] = b"text"
                files = set(g.candidates) - {b"D:/work/text"}
                batches = []

                def review(args, stderr_only):
                    self.assertTrue(stderr_only)
                    self.assertEqual(args[:4], ["grep", "-FHn", "--", "main"])
                    batches.append(len(args) - 4)
                    return b"".join(os.fsencode(path) + b"\n" for path in args[4:])

                with patch.object(search, "windows_paths", verified), patch.object(search, "capture", review):
                    g.recheck_binary(files)
                limit = search.RECHECK_BATCH
                self.assertCountEqual(batches, [min(limit, count - i) for i in range(0, count, limit)])
                self.assertEqual(g.diagnostics, b"".join(f"item-{i}\n".encode() for i in range(count)))

    def test_byte_budget_and_silent_review(self):
        g = job(64, "子目录/" * 100)
        paths = []
        for labels in g.binary_batches(set(g.candidates)):
            self.assertLess(len(labels), search.RECHECK_BATCH)
            self.assertLessEqual(sum(2 * len(x.encode()) + 14 for x in labels), search.PATH_BUDGET)
            paths.extend(os.fsencode(x) for x in labels)
        self.assertEqual(paths, list(g.candidates.values()))
        with patch.object(search, "windows_paths", verified), patch.object(search, "capture", return_value=b"") as read:
            g.recheck_binary(set(g.candidates))
            self.assertGreater(read.call_count, 1)
        self.assertFalse(g.diagnostics)

    def test_no_partial_diagnostics_on_later_failure(self):
        for last in (Unsupported(), b"too long"):
            with self.subTest(last=type(last).__name__):
                g = job(search.RECHECK_BATCH * search.RECHECK_WORKERS + 1)
                replies = [b"x"] * search.RECHECK_WORKERS + [last]
                with patch.object(search, "windows_paths", verified), patch.object(search, "LIMIT", 10), \
                     patch.object(search, "capture", side_effect=replies):
                    with self.assertRaises(Unsupported):
                        g.recheck_binary(set(g.candidates))
                self.assertFalse(g.diagnostics)

    def test_reject_wrong_drive_in_second_batch(self):
        g = job(search.RECHECK_BATCH + 1)
        def route(labels, default_modes):
            return verified(labels, default_modes) if labels[0] == "item-0" else ("C", [])
        with patch.object(search, "windows_paths", route), \
             patch.object(search, "capture", return_value=b"first") as read:
            with self.assertRaises(Unsupported):
                g.recheck_binary(set(g.candidates))
            self.assertEqual(read.call_count, 1)
            self.assertFalse(g.diagnostics)

    def test_early_nuls_only_for_ignore_binary(self):
        g = job(5)
        names = list(g.candidates)
        report = bytearray(
            names[0] + b"\x000:MZ\0other\n" +
            names[1] + b"\x000:" + b"x" * 511 + b"\0\n" +
            names[2] + b"\x000:" + b"x" * 512 + b"\0\n" +
            names[3] + b"\x008:\0late\n")
        with patch.object(search, "capture", return_value=report):
            self.assertEqual(g.find_binary("/"), (set(names[:4]), set(names[2:4])))
        g.ignore_binary = False
        with patch.object(search, "capture", return_value=b"\0".join(names[:4]) + b"\0"):
            self.assertEqual(g.find_binary("/"), (set(names[:4]), set(names[:4])))

    def test_probe_bound_and_untrusted_output(self):
        g = job(1)
        name = next(iter(g.candidates))
        with patch.object(search, "capture", side_effect=[search.ResultTooLarge(), name + b"\0"]):
            self.assertEqual(g.find_binary("/"), ({name}, {name}))
        for row in (b"unknown\x000:\0data\n", name + b"\x000:no nul\n", name + b"\x00xyz:\0\n",
                    name + b"\x000:\0truncated", name + b"\x000\0\n"):
            with patch.object(search, "capture", return_value=row):
                with self.assertRaises(Unsupported):
                    g.find_binary("/")
        special = b"D:/work/a\nb:c"
        self.assertEqual(list(g.first_nul_lines(special + b"\x000:\0data\n")), [(special, True)])

    def test_native_text_still_forces_fallback(self):
        with self.assertRaises(Unsupported):
            search.capture(["grep", "-F", "--", "class Grep", os.path.join(ROOT, "src/textsearch.py")],
                           stderr_only=True)


if __name__ == "__main__":
    unittest.main()

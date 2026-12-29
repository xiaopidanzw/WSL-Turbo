"""Exercise the installer in temporary homes. The fake helpers are never executed."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import package_release as release


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.home = base / "home"
        self.home.mkdir()
        self.rc = self.home / ".bashrc"
        self.original = b"# user settings\nalias ll='ls -l'\n"
        self.rc.write_bytes(self.original)
        self.app = base / "Tools 'n' 工作"
        self.build = base / "build"
        self.build.mkdir()
        lines = []
        for name in release.HELPERS:
            data = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86" + name.encode()
            (self.build / name).write_bytes(data)
            lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
        (self.build / release.MANIFEST).write_bytes("".join(lines).encode())

        sources = {"setup.py": (ROOT / "setup.py").read_bytes()}
        for folder, pattern in (("src", "*.py"), ("shell", "*.bash")):
            for path in (ROOT / folder).glob(pattern):
                sources[path.relative_to(ROOT).as_posix()] = path.read_bytes()
        archive = release.package(sources | release.helpers(self.build), base / "dist")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual((archive.parent / (archive.name + ".sha256")).read_text(),
                         f"{digest}  {archive.name}\n")
        with zipfile.ZipFile(archive) as z:
            z.extractall(self.app)
        self.bin = self.app / "bin"
        for name in release.HELPERS:
            (self.bin / name).chmod(0o755)  # Python extractall does not restore executable bits.
        self.manifest = self.bin / release.MANIFEST
        self.info = self.app / "RELEASE.json"

    def setup_command(self, action="install", success=True):
        result = subprocess.run([sys.executable, "-IBS", "setup.py", action], cwd=self.app,
                                env=dict(os.environ, HOME=str(self.home)), capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(result.returncode, 0 if success else 1, result)
        if not success:
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(self.rc.read_bytes(), self.original)
            self.assertEqual(list(self.home.iterdir()), [self.rc])
        return result

    def test_install_reinstall_move_and_uninstall(self):
        self.assertIn("SHA-256 OK", self.setup_command().stdout)
        saved = self.rc.read_bytes()
        self.assertTrue(saved.startswith(self.original))
        self.assertEqual(saved.count(b"# >>> WSL Turbo du >>>"), 1)
        self.assertIn("No changes needed", self.setup_command().stdout)
        self.assertEqual(self.rc.read_bytes(), saved)
        backups = list(self.home.glob(".bashrc.wsl-turbo-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), self.original)
        old = self.app
        self.app = old.parent / "new version"
        shutil.copytree(old, self.app)
        self.setup_command()
        self.assertIn(str(self.app).encode(), self.rc.read_bytes())
        self.assertNotIn(old.name.encode(), self.rc.read_bytes())
        self.assertEqual(self.rc.read_bytes().count(b"# >>> WSL Turbo du >>>"), 1)
        # A broken installation must still be removable.
        (self.app / "bin" / release.MANIFEST).unlink()
        self.setup_command("uninstall")
        self.assertEqual(self.rc.read_bytes(), self.original)

    def test_every_helper_checked_before_writes(self):
        for name in release.HELPERS:
            with self.subTest(helper=name):
                path = self.bin / name
                data = path.read_bytes()
                path.write_bytes(data + b"changed")
                self.assertIn(name, self.setup_command(success=False).stderr)
                path.unlink()
                self.assertIn(name, self.setup_command(success=False).stderr)
                path.write_bytes(data)
                path.chmod(0o755)

    def test_missing_or_damaged_metadata(self):
        for path in (self.manifest, self.info):
            data = path.read_bytes()
            path.unlink()
            self.setup_command(success=False)
            path.write_bytes(b"invalid")
            self.setup_command(success=False)
            path.write_bytes(data)

    def test_manifest_cannot_select_paths(self):
        rows = self.manifest.read_bytes().splitlines(keepends=True)
        for bad in (rows[:-1], rows + rows[:1], rows[:4] + rows[:1],
                    [rows[0].replace(b"wsl-turbo-du.exe", b"../setup.py"), *rows[1:]]):
            data = b"".join(bad)
            self.manifest.write_bytes(data)
            info = json.loads(self.info.read_bytes())
            info["manifest_sha256"] = hashlib.sha256(data).hexdigest()
            self.info.write_text(json.dumps(info))
            self.setup_command(success=False)

    def test_nonexecutable_and_linked_helper(self):
        path = self.bin / release.HELPERS[-1]
        path.chmod(0o644)
        self.setup_command(success=False)
        path.unlink()
        target = self.build / path.name
        target.chmod(0o755)
        path.symlink_to(target)
        self.setup_command(success=False)

    def test_source_install_still_works(self):
        self.manifest.unlink()
        self.info.unlink()
        for name in release.HELPERS[2:]:
            (self.bin / name).unlink()
        self.setup_command()
        self.setup_command("uninstall")
        self.assertEqual(self.rc.read_bytes(), self.original)

    def test_packaging_rejects_local_files_and_bad_checksums(self):
        extra = self.build / "grep.path"
        extra.write_text("local")
        with self.assertRaises(ValueError):
            release.helpers(self.build)
        extra.unlink()
        (self.build / release.MANIFEST).write_bytes(b"")
        with self.assertRaises(ValueError):
            release.helpers(self.build)


if __name__ == "__main__":
    unittest.main()

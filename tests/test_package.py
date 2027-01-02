"""Packaging must not include local configuration or key material."""

import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from scripts.package import COMPONENT, FILES, build


class PackageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.component = Path(tmp.name)
        for name in FILES:
            path = self.component / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")

    def test_only_runtime_files(self):
        cache = self.component / "__pycache__"
        cache.mkdir()
        (cache / "local.pyc").write_bytes(b"excluded")
        with ZipFile(io.BytesIO(build(self.component))) as archive:
            self.assertEqual(set(archive.namelist()), {(COMPONENT / f).as_posix() for f in FILES})
            self.assertNotIn(b"excluded", [archive.read(f) for f in archive.namelist()])

    def test_unexpected_files_rejected(self):
        for name in ("application.json", ".env", "client.key", "credentials.py"):
            with self.subTest(name=name):
                path = self.component / name
                path.touch()
                with self.assertRaises(ValueError):
                    build(self.component)
                path.unlink()

    def test_inline_values_rejected(self):
        for content in (
            b'app_secret = "fixture"', b'{"app_id": "fixture"}',
            b'ANYPRINTHUB_CLIENT_ID="fixture"', b"-----BEGIN " + b"PRIVATE KEY-----",
        ):
            with self.subTest(content=content):
                (self.component / "cloud.py").write_bytes(content)
                with self.assertRaises(ValueError):
                    build(self.component)


class UpgradeTests(unittest.TestCase):
    def test_isolated_install_upgrade_restore(self):
        import json
        import shutil
        import subprocess
        import sys
        from custom_components.anyprinthub import archive

        with TemporaryDirectory() as work:
            config = Path(work) / "config"
            component = config / COMPONENT
            with ZipFile(io.BytesIO(build())) as package:
                package.extractall(config)
            self.assertEqual(list((config / "custom_components").iterdir()), [component])
            manifest = json.loads((component / "manifest.json").read_text("utf8"))
            self.assertEqual(manifest["domain"], "anyprinthub")
            self.assertNotIn("anycubic_ha_integration", manifest.get("dependencies", []))
            subprocess.run([sys.executable, "-I", "-B", "-c",
                "import sys; sys.path.insert(0, '.'); from custom_components.anyprinthub import archive, models"],
                cwd=config, check=True)

            # Simulate a previous tree with obsolete assets and a separate, populated archive.
            old = component / "retired.js"
            old.write_text("fixture", encoding="utf8")
            (component / "panel.js").write_text("previous", encoding="utf8")
            path = config / "anyprinthub" / "history.sqlite3"
            archive.save(path, [("sample", "job", None, {"result":"finished","minutes":3}, None)], {})
            backup = Path(work) / "backup"
            component.rename(backup)
            copy = Path(work) / "history.sqlite3"
            shutil.copyfile(path, copy)
            with ZipFile(io.BytesIO(build())) as package:
                package.extractall(config)
            self.assertFalse(old.exists())
            self.assertEqual(path.read_bytes(), copy.read_bytes())
            with archive._database(path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM prints").fetchone()[0], 1)
                db.execute("DELETE FROM prints WHERE scope='sample'")
            component.rename(Path(work) / "new")
            backup.rename(component)
            shutil.copyfile(copy, path)
            self.assertEqual((component / "panel.js").read_text("utf8"), "previous")
            self.assertTrue(old.is_file())
            with archive._database(path) as db:
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM prints").fetchone()[0], 1)

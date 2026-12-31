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

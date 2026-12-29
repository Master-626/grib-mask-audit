"""Exercise the download and integrity checks without network access."""

from contextlib import redirect_stdout
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from examples import fetch_fixtures, reproduce


class FetchFixtures(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / "evidence/input.grb2"
        self.source.parent.mkdir()
        self.member = b"synthetic test member"
        archive = io.BytesIO()
        with ZipFile(archive, "w") as z:
            z.writestr("input.grb2", self.member)
        self.archive = archive.getvalue()
        self.pins = self.source.parent / "SHA256SUMS"
        self.pins.write_text(hashlib.sha256(self.member).hexdigest() + "  evidence/input.grb2\n",
                             encoding="ascii")

    def fetch(self, *, input_only=True, response=None):
        data = self.archive if response is None else response
        pin = hashlib.sha256(self.archive).hexdigest()

        def download(url, timeout):
            return io.BytesIO(data)

        with (
            patch.object(reproduce, "ROOT", self.root),
            patch.dict(reproduce.ARCHIVES, {"input.zip": pin}),
            patch.object(fetch_fixtures, "urlopen", side_effect=download) as get,
            redirect_stdout(io.StringIO()),
        ):
            fetch_fixtures.fetch(input_only=input_only)
        return [call.args[0] for call in get.call_args_list]

    def test_input_only(self):
        self.assertEqual(self.fetch(), [fetch_fixtures.URLS["input.zip"]])
        self.assertEqual(self.source.read_bytes(), self.member)
        self.assertEqual(set(self.root.rglob("*")), {self.source.parent, self.pins, self.source})

    def test_wrong_archive(self):
        with self.assertRaisesRegex(SystemExit, "wrong SHA-256 for input.zip"):
            self.fetch(response=b"not the pinned archive")
        self.assertFalse(self.source.exists())

    def test_wrong_member(self):
        self.pins.write_text(hashlib.sha256(b"other").hexdigest() + "  evidence/input.grb2\n",
                             encoding="ascii")
        with self.assertRaisesRegex(SystemExit, "wrong SHA-256 for input.grb2"):
            self.fetch()
        self.assertFalse(self.source.exists())

    def test_wrong_wheel_stops_before_native_code_or_installation(self):
        with patch.object(reproduce.subprocess, "run") as worker:
            with self.assertRaisesRegex(SystemExit, "wrong SHA-256 for 1.2.0.whl"):
                self.fetch(input_only=False)
            worker.assert_not_called()
        self.assertFalse(self.source.exists())

    def test_wrong_crop_prevents_installation(self):
        # Stand in for both native workers. Only the second larger crop differs.
        with self.pins.open("a", encoding="ascii") as manifest:
            digest = hashlib.sha256(b"crop").hexdigest()
            for version in reproduce.VERSIONS.values():
                manifest.write(f"{digest}  evidence/gdal-{version}.grb2\n")
            manifest.write(f"{digest}  examples/fixtures/larger.grb2\n")

        def worker(command, cwd, **kwargs):
            cwd.mkdir()
            (cwd / "crop40.grb2").write_bytes(b"crop")
            (cwd / "crop42.grb2").write_bytes(b"bad" if command[-1] == "3.9.3" else b"crop")

        fake_pin = hashlib.sha256(self.archive).hexdigest()
        with (
            patch.dict(reproduce.ARCHIVES, dict.fromkeys(reproduce.ARCHIVES, fake_pin)),
            patch.object(reproduce.subprocess, "run", side_effect=worker),
            self.assertRaisesRegex(SystemExit, "wrong SHA-256 for crop42.grb2"),
        ):
            self.fetch(input_only=False)
        self.assertFalse(self.source.exists())
        self.assertFalse(list(self.root.rglob("*.grb2")))

    def test_preserve_local_file(self):
        self.source.write_bytes(b"local")
        with self.assertRaisesRegex(SystemExit, "Refusing to overwrite"):
            self.fetch()
        self.assertEqual(self.source.read_bytes(), b"local")

"""Offline checks, plus real-file regression tests when fixtures are available."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(ROOT))

import grib_mask_audit as audit
from examples import fetch_fixtures, reproduce

E = ROOT / "evidence"
SOURCE = E / "input.grb2"
OLD = E / "gdal-3.2.1.grb2"
NEW = E / "gdal-3.9.3.grb2"
LARGE = ROOT / "examples/fixtures/larger.grb2"


def run_bytes(*args):
    p = subprocess.run([sys.executable, str(ROOT / "grib_mask_audit.py"), *args],
                       capture_output=True)
    if p.stderr:
        raise AssertionError(p.stderr)
    return p.returncode, p.stdout


def run(*args):
    code, output = run_bytes(*args)
    return code, json.loads(output)


class SavedFiles(unittest.TestCase):
    def test_reproduction_pins(self):
        guide = (E / "README.md").read_text(encoding="utf-8")
        self.assertEqual(fetch_fixtures.URLS["input.zip"],
                         "https://github.com/OSGeo/gdal/files/5775614/input.zip")
        self.assertEqual(reproduce.ARCHIVES["input.zip"],
                         "582f937843b98e66cff32b765b34ca58fdbc97807a7e05908fababaf5ca4a303")
        self.assertEqual(reproduce.ARCHIVES["1.2.0.whl"],
                         "1ec6dcf33014b102f3493fcfafd538ff0016076325da21a86cd4952333382e65")
        self.assertEqual(set(fetch_fixtures.URLS), set(reproduce.ARCHIVES))
        for name, url in fetch_fixtures.URLS.items():
            self.assertIn(f"]({url}) | `{reproduce.ARCHIVES[name]}`", guide)

    def test_checksums(self):
        pins = {}
        for line in (E / "SHA256SUMS").read_text(encoding="ascii").splitlines():
            digest, name = line.split("  ")
            self.assertNotIn(ROOT / name, pins)
            pins[ROOT / name] = digest
        crops = (OLD, NEW, LARGE)
        reports = {E / (crop.stem + "-result.json") for crop in crops}
        self.assertEqual(set(pins), {SOURCE, *crops, *reports})
        self.assertEqual(set(E.glob("*.json")), reports)
        for path, digest in pins.items():
            if path.suffix == ".grb2" and not path.exists():
                continue
            with self.subTest(file=path.name):
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        # Check the fixture pins even in a checkout with no GRIB files.
        for crop in crops:
            report = json.loads((E / (crop.stem + "-result.json")).read_bytes())
            self.assertEqual(report["sha256"], {"source": pins[SOURCE], "crop": pins[crop]})

    @unittest.skipUnless(all(p.is_file() for p in (SOURCE, OLD, NEW, LARGE)),
                         "GDAL crops absent. Run python examples/fetch_fixtures.py on Linux x86-64.")
    def test_reports_and_exit_codes(self):
        for file, code, gaps, lost in [(OLD, 1, 341, 341), (NEW, 0, 341, 0), (LARGE, 0, 488, 0)]:
            with self.subTest(file=file.name):
                result, output = run_bytes(SOURCE, file)
                self.assertEqual(result, code)
                self.assertEqual(output, (E / (file.stem + "-result.json")).read_bytes())
                report = json.loads(output)
                self.assertEqual(report["expected_missing"], gaps)
                self.assertEqual(report["missing_to_data"], lost)
                self.assertEqual(report["data_to_missing"], 0)
                self.assertEqual(len(report["examples"]), min(10, lost))

    @unittest.skipUnless(SOURCE.is_file(),
                         "Source absent. Run python examples/fetch_fixtures.py --input-only.")
    def test_north_first_mask_matches_native_readback(self):
        grid, _, mask, _ = audit.read_field(SOURCE)
        self.assertTrue(grid.south_first)
        self.assertEqual(mask.count(1), 3335)
        self.assertEqual(hashlib.sha256(mask).hexdigest(),
                         "69143fba4e92184830352067f8632be3c3d4d18005d48a1947ec3a1c461eec3e")


class CliTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.source = Path(work.name) / "original"
        self.crop = Path(work.name) / "export"
        self.source.write_bytes(synthetic_grid([1]))
        self.crop.write_bytes(synthetic_grid())

    def test_no_side_effects(self):
        a, b = self.source, self.crop
        before = a.read_bytes(), b.read_bytes()
        self.assertEqual(run(a, b)[0], 1)
        self.assertEqual(set(a.parent.iterdir()), {a, b})
        self.assertEqual((a.read_bytes(), b.read_bytes()), before)

    def test_invalid_cli(self):
        for file in (E / "absent", E / "SHA256SUMS", E):
            code, report = run(self.source, file)
            self.assertEqual(code, 2)
            self.assertEqual(report["status"], "invalid")
            self.assertNotIn(str(ROOT), str(report))

    def test_usage_error_has_no_json(self):
        p = subprocess.run([sys.executable, str(ROOT / "grib_mask_audit.py")], capture_output=True)
        self.assertEqual((p.returncode, p.stdout), (2, b""))
        self.assertTrue(p.stderr)

    def test_self_comparison(self):
        with patch.object(audit, "decode_field") as decode:
            with self.assertRaisesRegex(audit.Invalid, "separate"):
                audit.audit(self.crop, self.crop)
            decode.assert_not_called()

    def test_memory_error(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(audit, "decode_field", side_effect=MemoryError), \
                redirect_stdout(out), redirect_stderr(err):
            code = audit.main([str(self.source), str(self.crop)])
        self.assertEqual((code, json.loads(out.getvalue())["status"], err.getvalue()),
                         (2, "invalid", ""))


def synthetic_grid(missing=(), north_first=False, *, side=20, constant=None):
    """Build an independent square field with one-bit deviations or no groups."""
    def section(number, length):
        data = bytearray(length)
        struct.pack_into(">IB", data, 0, length, number)
        return data

    ident = section(1, 21)
    struct.pack_into(">HBB", ident, 12, 2021, 1, 1)
    count = side * side
    grid = section(3, 72)
    struct.pack_into(">I", grid, 6, count)
    grid[14] = 6  # Spherical Earth
    step = 250_000
    span = step * (side - 1)
    south, west = 10_000_000, 0
    first, last = (south + span, south) if north_first else (south, south + span)
    struct.pack_into(">IIII", grid, 30, side, side, 0, 0xffffffff)
    struct.pack_into(">IIBIIIIB", grid, 46, first, west, 48, last, west + span,
                     step, step, 0 if north_first else 64)

    desc = section(5, 47)
    struct.pack_into(">IH", desc, 5, count, 2)  # Complex packing, template 5.2
    desc[21:23] = bytes([1, 1])
    struct.pack_into(">f", desc, 23, 9999.0)
    if constant is None:
        desc[19] = 1
        struct.pack_into(">IBBIBIB", desc, 31, 1, 1, 0, 1, 1, count, 0)
        payload = bytearray(1 + (count + 7) // 8)  # Padded group reference, then deviations
        for index in missing:
            payload[1 + index // 8] |= 128 >> (index % 8)
    else:
        struct.pack_into(">f", desc, 11, constant)
        payload = b""
    bitmap = section(6, 6)
    bitmap[5] = 255
    data = section(7, 5 + len(payload))
    data[5:] = payload
    message = bytearray(b"GRIB") + bytes(3) + b"\x02" + bytes(8)
    message += ident + section(2, 5) + grid + section(4, 34) + desc + bitmap
    message += data + b"7777"
    struct.pack_into(">Q", message, 8, len(message))
    return message


class SyntheticComparisons(unittest.TestCase):
    def compare(self, a, b):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / "src", Path(d) / "dst"
            src.write_bytes(a)
            dst.write_bytes(b)
            return audit.audit(src, dst)

    def test_crop_larger_than_witness(self):
        with self.assertRaisesRegex(audit.Invalid, "outside"):
            self.compare(synthetic_grid(side=2), synthetic_grid())

    def test_equal_counts_shifted_gap(self):
        r = self.compare(synthetic_grid([1, 4]), synthetic_grid([1, 6]))
        self.assertEqual(r["status"], "difference")
        self.assertEqual((r["missing_to_data"], r["data_to_missing"]), (1, 1))
        self.assertEqual(r["examples"][0]["crop_xy"], [4, 19])
        self.assertEqual(r["examples"][0]["latitude_udeg"], 10_000_000)

    def test_opposite_scan_order(self):
        self.assertEqual(self.compare(synthetic_grid([2]), synthetic_grid([382], True))["status"],
                         "match")

    def test_optional_local_section_and_resolution_flags(self):
        src = synthetic_grid([3])
        src[42 + 54] = 56
        dst = src[:37] + src[42:]  # Omit the empty local use section.
        struct.pack_into(">Q", dst, 8, len(dst))
        self.assertEqual(self.compare(src, dst)["status"], "match")

    def test_integer_field(self):
        src = synthetic_grid([1, 2])
        src[148 + 20] = 1
        struct.pack_into(">I", src, 148 + 23, 9999)
        self.assertEqual(self.compare(src, synthetic_grid([1, 2]))["status"], "match")

    def test_no_missing_management(self):
        data = synthetic_grid([1, 2])
        data[148+22] = 0
        self.assertEqual(self.compare(synthetic_grid(constant=0), data)["actual_missing"], 0)

    def test_zero_bit_references_without_missing_management(self):
        desc = synthetic_grid([])[148:195]
        desc[19] = desc[22] = 0
        self.assertEqual(audit.unpack_mask(desc, b"\xff" * 50, 400), bytes(400))

    def test_scaled_group_length_and_32_bit_deviations(self):
        desc = synthetic_grid([])[148:195]
        # First group has 1 + 2 * 1 cells. Last group uses the explicit length.
        struct.pack_into(">IBBIBIB", desc, 31, 2, 32, 0, 1, 2, 397, 1)
        payload = b"\0\x80" + struct.pack(">400I", 0, 1, 0xffffffff, *([0] * 397))
        self.assertEqual(audit.unpack_mask(desc, payload, 400), b"\0\0\1" + bytes(397))

    def test_ambiguous_all_missing_constant(self):
        with tempfile.TemporaryDirectory() as d:
            source, crop = Path(d) / "source", Path(d) / "constant"
            source.write_bytes(synthetic_grid())
            crop.write_bytes(synthetic_grid(side=2, constant=9999))
            code, report = run(source, crop)
            self.assertEqual((code, report["status"]), (2, "invalid"))
            self.assertIn("ambiguous", report["error"])
            with self.assertRaisesRegex(audit.Invalid, "source.*ambiguous"):
                audit.read_field(crop)

    def test_constant_without_missing_management_is_present(self):
        desc = synthetic_grid(constant=9999)[148:195]
        desc[22] = 0
        self.assertEqual(audit.unpack_mask(desc, b"", 400), bytes(400))

    def test_off_grid(self):
        data = synthetic_grid([])
        for offset in (92, 101):
            data[offset+3] += 1
        with self.assertRaisesRegex(audit.Invalid, "off-grid"):
            self.compare(synthetic_grid(), data)

    def test_incompatible_spacing(self):
        data = synthetic_grid([])
        struct.pack_into(">I", data, 105, 250001)
        struct.pack_into(">I", data, 101, 19 * 250001)
        with self.assertRaisesRegex(audit.Invalid, "spacing"):
            self.compare(synthetic_grid(), data)

    def test_wrong_product_time_or_earth(self):
        for offset in (6, 32, 56, 124):
            data = synthetic_grid([])
            data[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaisesRegex(audit.Invalid, "product"):
                self.compare(synthetic_grid(), data)

    def test_identical_metadata_is_compared_as_bytes(self):
        for offset, value in ((30, 13), (32, 50), (56, 12)):
            with self.subTest(offset=offset):
                src, dst = synthetic_grid(), synthetic_grid()
                src[offset] = dst[offset] = value
                self.assertEqual(self.compare(src, dst)["status"], "match")

    def test_damaged_messages(self):
        raw = synthetic_grid()
        for damaged in (raw[:-1], raw + raw, b"", raw[:-4] + b"8888", raw[:16] + bytes(500)):
            with self.assertRaises(audit.Invalid):
                audit.sections(damaged)

    def test_unsupported_or_inconsistent_headers(self):
        for at, value in [(7, 1), (20, 2), (55, 1), (79, 2), (87, 0), (109, 1),
                          (113, 128), (122, 1), (158, 3), (170, 2), (200, 0)]:
            raw = synthetic_grid()
            raw[at] = value
            with self.subTest(at=at), self.assertRaises(audit.Invalid):
                self.compare(synthetic_grid(), raw)

    def test_padding_truncation_and_trailing_data(self):
        raw = synthetic_grid([0])
        desc = raw[148:195]
        for payload in (raw[206:-5], raw[206:-4]+b"\0", b"\x01"+raw[207:-4]):
            with self.assertRaises(audit.Invalid):
                audit.unpack_mask(desc, payload, 400)

    def test_zero_width_missing_group(self):
        desc = synthetic_grid([])[148:195]
        desc[35] = 0
        self.assertEqual(audit.unpack_mask(desc, b"\x80", 400), b"\1"*400)
        self.assertEqual(audit.unpack_mask(desc, b"\x00", 400), bytes(400))

    def test_bad_group_dimensions(self):
        for pos, n in [(19, 33), (34, 0), (35, 33), (36, 40), (41, 0), (45, 2)]:
            raw = synthetic_grid([])
            raw[148+pos] = n
            with self.subTest(pos=pos), self.assertRaises(audit.Invalid):
                audit.unpack_mask(raw[148:195], raw[206:-4], 400)

    def test_constant_with_garbage(self):
        desc = synthetic_grid(constant=0)[148:195]
        with self.assertRaises(audit.Invalid):
            audit.unpack_mask(desc, b"\0", 400)


if __name__ == "__main__":
    unittest.main()

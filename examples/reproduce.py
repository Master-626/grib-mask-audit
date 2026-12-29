"""Re-run GDAL #3352 on Linux x86-64 using two checksum-pinned wheel payloads."""

import argparse
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ARCHIVES = {
    "input.zip": "582f937843b98e66cff32b765b34ca58fdbc97807a7e05908fababaf5ca4a303",
    "1.2.0.whl": "1ec6dcf33014b102f3493fcfafd538ff0016076325da21a86cd4952333382e65",
    "1.4.3.whl": "8e90c2c300294265c16becc9822337ded0f01fb8664500b4d77890d633d8cd0e",
}
VERSIONS = {"1.2.0": "3.2.1", "1.4.3": "3.9.3"}


def check(ok, reason):
    if not ok:
        raise SystemExit(reason)


def verify(path, digest):
    actual = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            actual.update(chunk)
    check(actual.hexdigest() == digest, f"wrong SHA-256 for {path.name}")


def worker(version):
    # Use the C API only. No import of the wheel's Python extension modules.
    lib = c.CDLL(str(next(Path("rasterio.libs").resolve().glob("libgdal*.so*"))))
    ptr, string, integer = c.c_void_p, c.c_char_p, c.c_int

    def function(name, result, *args):
        fn = getattr(lib, "GDAL" + name)
        fn.argtypes = args
        fn.restype = result
        return fn

    function("AllRegister", None)()
    release = function("VersionInfo", string, string)(b"RELEASE_NAME").decode()
    check(release == version, "unexpected GDAL build")
    open_ds = function("Open", ptr, string, integer)
    close = function("Close", None, ptr)
    options = function("TranslateOptionsNew", ptr, c.POINTER(string), ptr)
    release_options = function("TranslateOptionsFree", None, ptr)
    translate = function("Translate", ptr, string, ptr, ptr, ptr)
    src = open_ds(b"../input.grb2", 0)
    check(src, "cannot open source")

    def readback(ds, x, y, w, h):
        band = function("GetRasterBand", ptr, ptr, integer)(ds, 1)
        check(band, "no band to read")
        valid = integer()
        nodata = function("GetRasterNoDataValue", c.c_double, ptr, ptr)(band, c.byref(valid))
        read = function("RasterIO", integer, ptr, integer, integer, integer, integer,
                        integer, ptr, integer, integer, integer, integer, integer)
        values = (c.c_double * (w * h))()
        check(valid.value and nodata == 9999 and
              read(band, 0, x, y, w, h, values, w, h, 7, 0, 0) == 0, "native readback failed")
        return bytes(v == nodata for v in values), set(values) - {nodata}

    for north in (40, 42):
        argv = f"-of GRIB -projwin 35 {north} 40 35".encode().split()
        opts = options((string * (len(argv) + 1))(*argv), None)
        check(opts, "invalid translate options")
        output = f"crop{north}.grb2"
        dest = translate(output.encode(), src, opts, None)
        release_options(opts)
        check(dest, "GDALTranslate failed")
        close(dest)
        name = "larger" if north == 42 else f"gdal-{version}"
        report = (ROOT / f"evidence/{name}-result.json").read_bytes()
        run = subprocess.run([sys.executable, str(ROOT / "grib_mask_audit.py"),
                              "../input.grb2", output], capture_output=True)
        check(run.returncode == int(north == 40 and version == "3.2.1")
              and run.stdout == report, "unexpected audit report")
        expected = json.loads(report)
        # Separate native readback of both masks in GDAL's north-first order.
        ds = open_ds(output.encode(), 0)
        check(ds, "cannot reopen export")
        w = function("GetRasterXSize", integer, ptr)(ds)
        h = function("GetRasterYSize", integer, ptr)(ds)
        check(w == 20 and h == (north - 35) * 4, "unexpected crop dimensions")
        window, data = readback(src, 0, 60-h, w, h)
        mask, _ = readback(ds, 0, 0, w, h)
        close(ds)
        check(len(data) == (1 if north == 40 else 3), "unexpected source value count")
        check(hashlib.sha256(window).hexdigest() == expected["expected_mask_sha256"]
              and hashlib.sha256(mask).hexdigest() == expected["actual_mask_sha256"],
              "native mask differs")
        print(f"GDAL {release} north={north}  native missing={sum(window)} -> {sum(mask)}/{w*h}"
              f"  checker exit={run.returncode}  exact report OK")
    close(src)


def reproduce(downloads, fresh, *, input_only=False):
    """Return repository paths mapped to verified files in a new work directory."""
    pins = {}
    for line in (ROOT / "evidence/SHA256SUMS").read_text(encoding="ascii").splitlines():
        digest, name = line.split("  ")
        pins[name] = digest
    for name, digest in ARCHIVES.items():
        if not input_only or name == "input.zip":
            verify(downloads / name, digest)
    root = fresh.resolve()
    root.mkdir()
    with ZipFile(downloads / "input.zip") as archive:
        source = Path(archive.extract("input.grb2", root))
    verify(source, pins["evidence/input.grb2"])
    files = {"evidence/input.grb2": source}
    if input_only:
        return files

    for wheel, version in VERSIONS.items():
        dest = root / wheel
        with ZipFile(downloads / f"{wheel}.whl") as archive:
            for member in archive.namelist():
                if member.startswith(("rasterio.libs/", "rasterio/gdal_data/", "rasterio/proj_data/")):
                    archive.extract(member, dest)
        env = dict(os.environ, LD_LIBRARY_PATH=str(dest / "rasterio.libs"),
                   GDAL_DATA=str(dest / "rasterio/gdal_data"),
                   PROJ_LIB=str(dest / "rasterio/proj_data"), GDAL_PAM_ENABLED="NO",
                   GDAL_DRIVER_PATH="disable", PROJ_NETWORK="OFF")
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", version],
                       cwd=dest, env=env, check=True)
        # Both builds must independently match the shared larger control.
        for name, crop in ((f"evidence/gdal-{version}.grb2", dest / "crop40.grb2"),
                           ("examples/fixtures/larger.grb2", dest / "crop42.grb2")):
            verify(crop, pins[name])
            files[name] = crop
    return files


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("downloads", type=Path)
    cli.add_argument("fresh", type=Path)
    args = cli.parse_args()
    reproduce(args.downloads, args.fresh)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(sys.argv[2])
    else:
        main()

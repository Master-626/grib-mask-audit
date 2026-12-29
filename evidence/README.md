# GDAL #3352 evidence

The [issue](https://github.com/OSGeo/gdal/issues/3352) includes two crop commands and a [ZIP attachment](https://github.com/OSGeo/gdal/files/5775614/input.zip). The audit uses the unmodified 642-byte member `input.grb2`. This repository keeps the hashes and three JSON reports. It omits the ZIP, the field and all cropped GRIB files.

**Data reuse.** Redistribution permission is unclear. The ZIP contains only the field. Neither the issue nor its [first](https://github.com/OSGeo/gdal/issues/3352#issuecomment-756870351) and [second](https://github.com/OSGeo/gdal/issues/3352#issuecomment-761867284) comments supply terms. [GDAL's software license](https://github.com/OSGeo/gdal/blob/master/LICENSE.TXT) and its [note about sample and test data](https://github.com/OSGeo/gdal/blob/master/autotest/README.md#notes-about-availability-of-gdal-sample-and-test-data) do not explicitly grant permission for this attachment. This project's MIT license covers its code. Keep the data local unless you have confirmed redistribution rights.

## Fetch and replay

For all fixtures, start at the repository root on Linux x86-64 with glibc and Python 3.10+. Only the first step needs network access. The downloads total about 41 MB.

```sh
python3 examples/fetch_fixtures.py
sha256sum -c evidence/SHA256SUMS
python3 -m unittest discover -s tests -v
```

The [fetcher](../examples/fetch_fixtures.py) uses the standard library to download the three archives below into a temporary directory. [reproduce.py](../examples/reproduce.py) checks each archive before extraction, checks the named input member before invoking GDAL and verifies each generated crop against [SHA256SUMS](SHA256SUMS). Both larger crops must match the same pin. The fetcher installs the verified files in their test locations, leaving identical copies in place and refusing to overwrite different files. Temporary downloads, libraries and intermediate exports are removed on exit.

For just the original field on any platform, run `python3 examples/fetch_fixtures.py --input-only` (use `python` on Windows). This checks both the ZIP and the extracted member, writes `evidence/input.grb2` and skips the wheels. The tests always check the saved reports and any local fixture hashes. They skip the source mask check without the field and the CLI replay without the full set. Use `sha256sum -c` only after full setup. CI requires that check on Ubuntu.

## Download pins

| Download | SHA-256 |
| --- | --- |
| [input.zip](https://github.com/OSGeo/gdal/files/5775614/input.zip) | `582f937843b98e66cff32b765b34ca58fdbc97807a7e05908fababaf5ca4a303` |
| [Rasterio 1.2.0 Linux wheel (cp38)](https://files.pythonhosted.org/packages/31/3b/e7d75b36772022c7d3a42385011c0024a1f20af26469a75affe4fa66e636/rasterio-1.2.0-cp38-cp38-manylinux1_x86_64.whl) | `1ec6dcf33014b102f3493fcfafd538ff0016076325da21a86cd4952333382e65` |
| [Rasterio 1.4.3 Linux wheel](https://files.pythonhosted.org/packages/67/72/331727423b28fffdfd8bf18bdc55c18d374c0fefd2dde390cd833f8f4477/rasterio-1.4.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl) | `8e90c2c300294265c16becc9822337ded0f01fb8664500b4d77890d633d8cd0e` |

[SHA256SUMS](SHA256SUMS) uses paths relative to the repository root and covers the extracted member, the three distinct crops and the saved reports. The crops are generated locally.

| Native file | Producer and options |
| --- | --- |
| `evidence/gdal-3.2.1.grb2` | Rasterio 1.2.0's GDAL 3.2.1, `-of GRIB -projwin 35 40 40 35` |
| `evidence/gdal-3.9.3.grb2` | Rasterio 1.4.3's GDAL 3.9.3, `-of GRIB -projwin 35 40 40 35` |
| `examples/fixtures/larger.grb2` | Both builds, `-of GRIB -projwin 35 42 40 35`. Both produce identical bytes for this control. |

Each `*-result.json` is the complete standard output of [grib_mask_audit.py](../grib_mask_audit.py) with `input.grb2` first and the corresponding crop second. The files contain verdicts, hashes, dimensions, offsets and counts. The [3.2.1 report](gdal-3.2.1-result.json) also lists ten changed cells with coordinates and change direction. The others have empty example lists. None contains GRIB bytes, measurements or a full mask. To inspect each replay, run the commands in the [main README](../README.md). The old small crop is expected to return 1.

## Inspect the native exports separately

To retain the intermediate outputs for inspection, use the manual workflow below on the same Linux platform with curl and unused `downloads` and `fresh` paths. This leaves the field and four native exports under `fresh/`. Use the fetcher above to populate the test paths.

```sh
mkdir -p downloads
curl -fLsS https://github.com/OSGeo/gdal/files/5775614/input.zip -o downloads/input.zip
curl -fLsS https://files.pythonhosted.org/packages/31/3b/e7d75b36772022c7d3a42385011c0024a1f20af26469a75affe4fa66e636/rasterio-1.2.0-cp38-cp38-manylinux1_x86_64.whl -o downloads/1.2.0.whl
curl -fLsS https://files.pythonhosted.org/packages/67/72/331727423b28fffdfd8bf18bdc55c18d374c0fefd2dde390cd833f8f4477/rasterio-1.4.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl -o downloads/1.4.3.whl
python3 examples/reproduce.py downloads fresh
```

[The runner](../examples/reproduce.py) verifies the three archives and loads each wheel's GDAL shared library in a separate process. It uses `ctypes` and the [GDALTranslate C API](https://gdal.org/en/stable/api/gdal_utils.html), with the options above. The Python extension modules in the wheels are never imported. The wheel ABI tags therefore do not set the interpreter version for this script. No system install is needed.

The releases were checked with `GDALVersionInfo`. Library SHA-256 was `a54396c939da72cdd761f00ac4f8065b457294e952b44e09b6014ac357fa8440` for 3.2.1 and `f58902dc64033e9ea05fcbaa31023c9e837bcb2a36678f7662691eed2a576422` for 3.9.3.

The runner compares CLI stdout byte for byte with each saved JSON report. It also reads the original windows and crops via `GDALRasterIO` as doubles, checks the reported substitute of 9999 and compares both native mask digests with the independent decoder. The small window has one distinct valid value. The larger one has three. A successful reproduction exits 0 only when the 3.2.1 small crop fails its audit and all three other comparisons pass. The GDAL libraries and wheels are not bundled.

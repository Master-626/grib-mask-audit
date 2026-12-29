"""Fetch the GDAL #3352 sample and regenerate its crops on glibc Linux x86-64."""

import argparse
from http.client import HTTPException
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

if __package__:
    from . import reproduce
else:
    import reproduce


URLS = {
    "input.zip": "https://github.com/OSGeo/gdal/files/5775614/input.zip",
    "1.2.0.whl": (
        "https://files.pythonhosted.org/packages/31/3b/"
        "e7d75b36772022c7d3a42385011c0024a1f20af26469a75affe4fa66e636/"
        "rasterio-1.2.0-cp38-cp38-manylinux1_x86_64.whl"
    ),
    "1.4.3.whl": (
        "https://files.pythonhosted.org/packages/67/72/"
        "331727423b28fffdfd8bf18bdc55c18d374c0fefd2dde390cd833f8f4477/"
        "rasterio-1.4.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
    ),
}


def fetch(*, input_only=False):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name, url in URLS.items():
            if input_only and name != "input.zip":
                continue
            print(f"Downloading {name}", flush=True)
            with urlopen(url, timeout=60) as response, (work / name).open("wb") as stream:
                shutil.copyfileobj(response, stream)

        # Verify all archives, the extracted member and every requested crop
        # in staging before writing anything to the checkout.
        files = reproduce.reproduce(work, work / "fresh", input_only=input_only)
        for name, path in files.items():
            target = reproduce.ROOT / name
            if target.exists() and target.read_bytes() != path.read_bytes():
                raise SystemExit(f"Refusing to overwrite a different file at {name}")
        for name, path in files.items():
            target = reproduce.ROOT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                with target.open("xb") as output:
                    output.write(path.read_bytes())
            print(f"Verified {name}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input-only", action="store_true",
                     help="only download and verify input.grb2 (any platform, no wheels)")
    args = cli.parse_args()
    if not args.input_only and (sys.platform != "linux" or platform.machine() != "x86_64"
                                or platform.libc_ver()[0] != "glibc"):
        cli.error("Crops require glibc Linux x86-64. Use --input-only for the source.")
    try:
        fetch(input_only=args.input_only)
    except (OSError, HTTPException, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Fixture setup failed: {exc}") from None


if __name__ == "__main__":
    main()

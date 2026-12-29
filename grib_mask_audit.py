#!/usr/bin/env python3
"""Compare the missing cells of a GRIB2 crop with its original grid, offline."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

MAX_BYTES = 32 * 1024 * 1024
MAX_CELLS = 4 * 1024 * 1024
MAX_GROUPS = 262144
DEG = 1_000_000


class Invalid(ValueError):
    """An input is malformed or outside the supported profile."""


def require(ok, message):
    if not ok:
        raise Invalid(message)


def uint(data):
    return int.from_bytes(data, "big")


def latitude(data):
    # GRIB uses a sign bit and magnitude, not two's complement.
    value = uint(data)
    return -(value & 0x7fffffff) if value >> 31 else value


def sections(raw):
    require(len(raw) >= 20 and raw[:4] == b"GRIB" and raw[7] == 2,
            "expected GRIB edition 2")
    require(uint(raw[8:16]) == len(raw) and raw[-4:] == b"7777",
            "bad message length, terminator or extra messages")
    pos = 16
    parts = {}
    for number in range(1, 8):
        require(pos + 5 <= len(raw) - 4, "truncated section header")
        if number == 2 and raw[pos + 4] == 3:
            continue
        size = uint(raw[pos:pos + 4])
        require(raw[pos + 4] == number and 5 <= size <= len(raw) - 4 - pos,
                "invalid section length or sequence")
        parts[number] = raw[pos:pos + size]
        pos += size
    require(pos == len(raw) - 4, "expected one field")
    require(len(parts[1]) == 21 and len(parts.get(2, b"")) <= 5,
            "unsupported identification or local use section")
    require(len(parts[4]) == 34 and parts[4][5:9] == bytes(4),
            "expected product template 4.0 without extra coordinates")
    require(parts[6][5:] == b"\xff", "bitmap or malformed section 6")
    return parts


@dataclass(frozen=True)
class Grid:
    width: int
    height: int
    west: int
    north: int
    dx: int
    dy: int
    south_first: bool

    @classmethod
    def read(cls, s):
        require(len(s) == 72 and s[5] == 0 and s[10:14] == bytes(4),
                "expected regular lat/lon grid 3.0")
        w, h = struct.unpack_from(">II", s, 30)
        require(w and h and w * h == uint(s[6:10]) <= MAX_CELLS,
                "empty, inconsistent or oversized grid")
        require(s[38:46] == b"\0\0\0\0\xff\xff\xff\xff" and s[54] in (48, 56),
                "expected microdegrees with explicit increments")
        require(s[71] in (0, 64), "unsupported scanning mode")
        dx, dy = struct.unpack_from(">II", s, 63)
        require(0 < dx < 360 * DEG and 0 < dy <= 180 * DEG, "bad spacing")
        west, east = uint(s[50:54]), uint(s[59:63])
        first, last = latitude(s[46:50]), latitude(s[55:59])
        south_first = s[71] == 64
        north, south = (last, first) if south_first else (first, last)
        require(west + (w - 1) * dx == east < 360 * DEG,
                "inconsistent or wrapped longitudes")
        require(-90 * DEG <= south <= north <= 90 * DEG
                and south + (h - 1) * dy == north, "inconsistent latitudes")
        return cls(w, h, west, north, dx, dy, south_first)

    def offset(self, crop):
        require((self.dx, self.dy) == (crop.dx, crop.dy), "grid spacing differs")
        x, rx = divmod(crop.west - self.west, self.dx)
        y, ry = divmod(self.north - crop.north, self.dy)
        require(rx == ry == 0 and 0 <= x <= self.width - crop.width
                and 0 <= y <= self.height - crop.height,
                "crop is off-grid or outside the original field")
        return x, y


class Bits:
    """MSB-first section 7 reader. Only descriptor arrays end on byte boundaries."""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, n):
        end = self.pos + n
        require(end <= len(self.data) * 8, "truncated packed data")
        stop = (end + 7) // 8
        block = uint(self.data[self.pos // 8:stop])
        self.pos = end
        return (block >> (stop * 8 - end)) & ((1 << n) - 1)

    def align(self):
        require(self.take(-self.pos % 8) == 0, "nonzero packing padding")

    def descriptors(self, count, width):
        require(width <= 32, "oversized descriptor")
        values = [self.take(width) for _ in range(count)]
        self.align()
        return values


def unpack_mask(s, payload, count):
    """Read templates 5.2/7.2. Return one byte per cell, 1 for primary missing."""
    require(len(s) == 47 and uint(s[9:11]) == 2 and uint(s[5:9]) == count,
            "expected complex packing 5.2 with one value per cell")
    reference = struct.unpack_from(">f", s, 11)[0]
    require(s[20] in (0, 1) and math.isfinite(reference), "invalid original type or reference")
    ref_bits, missing, groups = s[19], s[22], uint(s[31:35])
    require(missing in (0, 1), "unsupported missing-value management")
    if not groups:
        require(not payload and not ref_bits and s[21] in (0, 1)
                and s[35:] == bytes(12), "unsupported constant packing")
        # GDAL can write an all-NoData window as a single unscaled float.
        # Without group references or deviations, a collision is ambiguous.
        if missing and s[20] == 0 and s[15:19] == bytes(4):
            require(reference != struct.unpack_from(">f", s, 23)[0],
                    "ambiguous constant equals the primary missing substitute")
        return bytes(count)

    require(s[21] == 1 and groups <= min(count, MAX_GROUPS),
            "unsupported group splitting or group count")
    require(not missing or ref_bits > 0, "ambiguous zero-bit missing reference")
    bits = Bits(payload)
    refs = bits.descriptors(groups, ref_bits)
    widths = bits.descriptors(groups, s[36])
    lengths = bits.descriptors(groups, s[46])
    base, step = uint(s[37:41]), s[41]
    require(step > 0, "invalid length increment")
    last_length = uint(s[42:46])
    mask = bytearray()
    for index, (ref, delta, scaled) in enumerate(zip(refs, widths, lengths)):
        width = s[35] + delta
        length = last_length if index == groups - 1 else base + step * scaled
        require(width <= 32 and 0 < length <= count - len(mask),
                "bad group width or length")
        if width == 0:
            # Constant groups have no deviations. Test the group reference.
            flag = missing and ref == (1 << ref_bits) - 1
            mask.extend(bytes([flag]) * length)
        else:
            marker = (1 << width) - 1 if missing else -1
            mask.extend(bits.take(width) == marker for _ in range(length))
    bits.align()
    require(len(mask) == count and bits.pos == len(payload) * 8,
            "packed groups do not cover exactly the field")
    return bytes(mask)


def decode_field(path):
    require(path.is_file(), "expected a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "input exceeds 32 MiB")
    sec = sections(raw)
    grid = Grid.read(sec[3])
    identity = (raw[6], sec[1], sec[3][14:30], sec[3][54], sec[4])
    mask = unpack_mask(sec[5], sec[7][5:], grid.width * grid.height)
    if grid.south_first:
        w = grid.width
        # Reverse whole rows, preserving west-to-east order within each one.
        ordered = bytearray(len(mask))
        for row in range(grid.height):
            start = (grid.height - 1 - row) * w
            ordered[row*w:(row+1)*w] = mask[start:start+w]
        mask = bytes(ordered)
    return grid, identity, mask, hashlib.sha256(raw).hexdigest()


def read_field(path, role="source"):
    try:
        return decode_field(path)
    except Invalid as exc:
        raise Invalid(f"{role} — {exc}") from exc
    except OSError as exc:
        raise Invalid(f"cannot read {role}") from exc


def audit(source, crop):
    try:
        require(not source.samefile(crop), "supply separate source and crop files")
    except OSError as exc:
        raise Invalid("cannot access source or crop") from exc
    full, original_id, original, src_hash = read_field(source)
    grid, crop_id, actual, dst_hash = read_field(crop, "crop")
    require(original_id == crop_id, "discipline, identification, earth or product differs")
    x, y = full.offset(grid)
    expected = bytearray()
    for row in range(y, y + grid.height):
        start = row * full.width + x
        expected.extend(original[start:start + grid.width])
    lost = gained = 0
    examples = []
    for i, (before, after) in enumerate(zip(expected, actual)):
        if before == after:
            continue
        lost += before
        gained += after
        if len(examples) < 10:
            r, c = divmod(i, grid.width)
            examples.append({
                "crop_xy": [c, r], "source_xy": [x+c, y+r],
                "longitude_udeg": grid.west + c * grid.dx,
                "latitude_udeg": grid.north - r * grid.dy,
                "change": "missing_to_data" if before else "data_to_missing",
            })
    return {
        "status": "difference" if lost or gained else "match",
        "sha256": {"source": src_hash, "crop": dst_hash},
        "source_size_xy": [full.width, full.height],
        "source_offset_xy": [x, y],
        "crop_size_xy": [grid.width, grid.height],
        "cells": len(actual),
        "expected_missing": expected.count(1), "actual_missing": actual.count(1),
        "expected_mask_sha256": hashlib.sha256(expected).hexdigest(),
        "actual_mask_sha256": hashlib.sha256(actual).hexdigest(),
        "missing_to_data": lost, "data_to_missing": gained,
        "examples": examples,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("crop", type=Path)
    args = cli.parse_args(argv)
    try:
        report = audit(args.source, args.crop)
        output = json.dumps(report, indent=2, allow_nan=False)
    except MemoryError:
        print('{"status": "invalid", "error": "insufficient memory"}')
        return 2
    except (Invalid, OSError) as exc:
        message = str(exc) if isinstance(exc, Invalid) else "cannot read input"
        print(json.dumps({"status": "invalid", "error": message}))
        return 2
    print(output)
    return int(report["status"] == "difference")


if __name__ == "__main__":
    # Keep redirected JSON byte-identical to the saved LF reports on Windows.
    sys.stdout.reconfigure(newline="\n")
    sys.exit(main())

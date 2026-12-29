# grib-mask-audit

**Did cropping a weather grid turn gaps into measurements?** Compare a GRIB2 export with its original field, cell by cell. Both files can advertise the same missing-value substitute even when the export has lost every gap.

`grib_mask_audit.py` reads the packed missing-value codes directly. It runs offline with Python 3.10+ and the standard library. It never calls GDAL, writes sidecars or edits either input.

## Reproduce GDAL #3352

[GDAL #3352](https://github.com/OSGeo/gdal/issues/3352) describes a crop where the valid cells all have one value. The [attached field](https://github.com/OSGeo/gdal/files/5775614/input.zip) contains 60 × 60 cells. In the smaller window, only **59 of 400** have data. In the GDAL 3.2.1 export all 400 appear to have data. The file still declares 9999 as its missing-value substitute.

| Linux GDALTranslate run | Window | Missing in source window | Missing in export | Audit exit |
| --- | --- | ---: | ---: | ---: |
| 3.2.1 | 20 × 20 | 341 | 0 | 1 |
| 3.9.3 | 20 × 20 | 341 | 341 | 0 |
| 3.2.1 and 3.9.3 | 20 × 28 | 488 | 488 | 0 |

The larger window has three distinct valid values. Both versions produced the same bytes for that control. [Upstream PR #3390](https://github.com/OSGeo/gdal/pull/3390) discusses the constant-value case. These results cover the named builds and windows only.

The repository includes the [reports and hashes](evidence/README.md). The attachment and crops are **not bundled**. For a full replay, run the following from the repository root on **Linux x86-64 with glibc**. The first command downloads the ZIP and two pinned Rasterio wheels, verifies their SHA-256 hashes and uses the wheels' GDAL libraries to generate the crops. It needs no package installation. The remaining commands run offline.

```sh
python3 examples/fetch_fixtures.py
sha256sum -c evidence/SHA256SUMS
python3 grib_mask_audit.py evidence/input.grb2 evidence/gdal-3.2.1.grb2    # exit 1
python3 grib_mask_audit.py evidence/input.grb2 evidence/gdal-3.9.3.grb2    # exit 0
python3 grib_mask_audit.py evidence/input.grb2 examples/fixtures/larger.grb2  # exit 0
```

For the source alone, run `python3 examples/fetch_fixtures.py --input-only` on any platform. Use `python` on Windows. This verifies the ZIP and its member and writes `evidence/input.grb2` without downloading wheels. The [native reproduction guide](evidence/README.md) lists the exact builds, commands and output paths. The [3.2.1 report](evidence/gdal-3.2.1-result.json) includes the first ten changed cells.

## Audit your own crop

```sh
python3 grib_mask_audit.py original.grb2 cropped.grb2
```

Use separate files with one field each and a crop made without resampling. The second file's declared grid determines the exact window. Check `source_offset_xy` and `crop_size_xy` against your intended selection. A different but valid window could also pass.

| Exit | JSON status | Meaning |
| --- | --- | --- |
| 0 | `match` | Every cell has the same missing/present state in the two masks. |
| 1 | `difference` | At least one cell changed state. |
| 2 | `invalid` | An input failed a check below, the mask is ambiguous, or the audit could not read or process the files. |

The checker writes JSON to stdout. A Python `MemoryError` during the audit returns `invalid` and exit 2. Command-line syntax errors also exit 2 and write usage text to stderr with no JSON.

The JSON gives raw SHA-256 hashes, both mask hashes, counts in each direction (`missing_to_data` and `data_to_missing`) and up to ten examples. Indices are zero-based from the **northwest**, X east and Y south. Example longitudes and latitudes are integer millionths of a degree. Each mask hash covers one byte per cell, 1 for missing and 0 for present, row by row from north to south. The verdict compares the cells directly. Moving a gap changes the verdict even if the two counts agree.

## What is checked

* One GRIB edition 2 message and one field per file. Same discipline, identification section, product definition (template 4.0 with no extra coordinates), Earth description and resolution flags. Local use must be absent or empty. Metadata is compared byte for byte. Identical invalid dates, times or Earth codes can pass.
* Regular [latitude/longitude template 3.0](https://www.nco.ncep.noaa.gov/pmb/docs/grib2/grib2_doc/grib2_temp3-0.shtml), default microdegrees, flags 48 or 56, positive explicit increments, increasing longitude in [0, 360) without wrapping. Scan mode 0 or 64. The two grids must align exactly with equal spacing.
* [Complex packing 5.2](https://www.nco.ncep.noaa.gov/pmb/docs/grib2/grib2_doc/grib2_temp5-2.shtml) and [data template 7.2](https://www.nco.ncep.noaa.gov/pmb/docs/grib2/grib2_doc/grib2_temp7-2.shtml), general group splitting, positive group length increment for grouped fields, no bitmap, no missing values or primary missing codes only. Constant groups use the group reference. Other groups use packed deviations.
* Maximum 32 MiB and 4,194,304 cells per file, 262,144 groups, 32 bits per descriptor or deviation. With primary missing codes the group reference must have positive bit width in grouped fields.

**All-missing windows.** GDAL 3.9.3 exported the all-missing 2 × 2 window `-projwin 35 50 35.5 49.5` as a zero-group, zero-bit constant with an empty data payload. The unscaled float reference and declared primary missing substitute both equal 9999. No packed code distinguishes missing cells from ordinary values equal to that number. When either file has this ambiguity (float, `E = D = 0`, primary missing management enabled, `R` equal to the substitute), the audit returns **`invalid` and exit 2**. Other supported zero-group constants count as present. Explicit all-missing groups remain comparable.

The tool does **not** compare non-missing values, substitute numbers, units or scale factors between files, or validate general GRIB metadata, forecast accuracy or physical correctness. It cannot detect numeric sentinels stored as ordinary data. No multiple fields, bitmap packing, spatial differencing, secondary missing codes, rotated grids, reprojection or interpolation. A completely present source window cannot demonstrate that the exporter preserves gaps. A match establishes only the mask for the selected window.

## Tests and license

```sh
python3 -m unittest discover -s tests -v
```

Tests never download files. A fresh checkout runs the synthetic GRIB and CLI tests, checks the download pins and verifies all saved reports. The source mask check and CLI replay skip with setup instructions when their fixtures are absent. Every local fixture is checked against [SHA256SUMS](evidence/SHA256SUMS). After a full fetch, tests compare CLI output byte for byte with all three reports.

[CI](.github/workflows/ci.yml) runs the offline suite on Ubuntu and Windows with Python 3.10, 3.12 and 3.13. Ubuntu also fetches the fixtures and requires the complete manifest to pass before replay, so a missing file fails the job.

Original code is [MIT licensed](LICENSE). Redistribution permission for the [issue attachment and crops](evidence/README.md) is unclear. The code license grants no rights to these data. Keep fetched and generated files local unless you confirm permission to redistribute them.

## 简体中文

**检查 GRIB2 裁剪是否把缺测格点变成了有效值。** 工具直接读取原场和裁剪文件的压缩记录，按经纬度逐格比较，不修改文件。用 GDAL #3352 的原始附件实测，3.2.1 导出的 20 × 20 区域丢失了全部 341 个缺测标记，3.9.3 的同一区域与原场一致。退出码 0 表示缺测位置一致，1 表示存在差异，2 表示输入无效或不支持。仅检查上述单场、规则经纬网和指定打包方式，不验证有效数值或预报质量。

**全缺测窗口。** GDAL 3.9.3 将 `-projwin 35 50 35.5 49.5` 对应的 2 × 2 全缺测窗口写成零组、零位宽、无数据载荷的常量场。浮点参考值和主缺测替代值都是 9999，没有逐格编码可区分缺测与恰好等于该值的有效数据。任一文件出现这种歧义（零组浮点常量，`E = D = 0`，启用主缺测管理且参考值等于替代值），工具都会返回 `invalid`，退出码为 **2**。其他受支持的零组常量按有效数据处理。有明确缺测编码的全缺测组仍可比较。

分组字段的组长度增量须为正。标识、产品定义和地球形状等元数据按字节比较，不做全面校验。两份文件中相同的无效日期、时间或地球形状代码可能通过检查。输入错误或处理时内存不足会向标准输出写入 `invalid` JSON。命令行语法错误也返回 2，仅向标准错误输出用法。

**获取样本并重放报告。** 仓库保留[报告和哈希值](evidence/README.md)，不附带原始附件或裁剪文件。在使用 glibc 的 Linux x86-64 系统上，从仓库根目录运行以下命令。第一步联网下载附件和两个指定版本的 Rasterio wheel，校验 SHA-256，再调用其中的 GDAL 库生成裁剪文件。无需安装软件包。检查自己的文件无需下载样本。

```sh
python3 examples/fetch_fixtures.py
sha256sum -c evidence/SHA256SUMS
python3 -m unittest discover -s tests -v
```

各平台均可用 `python3 examples/fetch_fixtures.py --input-only` 仅下载附件并校验压缩包和原始文件，得到 `evidence/input.grb2`。Windows 上请将 `python3` 换成 `python`。

测试本身不联网。刚克隆时仍会运行合成数据和命令行测试，校验已保存的报告，并提示如何获取样本。缺少原始文件时跳过原场掩码检查，缺少完整样本时跳过报告重放。测试会校验已有样本的哈希值，样本齐全后逐字节比对三份报告。CI 在 Ubuntu 和 Windows 上运行离线测试，另在 Ubuntu 上下载并生成全部样本，强制校验清单后重放报告。

[MIT 许可](LICENSE)仅适用于代码。[原始附件及裁剪文件](evidence/README.md)的再分发授权尚不明确。请将下载和生成的文件保留在本地，确认获得授权后再分发。

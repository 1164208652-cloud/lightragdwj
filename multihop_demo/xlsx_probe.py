"""Diagnose an .xlsx (or build TSSR-shaped samples) without an LLM or a network.

Written for a real report: a 10 MB multi-sheet TSSR workbook failed during graph
construction on an intranet machine. "Graph construction failed" covers at least
four different stages, and the log line names which. This tool separates them
locally:

  1. **The decompression budget.** An .xlsx is a ZIP, and `extract_text` runs
     `enforce_docx_decompression_budget` BEFORE openpyxl touches it (GHSA-2wpj-ffvv-2pq8):
     10 000 members, 512 MB declared uncompressed, 100x ratio above a 16 MB floor.
     A rejection here is a clean FAILED with a "Refusing ..." message.
  2. **The parse itself.** `_extract_xlsx` calls `load_workbook` TWICE (values and
     formulas, and deliberately not `read_only=True`), then walks every sheet's
     full `max_row x max_column` rectangle. A stray cell near row 1 048 576 -- the
     normal residue of an export -- makes that rectangle a million rows of mostly
     empty text, and every row is accumulated in memory before the join.
  3. **The extracted text.** It is what gets chunked, so its size decides the chunk
     count, and the chunk count decides how many extraction calls the document
     costs. A document that is not "broken" can still be one the pipeline cannot
     finish.
  4. **The chunk shapes.** Dense table rows produce chunks that ask the extractor
     for far more entities than a prose chunk does, which is where extraction
     responses get truncated.

Usage:
    python -m multihop_demo.xlsx_probe FILE.xlsx
    python -m multihop_demo.xlsx_probe --generate-samples DIR [--mb 10]
"""

from __future__ import annotations

import argparse
import os
import resource
import sys
import time
import zipfile

# The same defaults extract_text enforces; named here so the report can show the
# budget next to the file's declared expansion.
BUDGET_MEMBERS = 10_000
BUDGET_UNCOMPRESSED = 512 * 1024 * 1024
BUDGET_RATIO = 100
BUDGET_RATIO_FLOOR = 16 * 1024 * 1024

# A TSSR (Technical Site Survey Report) is a telecom site-survey workbook. These
# are the sheets and columns the samples reproduce, so the shapes are realistic
# rather than arbitrary.
TSSR_SHEETS = [
    ("封面", ["项目名称", "站点编号", "勘察日期", "勘察人", "版本"]),
    ("站点基本信息", ["站点编号", "站点名称", "经度", "纬度", "海拔", "基站类型", "覆盖场景"]),
    ("机房环境", ["站点编号", "机房类型", "面积", "层高", "承重", "空调型号", "温度", "湿度"]),
    ("天线参数", ["站点编号", "天线型号", "方位角", "下倾角", "挂高", "天线厂家", "端口数"]),
    ("电源系统", ["站点编号", "市电引入", "变压器容量", "蓄电池型号", "后备时长", "油机接口"]),
    ("传输设备", ["站点编号", "设备型号", "端口类型", "带宽", "上联站点", "光缆芯数"]),
    ("GPS与接地", ["站点编号", "GPS安装位置", "避雷器型号", "接地电阻", "地网形式"]),
    ("检查清单", ["检查项", "标准", "实测值", "结论", "备注"]),
    ("照片索引", ["序号", "照片名称", "拍摄位置", "说明"]),
    ("遗留问题", ["编号", "问题描述", "责任方", "计划完成时间", "状态"]),
]
CITIES = ["杭州", "宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "台州", "丽水", "衢州"]
VENDORS = ["华为", "中兴", "爱立信", "诺基亚", "大唐"]
CONCLUSIONS = ["符合", "不符合", "部分符合", "待复测"]


def rss_mb() -> float:
    """Peak RSS in MiB. macOS reports ru_maxrss in bytes, Linux in KiB."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def zip_forensics(path: str) -> dict:
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
    total = sum(i.file_size for i in infos)
    compressed = sum(i.compress_size for i in infos) or 1
    biggest = max(infos, key=lambda i: i.file_size)
    on_disk = os.path.getsize(path)
    media = [i for i in infos if i.filename.startswith("xl/media/")]
    over_ratio = [i for i in infos if i.file_size > max(0, i.compress_size) * BUDGET_RATIO]
    return {
        "members": len(infos),
        "uncompressed": total,
        "compressed_members": compressed,
        "on_disk": on_disk,
        "ratio": total / max(1, on_disk),
        "biggest": (biggest.filename, biggest.file_size),
        "media_count": len(media),
        "media_bytes": sum(i.file_size for i in media),
        "over_ratio_count": len(over_ratio),
    }


def budget_verdict(path: str) -> tuple[bool, str]:
    """Run the parser's own guard. Returns (accepted, message)."""
    from lightrag.parser.docx.zip_budget import enforce_docx_decompression_budget

    with open(path, "rb") as handle:
        payload = handle.read()
    try:
        enforce_docx_decompression_budget(payload, os.path.basename(path))
    except Exception as exc:  # noqa: BLE001 - the message IS the diagnosis
        return False, f"{type(exc).__name__}: {exc}"
    return True, "accepted"


def sheet_dimensions(path: str, cell_warn: int = 200_000) -> list[tuple[str, int, int]]:
    """Per-sheet declared range, read WITHOUT materializing any cells.

    This is the phantom-cell detector, and it is the safe way to look at a workbook
    that might be pathological: `read_only=True` takes the range from the sheet XML
    header, so it costs nothing even when `max_row` is a million. The full parse in
    step 2 is what costs 6.8 GB on such a file, so this runs first and the caller
    can stop here.
    """
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    rows: list[tuple[str, int, int]] = []
    for sheet in workbook.worksheets:
        rows.append((sheet.title, sheet.max_row or 0, sheet.max_column or 0))
    workbook.close()
    return rows


def probe(path: str, chunk_token_size: int = 1200, do_parse: bool = True) -> int:
    print(f"file      : {path}")
    print(f"size      : {os.path.getsize(path) / 1024 / 1024:.1f} MiB")
    print()

    info = zip_forensics(path)
    print("== 1. ZIP forensics (what the decompression budget weighs)")
    print(f"   members              : {info['members']:,}   (limit {BUDGET_MEMBERS:,})")
    print(f"   declared uncompressed: {info['uncompressed'] / 1024 / 1024:.1f} MiB   (limit {BUDGET_UNCOMPRESSED / 1024 / 1024:.0f} MiB)")
    print(f"   compression ratio    : {info['ratio']:.1f}x   (limit {BUDGET_RATIO}x above a {BUDGET_RATIO_FLOOR // 1024 // 1024} MiB floor)")
    print(f"   largest member       : {info['biggest'][0]} ({info['biggest'][1] / 1024 / 1024:.1f} MiB)")
    print(f"   embedded media       : {info['media_count']} file(s), {info['media_bytes'] / 1024 / 1024:.1f} MiB")
    print(f"   over-ratio members   : {info['over_ratio_count']}")

    accepted, message = budget_verdict(path)
    print(f"   budget verdict       : {'ACCEPTED' if accepted else 'REJECTED'}")
    if not accepted:
        print(f"   -> {message}")
        print()
        print("   This is the failure. The parser refuses before openpyxl opens it, so")
        print("   the document is recorded FAILED with this message. Remedy: split the")
        print("   workbook, or raise DOCX_MAX_UNCOMPRESSED_BYTES / DOCX_MAX_ENTRIES if the")
        print("   expansion is genuinely benign.")
        return 0
    print()

    print("== 1b. Declared sheet ranges (read_only: no cells materialized)")
    dimensions = sheet_dimensions(path)
    total_cells = 0
    suspicious: list[tuple[str, int, int]] = []
    for title, rows, columns in dimensions:
        total_cells += rows * columns
        if rows * columns > 200_000:
            suspicious.append((title, rows, columns))
    print(f"   sheets               : {len(dimensions)}")
    print(f"   declared cells total : {total_cells:,}")
    if suspicious:
        print("   SUSPICIOUS (>200k cells) -- each walks the full rectangle TWICE:")
        for title, rows, columns in suspicious[:6]:
            print(f"     {title[:28]:<30} {rows:,} rows x {columns} cols = {rows * columns:,} cells")
        print()
        print("   A sheet whose declared range is far larger than its content is the")
        print("   phantom-cell pathology: one formatted-but-empty cell near row 1 048 576.")
        print("   Measured on a 100 KB such file: 322 s parse, 6.8 GB peak RSS, then")
        print("   tiktoken raises 'Max stack size exceeded for backtracking' in chunking.")
        print("   Clean it before uploading:")
        print(f"     python {os.path.basename(__file__)} \"{path}\" --clean cleaned.xlsx")
    print()

    if not do_parse:
        print("== stopped before the full parse (--no-parse). Re-run without it for the")
        print("   extracted size and chunk count; expect several GB of RSS if a sheet")
        print("   above was flagged.")
        return 0

    print("== 2. Parse (the real legacy extractor, in-process)")
    from lightrag.parser.legacy.extractors import extract_text

    with open(path, "rb") as handle:
        payload = handle.read()
    before = rss_mb()
    started = time.monotonic()
    try:
        text = extract_text(payload, "xlsx", file_path=os.path.basename(path))
    except Exception as exc:  # noqa: BLE001 - the message IS the diagnosis
        print(f"   RAISED after {time.monotonic() - started:.1f}s: {type(exc).__name__}: {exc}")
        return 1
    elapsed = time.monotonic() - started
    sheets = text.count("=" * 20 + " Sheet: ")
    print(f"   wall time            : {elapsed:.1f}s")
    print(f"   peak RSS             : {before:.0f} -> {rss_mb():.0f} MiB")
    print(f"   sheets separated out : {sheets}")
    print(f"   extracted characters : {len(text):,} ({len(text) / 1024 / 1024:.1f} MiB)")
    print(f"   lines                : {text.count(chr(10)) + 1:,}")
    print()

    print(f"== 3. Chunking (chunk_token_size={chunk_token_size})")
    from lightrag.chunker.token_size import chunking_by_token_size
    from lightrag.utils import TiktokenTokenizer

    started = time.monotonic()
    chunks = chunking_by_token_size(
        TiktokenTokenizer(),
        text,
        chunk_overlap_token_size=100,
        chunk_token_size=chunk_token_size,
    )
    tokens = [c.get("tokens", 0) for c in chunks]
    print(f"   chunks               : {len(chunks):,}  ({time.monotonic() - started:.1f}s)")
    if tokens:
        print(f"   chunk tokens         : min {min(tokens)} / mean {sum(tokens) / len(tokens):.0f} / max {max(tokens)}")
    print()

    print("== 4. What the pipeline would be asked to pay")
    # One extraction call per chunk, times gleaning (EXTRACT_MAX_GLEANING, default
    # 1) which lets the extractor ask for a continuation pass.
    calls = len(chunks) * 2
    print(f"   extraction calls     : ~{calls:,}  (chunks x 1 + gleaning pass)")
    print(f"   at MAX_ASYNC=4, 20s/call : ~{calls * 20 / 4 / 3600:.1f} hours")
    print()
    print("   A document is not 'broken' at 10 000 chunks -- it is one the pipeline")
    print("   cannot finish. That is a different failure from a parse error, and it")
    print("   shows up as a document stuck in processing, or as rate-limit/timeout")
    print("   FAILED rows once the provider starts rejecting the volume.")
    return 0


def generate_samples(out_dir: str, target_mb: float) -> int:
    """Build TSSR-shaped workbooks, including the two pathologies that matter."""
    import random

    from openpyxl import Workbook

    random.seed(7)
    os.makedirs(out_dir, exist_ok=True)

    def fill(wb, rows_per_sheet: int) -> None:
        for name, columns in TSSR_SHEETS:
            ws = wb.create_sheet(title=name)
            ws.append(columns)
            for r in range(rows_per_sheet):
                code = f"ZJ{random.randint(1000, 9999)}-{random.randint(10, 99)}"
                city = random.choice(CITIES)
                vendor = random.choice(VENDORS)
                ws.append(
                    [
                        f"{city}{code}",
                        f"{city}{random.choice('ABCDEFG')}区{random.randint(1, 200)}号站",
                        round(120.0 + random.random(), 6),
                        round(30.0 + random.random(), 6),
                        random.choice([vendor, "自建", "第三方"]),
                        random.choice(CONCLUSIONS),
                        f"{random.randint(1, 100)}",
                        f"{random.randint(1, 9999)}",
                    ][: len(columns)]
                )

    made = []
    # (a) text-heavy: many rows per sheet -- this is the shape that explodes into
    #     tens of thousands of chunks while looking like a perfectly normal file.
    wb = Workbook()
    wb.remove(wb.active)
    rows = int(target_mb * 1024 * 1024 / (len(TSSR_SHEETS) * 60))
    fill(wb, max(50, rows))
    path_a = os.path.join(out_dir, "tssr-text-heavy.xlsx")
    wb.save(path_a)
    made.append(("text-heavy", path_a))

    # (b) stray-cell: data is small, but one cell near the last row of the sheet
    #     inflates max_row, and _extract_xlsx walks the whole rectangle.
    wb = Workbook()
    wb.remove(wb.active)
    fill(wb, 200)
    ws = wb.create_sheet(title="隐藏残留")
    ws["A1"] = "导出残留"
    ws.cell(row=1_048_576, column=64, value="stray")
    path_b = os.path.join(out_dir, "tssr-stray-cell.xlsx")
    wb.save(path_b)
    made.append(("stray-cell (max_row=1048576)", path_b))

    # (c) many sheets: member count and per-sheet overhead, closer to a real TSSR
    #     that carries dozens of views.
    wb = Workbook()
    wb.remove(wb.active)
    for index in range(60):
        ws = wb.create_sheet(title=f"视图{index:03d}")
        ws.append(TSSR_SHEETS[index % len(TSSR_SHEETS)][1])
        for r in range(120):
            ws.append([f"值{r}-{index}", random.choice(CITIES), random.choice(VENDORS), r * 1.5])
    path_c = os.path.join(out_dir, "tssr-many-sheets.xlsx")
    wb.save(path_c)
    made.append(("60 sheets", path_c))

    for label, path in made:
        print(f"  {label:<28} {os.path.getsize(path) / 1024 / 1024:7.1f} MiB  {path}")
    return 0


def clean(src: str, dest: str) -> int:
    """Rebuild a workbook with the phantom rows and columns removed.

    The pathology: one formatted-but-empty cell near row 1 048 576 makes
    `max_row` a million, and `_extract_xlsx` walks the whole rectangle -- twice,
    because it loads the values view and the formula view. Measured on a 100 KB
    sample: 322 s, 6.8 GB peak RSS, 1 050 608 output lines, and then tiktoken
    raises `Max stack size exceeded for backtracking` on the million consecutive
    newlines. None of that is the workbook's real content.

    Rewriting through `read_only=True` yields only the rows that carry a value and
    resets the declared dimension on save, which is what Excel's own "delete the
    phantom rows and save" does, but reliably.
    """
    from openpyxl import Workbook, load_workbook

    source = load_workbook(src, read_only=True, data_only=True)
    target = Workbook()
    target.remove(target.active)
    dropped_rows = 0

    for sheet in source.worksheets:
        kept: list[list] = []
        for row in sheet.iter_rows(values_only=True):
            if any(cell is not None and str(cell).strip() != "" for cell in row):
                kept.append(list(row))
            else:
                dropped_rows += 1
        if not kept:
            continue
        width = 0
        for row in kept:
            for index, cell in enumerate(row):
                if cell is not None and str(cell).strip() != "":
                    width = max(width, index + 1)
        out_sheet = target.create_sheet(title=sheet.title[:31])
        for row in kept:
            out_sheet.append(row[:width])
    source.close()
    target.save(dest)

    before = os.path.getsize(src)
    after = os.path.getsize(dest)
    print(f"cleaned  : {src} -> {dest}")
    print(f"   dropped empty rows : {dropped_rows:,}")
    print(f"   size               : {before / 1024:.0f} KiB -> {after / 1024:.0f} KiB")
    print()
    print("Re-run the probe on the cleaned file: its declared dimension is now the")
    print("real one, so the parse cost matches the actual content.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m multihop_demo.xlsx_probe")
    parser.add_argument("path", nargs="?", help="the .xlsx to diagnose")
    parser.add_argument("--generate-samples", metavar="DIR", help="write TSSR-shaped samples")
    parser.add_argument("--mb", type=float, default=10.0, help="target size for the text-heavy sample")
    parser.add_argument("--chunk-token-size", type=int, default=1200)
    parser.add_argument("--clean", metavar="OUT.xlsx", help="write a copy with phantom rows dropped")
    parser.add_argument(
        "--no-parse",
        action="store_true",
        help="stop after the ZIP and sheet-range forensics (safe on a memory-tight machine)",
    )
    args = parser.parse_args(argv)

    if args.generate_samples:
        return generate_samples(args.generate_samples, args.mb)
    if not args.path:
        parser.error("give a .xlsx path, or use --generate-samples DIR")
    if args.clean:
        return clean(args.path, args.clean)
    return probe(args.path, args.chunk_token_size, do_parse=not args.no_parse)


if __name__ == "__main__":
    sys.exit(main())

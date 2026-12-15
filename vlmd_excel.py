"""Excel data dictionary extractor for the VLMD conversion pipeline.

Converts one sheet of an Excel workbook to CSV so it can flow through the
normal detect -> convert -> fixup pipeline unchanged. Sheet selection is a
simple heuristic (largest sheet by cell count wins) since most workbooks
mix one real data-dictionary sheet with small notes/legend sheets; pass
--sheet to override when it picks wrong.

Usage (standalone):
    python vlmd_excel.py --input file.xlsx --output work/extracted.csv
    python vlmd_excel.py --input file.xlsx --output work/extracted.csv --sheet "Data Dictionary"

Called automatically by run_pipeline.py when --input ends in .xlsx/.xls.
"""

import argparse
import csv
import sys
from contextlib import closing
from pathlib import Path

import openpyxl

HEADER_SEARCH_ROWS = 30  # how far down to look for a header under a title block
HEADER_MIN_CELLS = 2
HEADER_MIN_DENSITY = 0.75  # share of the cells between a row's first and last filled cell


def _cells(row) -> list[str]:
    return [str(c).strip() if c is not None else "" for c in row]


def _is_number(text: str) -> bool:
    try:
        float(text.replace(",", ""))
    except ValueError:
        return False
    return True


def _looks_like_header(cells: list[str]) -> bool:
    """A header row is dense (no gaps between its first and last filled cell), has at least
    HEADER_MIN_CELLS cells and none of them is a number."""
    filled = [i for i, c in enumerate(cells) if c]
    if len(filled) < HEADER_MIN_CELLS:
        return False
    span = filled[-1] - filled[0] + 1
    return len(filled) / span >= HEADER_MIN_DENSITY and not any(
        _is_number(cells[i]) for i in filled
    )


def find_header_row(rows: list) -> int | None:
    """Index of the header row of a sheet, or None if there is none.

    Row 1 is the header unless it holds at most one filled cell (blank, or a form title).
    In that case the header is the first row within HEADER_SEARCH_ROWS that looks like one
    (`_looks_like_header`). Sheets with a real header on row 1, including sparse ones, are
    never searched, so ordinary files read as before. A sheet whose rows are all single
    cells keeps row 1, as before.
    """
    if not rows:
        return None
    first = _cells(rows[0])
    if sum(1 for c in first if c) >= HEADER_MIN_CELLS:
        return 0
    for i, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        if i and _looks_like_header(_cells(row)):
            return i
    return 0 if any(first) else None


def list_sheets(xlsx_path: str) -> list[tuple[str, int, int]]:
    """Return (sheet_name, row_count, col_count) for every sheet in the workbook."""
    with _open_workbook(xlsx_path) as wb:
        return [(name, *_sheet_size(wb[name])) for name in wb.sheetnames]


def _open_workbook(xlsx_path: str):
    """Open a workbook read-only, for use in a `with` block that closes it.

    A read-only workbook keeps its file open until close() is called, and
    openpyxl's Workbook isn't a context manager itself, hence closing().
    """
    return closing(openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True))


def _sheet_size(ws) -> tuple[int, int]:
    """Return (row_count, col_count) for a read-only sheet, counting its cells if need be.

    In read-only mode openpyxl takes the size from the sheet's <dimension> element,
    and returns None when the file has none, as in Google Sheets exports. Counting
    is one pass over the rows, which extract() makes anyway. openpyxl's own
    calculate_dimension(force=True) would do the same, but raises UnboundLocalError
    on a sheet with no cells.
    """
    if ws.max_row is not None and ws.max_column is not None:
        return ws.max_row, ws.max_column
    rows = cols = 0
    for row in ws.iter_rows():
        # Read-only rows are padded with empty cells on the left only, so the
        # last cell is a real one, carrying its own row and column.
        if row:
            rows = row[-1].row
            cols = max(cols, row[-1].column)
    return rows, cols


def _pick_sheet(sheets: list[tuple[str, int, int]]) -> str:
    return max(sheets, key=lambda s: s[1] * s[2])[0]


def extract(xlsx_path: str, output_csv: str, sheet_name: str | None = None) -> int:
    sheets = list_sheets(xlsx_path)
    if not sheets:
        print(f"ERROR: no sheets found in {xlsx_path}", file=sys.stderr)
        return 1

    print("  Workbook sheets: " + ", ".join(f"{n} ({r}x{c})" for n, r, c in sheets), flush=True)

    if sheet_name is None:
        if len(sheets) > 1:
            sheet_name = _pick_sheet(sheets)
            print(
                f"  Multiple sheets found — auto-selected largest: '{sheet_name}' "
                "(pass --sheet to override)",
                flush=True,
            )
        else:
            sheet_name = sheets[0][0]

    names = [s[0] for s in sheets]
    if sheet_name not in names:
        print(f"ERROR: sheet '{sheet_name}' not found. Available: {names}", file=sys.stderr)
        return 1

    with _open_workbook(xlsx_path) as wb:
        rows = list(wb[sheet_name].iter_rows(values_only=True))
    if not rows:
        print(f"ERROR: sheet '{sheet_name}' is empty", file=sys.stderr)
        return 1

    header_idx = find_header_row(rows)
    if header_idx is None:
        print(
            f"ERROR: sheet '{sheet_name}' has no header row: its first rows are blank or a "
            "title, and no row below them looks like a table header. Pass --sheet to pick a "
            "different sheet, or pre-clean the file.",
            file=sys.stderr,
        )
        return 1
    if header_idx:
        print(
            f"  Header found on row {header_idx + 1} (skipped {header_idx} title/blank rows)",
            flush=True,
        )
    header = _cells(rows[header_idx])
    rows = rows[header_idx:]

    out_path = Path(output_csv)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data_rows = 0
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for row in rows[1:]:
            if all(c is None or str(c).strip() == "" for c in row):
                continue
            # Excel cells routinely carry trailing/leading whitespace or soft
            # line breaks (e.g. "Numeric Values\n") that silently break exact
            # lookups downstream (type mapping, enum values) — strip here.
            writer.writerow(["" if c is None else str(c).strip() for c in row])
            data_rows += 1

    print(f"  Extracted CSV → {out_path}  ({data_rows} data rows)", flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser(description="Convert one sheet of an Excel workbook to CSV.")
    ap.add_argument("--input", required=True, help="Path to input .xlsx/.xls file")
    ap.add_argument("--output", required=True, help="Path for the output CSV file")
    ap.add_argument(
        "--sheet", default=None, help="Sheet name (default: auto-pick the largest sheet)"
    )
    args = ap.parse_args()
    sys.exit(extract(args.input, args.output, sheet_name=args.sheet))


if __name__ == "__main__":
    main()

"""Unit tests for vlmd_excel: reading Excel workbooks before format detection.

Put tests here for listing a workbook's sheets, choosing which sheet to use,
and writing the chosen sheet out as CSV. Build workbooks in tmp_path with
openpyxl rather than committing .xlsx files, so each test shows the layout it
depends on.
"""

import re
import zipfile

import openpyxl

import vlmd_excel


def _save(wb, path, *, record_size=True):
    """Save wb to path; with record_size=False, drop every sheet's <dimension>.

    openpyxl always writes <dimension>; Google Sheets exports, among others, leave
    it out, and in read-only mode openpyxl then can't say how big a sheet is.
    """
    wb.save(path)
    if record_size:
        return path
    sized = path.with_name(path.stem + "-sized.xlsx")
    path.rename(sized)
    with zipfile.ZipFile(sized) as src, zipfile.ZipFile(path, "w") as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename.startswith("xl/worksheets/"):
                data = re.sub(rb"<dimension [^>]*/>", b"", data)
            dst.writestr(item, data)
    return path


def _workbook(*sheets):
    """A workbook with one sheet per (title, rows) pair, rows as lists of values."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    return wb


# --- Sheet sizes ---
# list_sheets() reports each sheet's size whether or not the file records it,
# since _pick_sheet() chooses by size and the MCP server shows it to the agent.


def test_list_sheets_reads_recorded_size(tmp_path):
    wb = _workbook(("Codebook", [["name", "description", "type"]] * 5))
    path = _save(wb, tmp_path / "book.xlsx")
    assert vlmd_excel.list_sheets(str(path)) == [("Codebook", 5, 3)]


def test_list_sheets_counts_cells_when_size_not_recorded(tmp_path):
    wb = _workbook(("Codebook", [["name", "description", "type"]] * 5))
    path = _save(wb, tmp_path / "book.xlsx", record_size=False)
    assert vlmd_excel.list_sheets(str(path)) == [("Codebook", 5, 3)]


def test_list_sheets_counts_ragged_rows_and_gaps(tmp_path):
    # The widest row isn't the last, and rows 3 and 4 have no cells at all.
    wb = _workbook(("Codebook", [["a", "b"], ["a", "b", "c", "d"]]))
    wb["Codebook"]["B5"] = "x"
    path = _save(wb, tmp_path / "book.xlsx", record_size=False)
    assert vlmd_excel.list_sheets(str(path)) == [("Codebook", 5, 4)]


def test_list_sheets_reports_empty_unsized_sheet_as_zero(tmp_path):
    wb = _workbook(("Empty", []), ("Codebook", [["name", "description"]]))
    path = _save(wb, tmp_path / "book.xlsx", record_size=False)
    assert vlmd_excel.list_sheets(str(path)) == [("Empty", 0, 0), ("Codebook", 1, 2)]


# --- Choosing a sheet ---


def test_pick_sheet_chooses_largest_when_sizes_not_recorded(tmp_path):
    wb = _workbook(
        ("Notes", [["About this codebook"]]),
        ("Codebook", [["name", "description", "type"]] * 10),
    )
    path = _save(wb, tmp_path / "book.xlsx", record_size=False)
    assert vlmd_excel._pick_sheet(vlmd_excel.list_sheets(str(path))) == "Codebook"

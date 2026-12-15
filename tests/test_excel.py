"""Unit tests for vlmd_excel: reading Excel workbooks before format detection.

Put tests here for listing a workbook's sheets, choosing which sheet to use,
finding its header row, and writing the chosen sheet out as CSV. Build workbooks
in tmp_path with openpyxl rather than committing .xlsx files, so each test shows
the layout it depends on. Sheet fixtures from real dictionaries belong in
tests/suite.
"""

import csv
import re
import zipfile

import openpyxl
import pytest

import vlmd_excel
from vlmd_excel import find_header_row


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


# --- Closing the workbook ---
# A read-only workbook holds its file open until close() is called, which on
# Windows stops the input being moved or deleted while the process runs (as in
# the MCP server). Every workbook vlmd_excel opens must be closed, on error
# paths too.


@pytest.fixture
def opened_workbooks(monkeypatch):
    """Record every workbook vlmd_excel loads, and whether it was closed."""
    opened = []
    load = openpyxl.load_workbook

    def spy(*args, **kwargs):
        wb = load(*args, **kwargs)
        record = {"closed": False}
        close = wb.close

        def tracked_close():
            record["closed"] = True
            close()

        wb.close = tracked_close
        opened.append(record)
        return wb

    monkeypatch.setattr(vlmd_excel.openpyxl, "load_workbook", spy)
    return opened


def test_list_sheets_closes_workbook(tmp_path, opened_workbooks):
    path = _save(_workbook(("Codebook", [["name"]])), tmp_path / "book.xlsx")
    vlmd_excel.list_sheets(str(path))
    assert opened_workbooks and all(r["closed"] for r in opened_workbooks)


def test_extract_closes_workbooks(tmp_path, opened_workbooks):
    path = _save(_workbook(("Codebook", [["name"], ["age"]])), tmp_path / "book.xlsx")
    assert vlmd_excel.extract(str(path), str(tmp_path / "out.csv")) == 0
    assert opened_workbooks and all(r["closed"] for r in opened_workbooks)


def test_extract_closes_workbooks_when_sheet_is_empty(tmp_path, opened_workbooks):
    path = _save(_workbook(("Empty", [])), tmp_path / "book.xlsx")
    assert vlmd_excel.extract(str(path), str(tmp_path / "out.csv")) == 1
    assert opened_workbooks and all(r["closed"] for r in opened_workbooks)


# --- Finding the header row ---
# Row 1 is the header unless it is blank or a title; only then is a later row searched for.

HEADER = ("Field_ID", "Field_Name", "Field_Description", "Valid_Values")


def test_header_on_the_first_row():
    assert find_header_row([HEADER, ("a", "b", "c", "d")]) == 0


def test_two_column_header_is_kept():
    assert find_header_row([("name", "description"), ("a", "b")]) == 0


def test_sparse_header_on_the_first_row_is_kept():
    # Two filled cells with gaps: a real header, so a later denser row is not searched for.
    rows = [("name", None, None, "description"), ("Field_ID", "Field_Name", "Field_Description")]
    assert find_header_row(rows) == 0


def test_title_and_blank_rows_above_the_header():
    rows = [
        ("Demographics(DEM)", None, None, None),
        ("Version 7.00", None, None, None),
        (None, None, None, None),
        HEADER,
        ("PROJID", "Participant ID", None, None),
    ]
    assert find_header_row(rows) == 3


def test_blank_first_row():
    assert find_header_row([(None, None), (None, None), HEADER]) == 2


def test_numeric_row_is_not_a_header():
    rows = [("Title", None, None), (1, 2, 3), ("name", "type", "description")]
    assert find_header_row(rows) == 2


def test_gappy_row_is_not_a_header():
    rows = [("Title", None, None, None), ("a", None, None, "b"), HEADER]
    assert find_header_row(rows) == 2


def test_single_column_sheet_keeps_row_one():
    assert find_header_row([("name",), ("a",), ("b",)]) == 0


def test_empty_sheet_has_no_header():
    assert find_header_row([(None, None), (None, None)]) is None
    assert find_header_row([]) is None


# --- Extracting a sheet ---


def test_extract_writes_the_header_row_and_what_is_below(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DEM"
    ws.append(["Demographics(DEM)"])
    ws.append([])
    ws.append(list(HEADER))
    ws.append(["PROJID", "Participant ID", None, None])
    path = tmp_path / "in.xlsx"
    wb.save(path)

    out = tmp_path / "out.csv"
    assert vlmd_excel.extract(str(path), str(out)) == 0
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows == [list(HEADER), ["PROJID", "Participant ID", "", ""]]

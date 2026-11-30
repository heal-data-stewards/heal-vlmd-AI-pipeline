"""Unit tests for vlmd_excel: choosing the header row of a sheet.

Put tests here for `find_header_row` called on small inline lists of rows, and for
`extract` on a workbook built in `tmp_path`. Sheet fixtures from real dictionaries
belong in tests/suite.
"""

import csv

import openpyxl

import vlmd_excel
from vlmd_excel import find_header_row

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

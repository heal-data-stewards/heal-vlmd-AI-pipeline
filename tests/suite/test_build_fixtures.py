"""Tests for build_fixtures.py, the script that cuts fixture excerpts out of local source files.

Put tests here for its row selection, redaction and per-format extraction, called directly
on small in-memory tables or temp files, never on a real source dictionary.
"""

import sys
import types

import build_fixtures
import pytest

# --- Usage errors ---
# Bad --pages or --match values exit with a message, not a traceback.


@pytest.fixture
def two_page_pdf(monkeypatch):
    """A stand-in pypdf whose reader always has two pages, so these tests don't need a PDF."""

    class PdfReader:
        def __init__(self, path):
            self.pages = ["page 1", "page 2"]

    class PdfWriter:
        def __init__(self):
            self.pages = []

        def add_page(self, page):
            self.pages.append(page)

        def write(self, f):
            f.write(repr(self.pages).encode())

    monkeypatch.setitem(
        sys.modules, "pypdf", types.SimpleNamespace(PdfReader=PdfReader, PdfWriter=PdfWriter)
    )


def test_pdf_without_pages_is_a_usage_error(two_page_pdf, tmp_path):
    with pytest.raises(SystemExit, match="needs --pages"):
        build_fixtures.extract_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", {})


def test_pdf_page_past_the_end_is_a_usage_error(two_page_pdf, tmp_path):
    with pytest.raises(SystemExit, match=r"out of range: in.pdf has 2 pages"):
        build_fixtures.extract_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", {"pages": "2-3"})


def test_pdf_pages_in_range_are_copied(two_page_pdf, tmp_path):
    build_fixtures.extract_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", {"pages": "2"})
    assert (tmp_path / "out.pdf").read_text() == "['page 2']"


def test_pdf_redact_is_refused_because_pages_are_copied_unchanged(two_page_pdf, tmp_path):
    args = {"pages": "1", "redact": ["Smith=>NAME"]}
    with pytest.raises(SystemExit, match="can't be applied to a PDF"):
        build_fixtures.extract_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", args)
    assert not (tmp_path / "out.pdf").exists()


def test_match_column_missing_from_header_names_the_sheet_and_columns():
    rows = [["a", "b"], ["1", "2"]]
    with pytest.raises(SystemExit, match=r"'Field Type' is not in the header of sheet 'S2'.*'a'"):
        build_fixtures.select_rows(rows, {"match": ["Field Type=x"]}, sheet="S2")


def test_match_column_missing_from_a_csv_header_names_no_sheet():
    with pytest.raises(SystemExit, match=r"^--match column 'c' is not in the header \(row 1\)"):
        build_fixtures.select_rows([["a", "b"], ["1", "2"]], {"match": ["c=x"]})


def test_match_selects_rows_whose_column_matches():
    rows = [["a", "b"], ["1", "2"], ["3", "x"]]
    assert build_fixtures.select_rows(rows, {"first": 0, "match": ["b=x"]}) == [
        ["a", "b"],
        ["3", "x"],
    ]


# --- xlsx excerpts ---
# extract_xlsx on a small workbook written to a temp dir.


def _workbook(path, sheets):
    """Write a workbook with one header row per sheet; `sheets` maps name -> sheet_state."""
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, state in sheets.items():
        ws = wb.create_sheet(name)
        ws.append(["Variable", "Label"])
        ws.append(["x", "X"])
    # openpyxl won't save a workbook with every sheet hidden, so hide them after creating all.
    for name, state in sheets.items():
        wb[name].sheet_state = state
    wb.save(path)
    return path


def test_xlsx_excerpt_of_only_hidden_sheets_makes_one_visible(tmp_path):
    import openpyxl

    src = _workbook(tmp_path / "in.xlsx", {"Main": "visible", "Old": "hidden"})
    build_fixtures.extract_xlsx(src, tmp_path / "out.xlsx", {"sheets": ["Old"]})
    out = openpyxl.load_workbook(tmp_path / "out.xlsx")
    assert [(ws.title, ws.sheet_state) for ws in out.worksheets] == [("Old", "visible")]


def test_xlsx_excerpt_keeps_hidden_sheets_beside_a_visible_one(tmp_path):
    import openpyxl

    src = _workbook(tmp_path / "in.xlsx", {"Main": "visible", "Old": "hidden"})
    build_fixtures.extract_xlsx(src, tmp_path / "out.xlsx", {})
    out = openpyxl.load_workbook(tmp_path / "out.xlsx")
    assert [(ws.title, ws.sheet_state) for ws in out.worksheets] == [
        ("Main", "visible"),
        ("Old", "hidden"),
    ]


def test_xlsx_sheet_names_are_redacted_like_cells(tmp_path):
    import openpyxl

    src = _workbook(tmp_path / "in.xlsx", {"JaneSmith_Dict": "visible", "jane@uni.edu": "visible"})
    build_fixtures.extract_xlsx(src, tmp_path / "out.xlsx", {"redact": ["JaneSmith=>NAME"]})
    out = openpyxl.load_workbook(tmp_path / "out.xlsx")
    assert out.sheetnames == ["NAME_Dict", "redacted@example.org"]


def test_sheet_title_drops_characters_excel_refuses():
    assert build_fixtures._sheet_title("Smith", ["Smith=>a/b:c"]) == "a_b_c"
    assert len(build_fixtures._sheet_title("x" * 40, [])) == 31

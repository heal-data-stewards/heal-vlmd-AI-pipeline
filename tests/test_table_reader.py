"""Unit tests for table_reader: how every stage reads a delimited text file.

Put tests here for the encoding choice (`detect_encoding_bytes`), the delimiter
choice (`sniff_delimiter`), the record count and header read by `preview_table`
and `read_table`, and `short_row_mask`. They use small inline files written to
`tmp_path`; a test that needs a whole fixture belongs in tests/suite.
"""

import pytest

import table_reader
from table_reader import (
    detect_encoding_bytes,
    preview_table,
    read_table,
    short_row_mask,
    sniff_delimiter,
)

# --- Choosing the encoding ---
# UTF-8 first, then Mac Roman only on punctuation that is implausible as the
# capital letters it would otherwise be, then cp1252.

MAC_QUOTES = b"name,description\nq1,\xd2Quoted\xd3 text\n"


def test_utf8_and_ascii():
    assert detect_encoding_bytes("café".encode()) == "utf-8"
    assert detect_encoding_bytes(b"plain ascii") == "utf-8"


def test_utf8_bom_is_stripped_by_the_codec():
    assert detect_encoding_bytes(b"\xef\xbb\xbfname,description\n") == "utf-8-sig"


def test_utf16_bom():
    assert detect_encoding_bytes("name".encode("utf-16")) == "utf-16"


@pytest.mark.parametrize(
    "data",
    [
        MAC_QUOTES,  # “Quoted”
        b"a,it\xd5s here\n",  # it’s
        b"a,5 \xd0 6 years\n",  # 5 – 6 years
        b"a,word \xd1 word\n",  # spaced em dash
        b"a,5\xcamg\n",  # non-breaking space after a digit
    ],
)
def test_mac_roman_punctuation(data):
    assert detect_encoding_bytes(data) == "mac_roman"
    data.decode("mac_roman")


def test_mac_roman_decodes_to_curly_quotes():
    enc = detect_encoding_bytes(MAC_QUOTES)
    assert "“Quoted”" in MAC_QUOTES.decode(enc)


def test_cp1252_curly_quotes():
    data = b"name,description\nq1,\x93Quoted\x94 text\n"
    assert detect_encoding_bytes(data) == "cp1252"
    assert "“Quoted”" in data.decode("cp1252")


def test_accented_capitals_are_not_mistaken_for_mac_roman():
    # Ñ and Ó as letters in cp1252 text: no quote pair, no spaced dash.
    assert detect_encoding_bytes(b"a,NI\xd1O y \xd3SCAR\n") == "cp1252"


def test_cp1252_evidence_vetoes_mac_roman():
    # A cp1252 quote pair next to a pattern that would otherwise look like Mac Roman.
    data = b"a,\x93x\x94 and \xd2y\xd3\n"
    assert detect_encoding_bytes(data) == "cp1252"


def test_undefined_cp1252_bytes_fall_back_to_latin1():
    assert detect_encoding_bytes(b"a,\x81\x8d\n") == "latin-1"


# --- Choosing the delimiter ---
# Comma, tab, semicolon or pipe from the first records; the extension breaks ties.


def _write(tmp_path, name, text, encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return str(path)


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("a.csv", "name,description,type\nx,y,z\n", ","),
        ("a.tab", "name\tdescription\ttype\nx\ty\tz\n", "\t"),
        ("a.tsv", "name\tdescription\ttype\nx\ty\tz\n", "\t"),
        ("a.csv", "name;description;type\nx;y;z\n", ";"),
        ("a.txt", "name|description|type\nx|y|z\n", "|"),
        ("a.txt", "name\tdescription\ttype\nx\ty\tz\n", "\t"),
    ],
)
def test_sniff_delimiter(tmp_path, name, text, expected):
    assert sniff_delimiter(_write(tmp_path, name, text), "utf-8") == expected


def test_tab_file_whose_text_contains_commas(tmp_path):
    text = "name\tdescription\ttype\nx\ta, b, c\tz\ny\td, e, f\tz\n"
    assert sniff_delimiter(_write(tmp_path, "a.txt", text), "utf-8") == "\t"


def test_extension_decides_between_qualifying_delimiters(tmp_path):
    # Splits into 2 cells on comma and 2 on tab, consistently: the extension breaks the tie.
    text = "a,b\tc\nd,e\tf\n"
    assert sniff_delimiter(_write(tmp_path, "a.csv", text), "utf-8") == ","
    assert sniff_delimiter(_write(tmp_path, "a.tab", text), "utf-8") == "\t"


def test_one_column_file_defaults_to_comma(tmp_path):
    assert sniff_delimiter(_write(tmp_path, "a.txt", "name\nx\ny\n"), "utf-8") == ","


# --- Reading records and the header ---


def test_record_count_ignores_line_breaks_inside_cells(tmp_path):
    text = 'name,description\nx,"line one\nline two\n\nline four"\ny,plain\n'
    columns, rows, total = preview_table(_write(tmp_path, "a.csv", text), 5)
    assert columns == ["name", "description"]
    assert total == 2
    assert rows[0]["description"] == "line one\nline two\n\nline four"


def test_record_count_matches_read_table(tmp_path):
    lines = ["name,description"] + [f'n{i},"a\nb"' for i in range(12000)]
    path = _write(tmp_path, "a.csv", "\n".join(lines) + "\n")
    _, rows, total = preview_table(path, 5)
    assert total == len(read_table(path)) == 12000
    assert len(rows) == 5


def test_header_only_file(tmp_path):
    columns, rows, total = preview_table(_write(tmp_path, "a.csv", "name,description\n"), 5)
    assert (columns, rows, total) == (["name", "description"], [], 0)


def test_read_table_decodes_mac_roman_and_tab(tmp_path):
    text = "name\tdescription\nq1\t“Quoted” text\n"
    df = read_table(_write(tmp_path, "a.tab", text, encoding="mac_roman"))
    assert list(df.columns) == ["name", "description"]
    assert df.loc[0, "description"] == "“Quoted” text"


def test_utf8_bom_does_not_leak_into_the_first_column(tmp_path):
    df = read_table(_write(tmp_path, "a.csv", "﻿name,description\nx,y\n"))
    assert list(df.columns) == ["name", "description"]


# --- Rows shorter than the header ---


def test_short_row_mask_flags_only_short_rows(tmp_path):
    text = "a,b,c\n1,2,3\n4,,\n5,6\n7,8,9\n"
    path = _write(tmp_path, "a.csv", text)
    assert short_row_mask(path, len(read_table(path))) == [False, False, True, False]


def test_short_row_mask_flags_a_cut_off_last_row(tmp_path):
    path = _write(tmp_path, "a.csv", "a,b,c\n1,2,3\n4,cut o")
    assert short_row_mask(path, len(read_table(path))) == [False, True]


def test_short_row_mask_skips_blank_lines_like_pandas(tmp_path):
    path = _write(tmp_path, "a.csv", "a,b\n1,2\n\n3\n")
    assert len(read_table(path)) == 2
    assert short_row_mask(path, 2) == [False, True]


def test_short_row_mask_gives_up_when_counts_disagree(tmp_path):
    path = _write(tmp_path, "a.csv", "a,b\n1,2\n3\n")
    assert short_row_mask(path, 5) == [False] * 5


def test_module_constants_are_sane():
    assert set(table_reader.DELIMITERS) == {",", "\t", ";", "|"}

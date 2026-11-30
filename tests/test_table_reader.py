"""Unit tests for table_reader: how every stage reads a delimited text file.

Put tests here for the encoding choice, the delimiter choice, the record count and
header read by `preview_table` and `read_table`, and `short_row_mask`. They use small
inline files written to `tmp_path`; a test that needs a whole fixture belongs in
tests/suite.
"""

import pytest

from table_reader import preview_table, read_table, sniff_delimiter


def _write(tmp_path, name, text, encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return str(path)


# --- Choosing the delimiter ---
# Comma, tab, semicolon or pipe from the first records; the extension breaks ties.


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


def test_read_table_splits_a_tab_file(tmp_path):
    df = read_table(_write(tmp_path, "a.tab", "name\tdescription\nq1\ttext\n"))
    assert list(df.columns) == ["name", "description"]

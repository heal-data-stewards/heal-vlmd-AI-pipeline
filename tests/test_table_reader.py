"""Unit tests for table_reader: how every stage reads a delimited text file.

Put tests here for the encoding choice, the delimiter choice, the record count and
header read by `preview_table` and `read_table`, and `short_row_mask`. They use small
inline files written to `tmp_path`; a test that needs a whole fixture belongs in
tests/suite.
"""

from table_reader import preview_table, read_table


def _write(tmp_path, name, text, encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return str(path)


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

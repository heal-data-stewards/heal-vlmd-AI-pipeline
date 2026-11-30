"""Unit tests for vlmd_convert: turning input rows into VLMD fields.

Put tests here for the converter's functions called directly with small
inline inputs: parse_levels(), column resolution (resolve_column_spec,
resolve_all_columns), row_to_vlmd_field(), encoding cleanup
(clean_field_encoding) and the lint flags (flag_field). A test that needs a
whole input file and runs the pipeline belongs in test_examples.py.
"""

import json
from pathlib import Path

import pytest

from vlmd_convert import convert, parse_levels

JSON_ARRAY = {"format": "json_array", "value_key": "value", "label_key": "label"}
PIPE = {"format": "pipe_separated", "pair_separator": ",", "choice_separator": "|"}

# --- Parsing each levels.format ---
# parse_levels() with each `levels.format` value a format YAML can name. A new
# value in vlmd_convert needs a test here.


def test_json_array():
    raw = '[{"label": "Male", "value": "1"}, {"label": "Female", "value": "2"}]'
    assert parse_levels(raw, JSON_ARRAY) == (["1", "2"], {"1": "Male", "2": "Female"})


def test_pipe_separated():
    assert parse_levels("1, Yes | 0, No", PIPE) == (["1", "0"], {"1": "Yes", "0": "No"})


def test_comma_separated():
    assert parse_levels("red, green, blue", {"format": "comma_separated"}) == (
        ["red", "green", "blue"],
        {"red": "red", "green": "green", "blue": "blue"},
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('[{"label": "Yes", "value": "1"}]', (["1"], {"1": "Yes"})),
        ("1, Yes | 0, No", (["1", "0"], {"1": "Yes", "0": "No"})),
    ],
)
def test_auto_detect(raw, expected):
    assert parse_levels(raw, {"format": "auto_detect"}) == expected


# --- Input with no levels ---
# Blank cells, pandas' "nan", and a missing or unknown levels spec all give no
# levels rather than an error.


@pytest.mark.parametrize("raw", ["", "nan", "NaN", "  "])
def test_blank_input_has_no_levels(raw):
    assert parse_levels(raw, JSON_ARRAY) == ([], {})


def test_no_spec_or_unknown_format_has_no_levels():
    assert parse_levels("1, Yes", None) == ([], {})
    assert parse_levels("1, Yes", {"format": "not-a-format"}) == ([], {})


# --- Rows shorter than the header ---
# A file cut off mid-row: the row converts with its missing cells empty, and is flagged
# `truncated_row` for review rather than padded silently.


def test_row_shorter_than_header_is_flagged(tmp_path):
    root = Path(__file__).parent.parent
    src = tmp_path / "in.csv"
    src.write_text(
        "Variable / Field Name,Form Name,Section Header,Field Type,Field Label,Field Note\n"
        "age,demo,,text,Age in years,\n"
        "weight,demo,,text,Weight in kg,\n"
        "intro,demo,,descriptive,Welcome to the stu",
        encoding="utf-8",
    )
    fields, lint = tmp_path / "fields.json", tmp_path / "lint.json"
    assert convert(str(src), str(root / "formats" / "redcap.yaml"), str(fields), str(lint)) == 0

    assert [f["name"] for f in json.loads(fields.read_text(encoding="utf-8"))] == [
        "age",
        "weight",
        "intro",
    ]
    flagged = {r["name"]: r["issues"] for r in json.loads(lint.read_text(encoding="utf-8"))}
    assert "truncated_row" in flagged["intro"]
    assert "age" not in flagged and "weight" not in flagged

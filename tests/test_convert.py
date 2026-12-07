"""Unit tests for vlmd_convert: turning input rows into VLMD fields.

Put tests here for the converter's functions called directly with small
inline inputs: parse_levels(), column resolution (resolve_column_spec,
resolve_all_columns), row_to_vlmd_field(), encoding cleanup
(clean_field_encoding), the lint flags (flag_field) and column overrides
(column_mapping, apply_column_overrides). A test that needs a
whole input file and runs the pipeline belongs in test_examples.py.
"""

import json
from pathlib import Path

import pytest

from vlmd_convert import (
    ColumnOverrideError,
    apply_column_overrides,
    column_mapping,
    convert,
    parse_levels,
)

GENERIC = Path(__file__).resolve().parent.parent / "formats" / "generic-csv.yaml"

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


# --- Column overrides from the review screen ---
# apply_column_overrides() on small specs, and convert() on a file, since the
# override has to reach the written fields.

SPEC = {
    "name_column": "var",
    "description_column": {"combine": ["header", "text"]},
    "section": {"primary_column": "domain", "fallback_column": "table"},
    "type_mapping": {"source_column": "kind", "lookup": {"num": "number"}},
    "custom_columns": ["note"],
    "excluded_columns": [{"column": "extra", "reason": "unused"}],
}
COLUMNS = ["var", "header", "text", "domain", "table", "kind", "note", "extra"]


def test_column_mapping_reports_the_first_of_several_columns():
    assert column_mapping(SPEC, COLUMNS) == {
        "name": "var",
        "description": "header",
        "title": None,
        "type": "kind",
        "section": "domain",
    }
    assert column_mapping(SPEC, ["var", "text", "table"])["section"] == "table"


def test_sending_the_reported_mapping_back_changes_nothing():
    # Otherwise approving the review screen untouched would drop the joined and
    # fallback columns.
    assert apply_column_overrides(SPEC, column_mapping(SPEC, COLUMNS), COLUMNS) == SPEC


def test_an_override_keeps_the_displaced_columns_and_leaves_the_spec_alone():
    new = apply_column_overrides(SPEC, {"description": "note", "title": "extra"}, COLUMNS)
    assert new["description_column"] == "note"
    assert new["title_column"] == "extra"
    assert new["custom_columns"] == ["header", "text"]
    assert new["excluded_columns"] == []
    assert SPEC["description_column"] == {"combine": ["header", "text"]}


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"levels": "note"}, "Unknown column_overrides key"),
        ({"description": "nope"}, "isn't a column"),
        ({"description": 3}, "isn't a column"),
        ({"name": None}, "needs a name"),
        (["description"], "must be an object"),
    ],
)
def test_a_bad_override_is_refused(overrides, message):
    with pytest.raises(ColumnOverrideError, match=message):
        apply_column_overrides(SPEC, overrides, COLUMNS)


def test_convert_reads_the_chosen_columns(tmp_path):
    (tmp_path / "in.csv").write_text(
        "Item,Wording,Kind,Group\nage,Age in years,integer,Demographics\n", encoding="utf-8"
    )
    rc = convert(
        str(tmp_path / "in.csv"),
        str(GENERIC),
        str(tmp_path / "fields.json"),
        str(tmp_path / "lint.json"),
        column_overrides={
            "name": "Item",
            "description": "Wording",
            "type": "Kind",
            "section": "Group",
        },
    )
    assert rc == 0
    assert json.loads((tmp_path / "fields.json").read_text("utf-8")) == [
        {
            "name": "age",
            "description": "Age in years",
            "type": "integer",
            "section": "Demographics",
        }
    ]


def test_convert_writes_nothing_for_a_bad_override(tmp_path):
    (tmp_path / "in.csv").write_text("name\nage\n", encoding="utf-8")
    with pytest.raises(ColumnOverrideError):
        convert(
            str(tmp_path / "in.csv"),
            str(GENERIC),
            str(tmp_path / "fields.json"),
            str(tmp_path / "lint.json"),
            column_overrides={"name": "missing"},
        )
    assert not (tmp_path / "fields.json").exists()

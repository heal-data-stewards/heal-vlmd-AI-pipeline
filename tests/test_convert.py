"""Unit tests for vlmd_convert: turning input rows into VLMD fields.

Put tests here for the converter's functions called directly with small
inline inputs: parse_levels(), column resolution (resolve_column_spec,
resolve_all_columns), row_to_vlmd_field(), encoding cleanup
(clean_field_encoding) and the lint flags (flag_field). A test that needs a
whole input file and runs the pipeline belongs in test_examples.py.
"""

from pathlib import Path

import pytest
import yaml

from vlmd_convert import parse_levels, resolve_all_columns, row_to_vlmd_field

ROOT = Path(__file__).parent.parent

JSON_ARRAY = {"format": "json_array", "value_key": "value", "label_key": "label"}
PIPE = {"format": "pipe_separated", "pair_separator": ",", "choice_separator": "|"}
PIPE_EITHER = {**PIPE, "pair_separator": [",", ":"]}

# --- Parsing each levels.format ---
# parse_levels() with each `levels.format` value a format YAML can name. A new
# value in vlmd_convert needs a test here.


def test_json_array():
    raw = '[{"label": "Male", "value": "1"}, {"label": "Female", "value": "2"}]'
    assert parse_levels(raw, JSON_ARRAY) == (["1", "2"], {"1": "Male", "2": "Female"})


def test_pipe_separated():
    assert parse_levels("1, Yes | 0, No", PIPE) == (["1", "0"], {"1": "Yes", "0": "No"})


def test_pipe_separated_with_several_pair_separators():
    # The separator that comes first splits the choice; later ones stay in the label.
    raw = "1: Male | 2, Female | 3: Other, specify: text | 4"
    assert parse_levels(raw, PIPE_EITHER) == (
        ["1", "2", "3", "4"],
        {"1": "Male", "2": "Female", "3": "Other, specify: text", "4": "4"},
    )
    assert parse_levels("1: Male", PIPE) == (["1: Male"], {"1: Male": "1: Male"})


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


# --- Converting one REDCap row ---
# row_to_vlmd_field() with the real formats/redcap.yaml and a hand-made row, for what the
# REDCap layout needs beyond a column-to-property mapping.

REDCAP = yaml.safe_load((ROOT / "formats" / "redcap.yaml").read_text(encoding="utf-8"))


def redcap_field(columns: dict, spec: dict = REDCAP) -> dict:
    """Convert one REDCap row. `columns` are the cells that matter; the rest are blank."""
    row = {"Variable / Field Name": "x", "Field Label": "A field", **columns}
    return row_to_vlmd_field(row, spec, resolve_all_columns(spec, set(row)))


def test_redcap_text_validation_limits_become_constraints():
    field = redcap_field(
        {
            "Field Type": "text",
            "Text Validation Type OR Show Slider Number": "integer",
            "Text Validation Min": "18",
            "Text Validation Max": "99",
        }
    )
    assert field["type"] == "integer"
    assert field["constraints"] == {"minimum": 18, "maximum": 99}
    assert "Text Validation Min" not in field.get("custom", {})
    assert "Text Validation Max" not in field.get("custom", {})


def test_redcap_date_limit_is_not_a_numeric_constraint():
    field = redcap_field(
        {
            "Field Type": "text",
            "Text Validation Type OR Show Slider Number": "date_ymd",
            "Text Validation Min": "2020-01-01",
        }
    )
    assert "constraints" not in field
    assert field["custom"]["Text Validation Min"] == "2020-01-01"


def test_redcap_calc_formula_is_not_a_choice_list():
    # Commas and pipes inside a formula must not be read as choice separators.
    for formula in ('round(datediff([dob],[d],"y"),1)', "if([a]=1,1|2,0)", "[a]+[b]"):
        field = redcap_field(
            {"Field Type": "calc", "Choices, Calculations, OR Slider Labels": formula}
        )
        assert field["type"] == "number"
        assert "constraints" not in field
        assert "enumLabels" not in field
        assert field["custom"]["Calculation"] == formula


@pytest.mark.parametrize(
    ("minimum", "maximum", "expected"),
    [
        ("", "", {"minimum": 0, "maximum": 100}),  # no limits: REDCap's 0-100
        ("", "6", {"minimum": 0, "maximum": 6}),
        ("1", "", {"minimum": 1, "maximum": 100}),
        ("1", "10", {"minimum": 1, "maximum": 10}),
    ],
)
def test_redcap_slider_range(minimum, maximum, expected):
    field = redcap_field(
        {
            "Field Type": "slider",
            "Choices, Calculations, OR Slider Labels": "No pain |  | Worst pain",
            "Text Validation Min": minimum,
            "Text Validation Max": maximum,
        }
    )
    assert field["constraints"] == expected
    assert "enum" not in field["constraints"]
    assert field["custom"]["Slider Labels"] == "No pain |  | Worst pain"


def test_redcap_choice_types_still_give_an_enum():
    field = redcap_field(
        {"Field Type": "radio", "Choices, Calculations, OR Slider Labels": "1, Yes | 0, No"}
    )
    assert field["constraints"]["enum"] == ["1", "0"]
    assert field["enumLabels"] == {"1": "Yes", "0": "No"}
    assert "Slider Labels" not in field.get("custom", {})


def test_levels_by_type_is_ignored_without_its_column():
    """A header with no Field Type column can't tell a slider from a radio, so it parses choices."""
    row = {
        "Variable / Field Name": "x",
        "Choices, Calculations, OR Slider Labels": "1, Yes | 0, No",
    }
    resolved = resolve_all_columns(REDCAP, set(row))
    assert row_to_vlmd_field(row, REDCAP, resolved)["constraints"]["enum"] == ["1", "0"]


def test_redcap_variable_name_column_is_the_name():
    """A REDCap-layout workbook that says `Variable Name` instead of `Variable / Field Name`."""
    row = {"Variable Name": "age_fc1", "Field Label": "Age", "Field Type": "string"}
    field = row_to_vlmd_field(row, REDCAP, resolve_all_columns(REDCAP, set(row)))
    assert field["name"] == "age_fc1"
    assert field["type"] == "string"


def test_redcap_standard_name_column_wins_over_the_alias():
    row = {"Variable / Field Name": "a", "Variable Name": "b", "Field Label": "x"}
    field = row_to_vlmd_field(row, REDCAP, resolve_all_columns(REDCAP, set(row)))
    assert field["name"] == "a"


@pytest.mark.parametrize("hint", ["[mm/dd/yyyy]", "[##]", " [Open Text] "])
def test_redcap_bracketed_placeholder_is_not_a_choice_list(hint):
    row = {"Variable / Field Name": "x", "Choices, Calculations, OR Slider Labels": hint}
    field = row_to_vlmd_field(row, REDCAP, resolve_all_columns(REDCAP, set(row)))
    assert "constraints" not in field
    assert field["custom"]["Choices, Calculations, OR Slider Labels"] == hint.strip()


def test_redcap_colon_choices_without_field_type():
    """A sheet with no Field Type column (hand-edited REDCap) still gives enum and labels."""
    raw = "1: Male | 2: Female | 3: Unknown | 4: Other, specify: [Open Text]"
    row = {"Variable / Field Name": "SEX", "Choices, Calculations, OR Slider Labels": raw}
    field = row_to_vlmd_field(row, REDCAP, resolve_all_columns(REDCAP, set(row)))
    assert field["constraints"]["enum"] == ["1", "2", "3", "4"]
    assert field["enumLabels"]["4"] == "Other, specify: [Open Text]"

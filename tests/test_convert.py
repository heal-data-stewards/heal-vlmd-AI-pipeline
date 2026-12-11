"""Unit tests for vlmd_convert: turning input rows into VLMD fields.

Put tests here for the converter's functions called directly with small
inline inputs: parse_levels(), column resolution (resolve_column_spec,
resolve_all_columns), row_to_vlmd_field(), encoding cleanup
(clean_field_encoding), the lint flags (flag_field), column overrides
(column_mapping, apply_column_overrides) and reading a CSV already in the HEAL layout
(read_heal_csv). A test that needs a whole input file and runs the pipeline belongs in
test_examples.py.
"""

import json
from pathlib import Path

import pytest

import vlmd_convert
from vlmd_convert import (
    ColumnOverrideError,
    apply_column_overrides,
    column_mapping,
    convert,
    parse_levels,
    read_heal_csv,
)

ROOT = Path(__file__).parent.parent
GENERIC = ROOT / "formats" / "generic-csv.yaml"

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


def test_a_heal_csv_accepts_its_reported_mapping_but_not_a_change():
    spec = {"input_reader": "heal_csv", "name_column": "name", "description_column": "description"}
    columns = ["name", "description", "notes"]
    assert apply_column_overrides(spec, column_mapping(spec, columns), columns) is spec
    assert apply_column_overrides(spec, {"name": None, "title": None}, columns) is spec
    with pytest.raises(ColumnOverrideError, match="don't apply"):
        apply_column_overrides(spec, {"description": "notes"}, columns)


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


# --- A CSV already in the HEAL layout ---
# read_heal_csv() hands the file to healdata_utils' own reader and drops what the file left
# empty; convert() with formats/heal-csv.yaml then runs the usual lint on those fields.

HEAL_HEADER = (
    "section,name,title,description,type,constraints.maxLength,constraints.enum,"
    "constraints.minimum,enumLabels,missingValues,custom"
)


def _heal_csv(tmp_path, *rows, header=HEAL_HEADER, filename="heal.csv"):
    path = tmp_path / filename
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return str(path)


def test_read_heal_csv_maps_every_column_to_its_property(tmp_path):
    path = _heal_csv(
        tmp_path,
        "Demographics,sex,Sex,Sex at birth,integer,,1|2,0,1=Male|2=Female,99,unit=none",
        "Demographics,age,Age,Age in years,integer,,,,,,",
    )
    field, _ = read_heal_csv(path)
    assert field == {
        "section": "Demographics",
        "name": "sex",
        "title": "Sex",
        "description": "Sex at birth",
        "type": "integer",
        "constraints": {"enum": ["1", "2"], "minimum": 0},
        "enumLabels": {"1": "Male", "2": "Female"},
        "missingValues": ["99"],
        "custom": {"unit": "none"},
    }


def test_read_heal_csv_leaves_out_what_the_file_left_empty(tmp_path):
    (field,) = read_heal_csv(_heal_csv(tmp_path, ",id,,A participant identifier,string,,,,,,"))
    assert field == {"name": "id", "description": "A participant identifier", "type": "string"}


def test_read_heal_csv_brings_an_earlier_layout_up_to_date(tmp_path):
    """The layout used `module` for `section` and `encodings` for `enumLabels`."""
    header = "module,name,description,type,constraints.enum,encodings"
    path = _heal_csv(
        tmp_path, "Intake,race,Self-reported race,integer,1|2,1=White|2=Black", header=header
    )
    (field,) = read_heal_csv(path)
    assert field["section"] == "Intake"
    assert field["enumLabels"] == {"1": "White", "2": "Black"}
    assert "module" not in field and "encodings" not in field


def test_read_heal_csv_keeps_the_custom_of_a_one_row_file(tmp_path):
    """healdata_utils moves a value every field shares to the document root; it is put back."""
    (field,) = read_heal_csv(_heal_csv(tmp_path, ",id,,An identifier,string,,,,,,unit=y"))
    assert field["custom"] == {"unit": "y"}


def test_read_heal_csv_keeps_properties_every_row_shares_on_each_field(tmp_path):
    header = "name,description,type,custom,standardsMappings[0].instrument.url,schemaVersion"
    path = _heal_csv(
        tmp_path,
        "a,Field A,integer,source=REDCap,https://example.org/i,0.2.0",
        "b,Field B,string,source=REDCap,https://example.org/i,0.2.0",
        header=header,
    )
    for field in read_heal_csv(path):
        assert field["custom"] == {"source": "REDCap"}
        assert field["standardsMappings"] == [{"instrument": {"url": "https://example.org/i"}}]
        assert "schemaVersion" not in field  # the pipeline writes its own


def test_read_heal_csv_keeps_each_rows_own_dotted_custom_values(tmp_path):
    """healdata_utils would give every row one shared dict, holding the last row's values."""
    header = "name,description,type,custom,custom.unit,custom.source.system"
    path = _heal_csv(
        tmp_path,
        "a,Field A,integer,note=x,kg,REDCap",
        "b,Field B,integer,,cm,",
        "c,Field C,string,,,",
        header=header,
    )
    a, b, c = read_heal_csv(path)
    assert a["custom"] == {"note": "x", "unit": "kg", "source": {"system": "REDCap"}}
    assert b["custom"] == {"unit": "cm"}
    assert "custom" not in c


def test_read_heal_csv_keeps_a_constraint_that_is_not_a_whole_number_as_written(tmp_path, capsys):
    """healdata_utils would cut 1.5 down to 1, and fail the whole file on a date."""
    header = "name,description,type,constraints.minimum,constraints.maximum"
    path = _heal_csv(
        tmp_path,
        "dose,Dose in mg,number,0.5,10.0",
        "visit,Visit date,date,,2020-12-31",
        "age,Age in years,integer,0,120",
        header=header,
    )
    dose, visit, age = read_heal_csv(path)
    assert dose["constraints"] == {"minimum": 0.5, "maximum": 10}
    assert visit["constraints"] == {"maximum": "2020-12-31"}
    assert age["constraints"] == {"minimum": 0, "maximum": 120}
    out = capsys.readouterr().out
    assert "WARNING: 2 constraint value(s) are not whole numbers" in out
    assert "dose constraints.minimum='0.5'" in out


@pytest.mark.parametrize("value", [0, False, "0"])
def test_dropping_empty_values_keeps_zero_and_false(value):
    assert vlmd_convert._drop_empty({"a": value, "b": "", "c": {}, "d": [], "e": None}) == {
        "a": value
    }


def test_convert_a_heal_csv_writes_the_fields_and_flags_a_missing_description(tmp_path):
    path = _heal_csv(
        tmp_path,
        ",id,,A participant identifier assigned at enrollment,string,,,,,,",
        ",age,,,integer,,,,,,",
    )
    fields, lint = tmp_path / "fields.json", tmp_path / "lint.json"
    rc = convert(path, str(ROOT / "formats" / "heal-csv.yaml"), str(fields), str(lint))

    assert rc == 0
    assert [f["name"] for f in json.loads(fields.read_text(encoding="utf-8"))] == ["id", "age"]
    flagged = {r["name"]: r["issues"] for r in json.loads(lint.read_text(encoding="utf-8"))}
    assert flagged == {"age": ["missing_description"]}


@pytest.mark.parametrize("filename", ["heal.CSV", "heal.txt", "heal"])
def test_convert_a_heal_csv_does_not_depend_on_the_file_extension(tmp_path, filename):
    """Given a path, healdata_utils picks the separator from a lowercase .csv or .tsv only."""
    path = _heal_csv(
        tmp_path,
        ",id,,A participant identifier assigned at enrollment,string,,,,,,",
        filename=filename,
    )
    fields, lint = tmp_path / "fields.json", tmp_path / "lint.json"
    rc = convert(path, str(ROOT / "formats" / "heal-csv.yaml"), str(fields), str(lint))

    assert rc == 0
    assert [f["name"] for f in json.loads(fields.read_text(encoding="utf-8"))] == ["id"]


def test_convert_a_heal_csv_that_healdata_utils_cannot_read_stops_with_an_error(
    tmp_path, monkeypatch, capsys
):
    def cannot_read(file_path):
        raise ValueError("bad cell")

    monkeypatch.setattr(vlmd_convert, "read_heal_csv", cannot_read)
    path = _heal_csv(tmp_path, ",id,,An identifier for the participant,string,,,,,,")
    rc = convert(
        path,
        str(ROOT / "formats" / "heal-csv.yaml"),
        str(tmp_path / "f.json"),
        str(tmp_path / "l.json"),
    )

    assert rc == 1
    assert "could not read" in capsys.readouterr().err
    assert not (tmp_path / "f.json").exists()


def test_convert_a_heal_csv_warns_when_source_rows_cannot_be_matched_to_fields(
    tmp_path, monkeypatch, capsys
):
    """healdata_utils read one field fewer than the file has rows (a blank row, say)."""
    monkeypatch.setattr(
        vlmd_convert,
        "read_heal_csv",
        lambda path: [{"name": "id", "description": "A participant id"}],
    )
    path = _heal_csv(
        tmp_path,
        ",id,,A participant identifier assigned at enrollment,string,,,,,,",
        ",age,,Age of the participant in years,integer,,,,,,",
    )
    fields, lint = tmp_path / "fields.json", tmp_path / "lint.json"
    rc = convert(path, str(ROOT / "formats" / "heal-csv.yaml"), str(fields), str(lint))

    assert rc == 0
    assert (
        "WARNING: the file has 2 rows but healdata_utils read 1 fields" in capsys.readouterr().out
    )

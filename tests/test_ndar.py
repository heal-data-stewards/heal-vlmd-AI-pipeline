"""Unit tests for vlmd_ndar: turning an NDA structure definition into VLMD-shaped rows.

Put tests here for derive_field's type, choices and limits rules, the label and name helpers, and
the checks convert_workbook makes before it writes anything. Hand-made rows only: the tests never
touch the network or call an LLM. Fetching and batching are tested in test_ndar_lookup.py.
"""

import csv
import json
import subprocess
import sys
from pathlib import Path

import healdata_utils
import pytest

import vlmd_ndar

REPO = Path(__file__).resolve().parent.parent

# --- DataType + ValueRange + Notes -> type, choices, limits ---
# ValueRange is NDA's definition of the allowed values and Notes labels or explains it, so a
# missing-value code or a scoring formula in Notes must not replace a range, and must not be lost.


@pytest.mark.parametrize(
    ("data_type", "value_range", "notes", "expected"),
    [
        # A range, with a missing-value code in Notes: still an integer range.
        pytest.param(
            "Integer",
            "0::4;-9",
            "-9=Not answered",
            {"type": "integer", "minimum": "0", "maximum": "4", "choices": ""},
            id="range-plus-missing-code",
        ),
        # A formula in Notes holds an '=', which does not make it a list of choices.
        pytest.param(
            "Integer",
            "0::27",
            "Total score = sum of items 1-9",
            {"type": "integer", "minimum": "0", "maximum": "27", "choices": ""},
            id="range-plus-formula",
        ),
        pytest.param(
            "Float",
            "",
            "-999=Missing",
            {"type": "number", "minimum": "", "maximum": "", "choices": ""},
            id="float-without-range",
        ),
        pytest.param(
            "Float",
            "0::10",
            "",
            {"type": "number", "minimum": "0", "maximum": "10", "choices": ""},
            id="float-range",
        ),
        pytest.param(
            "Integer",
            "0::1000;-9",
            "",
            {"type": "integer", "minimum": "0", "maximum": "1000", "choices": ""},
            id="range-with-extra-value",
        ),
        # A ';' list in ValueRange gives the choices; Notes labels them.
        pytest.param(
            "Integer",
            "0;1;2",
            "0=No;1=Yes;2=Unsure",
            {"type": "string", "choices": "0,No|1,Yes|2,Unsure"},
            id="code-list-labelled-by-notes",
        ),
        pytest.param(
            "String",
            "M;F",
            "M=Male;F=Female",
            {"type": "string", "choices": "M,Male|F,Female"},
            id="string-code-list-labelled-by-notes",
        ),
        pytest.param(
            "Integer",
            "0;1;2",
            "",
            {"type": "string", "choices": "0,0|1,1|2,2"},
            id="code-list-without-notes",
        ),
        # code=label pairs in ValueRange are the choices.
        pytest.param(
            "String",
            "1=Yes;2=No",
            "",
            {"type": "string", "choices": "1,Yes|2,No"},
            id="pairs-in-value-range",
        ),
        # The Yes/No override stays.
        pytest.param(
            "String", "Yes;No", "", {"type": "string", "choices": "1,Yes|0,No"}, id="yes-no"
        ),
        # No ValueRange: Notes cannot define the allowed values.
        pytest.param(
            "String",
            "",
            "999=Missing; -999=No Data",
            {"type": "string", "choices": ""},
            id="no-value-range",
        ),
        pytest.param("Date", "", "", {"type": "date", "choices": ""}, id="date"),
        pytest.param("GUID", "", "", {"type": "string", "choices": ""}, id="guid"),
    ],
)
def test_derive_field_type_choices_and_limits(data_type, value_range, notes, expected):
    derived = vlmd_ndar.derive_field(data_type, value_range, notes)
    for key, value in expected.items():
        assert derived[key] == value


def test_derive_field_labels_a_coded_scale_from_notes():
    # Every value of 0::4 has a label, so this is a scale, not a free integer.
    derived = vlmd_ndar.derive_field(
        "Integer", "0::4", "0=Excellent;1=Very good;2=Good;3=Fair;4=Poor"
    )

    assert derived["choices"] == "0,Excellent|1,Very good|2,Good|3,Fair|4,Poor"
    assert derived["minimum"] == derived["maximum"] == ""
    assert derived["free_text_notes"] == ""


def test_derive_field_labels_a_long_coded_list_from_notes():
    # A language list: 75 codes, every one labelled.
    notes = "; ".join(f"{i} = Language {i}" for i in range(1, 76))
    derived = vlmd_ndar.derive_field("Integer", "1::75", notes)

    assert derived["choices"].count("|") == 74
    assert derived["minimum"] == derived["maximum"] == ""


def test_derive_field_does_not_expand_a_huge_range():
    derived = vlmd_ndar.derive_field("Integer", "0::1000000", "0=None;1000000=Max")

    assert (derived["minimum"], derived["maximum"]) == ("0", "1000000")


def test_derive_field_keeps_an_extra_value_of_a_labelled_scale():
    derived = vlmd_ndar.derive_field("Integer", "0::2;-9", "0=No;1=Maybe;2=Yes;-9=Unknown")

    assert derived["choices"] == "0,No|1,Maybe|2,Yes|-9,Unknown"


def test_derive_field_labels_a_scale_whose_notes_also_name_a_code_outside_it():
    # 'blank' is not an allowed value of 0::4, but the five labels are still the scale's labels.
    notes = "0 = None; 1 = Mild; 2 = Moderate; 3 = Severe; 4 = Extreme; blank = Not expected"
    derived = vlmd_ndar.derive_field("Integer", "0::4", notes)

    assert derived["choices"] == "0,None|1,Mild|2,Moderate|3,Severe|4,Extreme"
    # The outside code is not an allowed value, and the full Notes text stays in the description.
    assert derived["free_text_notes"] == notes


def test_derive_field_keeps_a_range_when_notes_label_only_some_values():
    derived = vlmd_ndar.derive_field("Integer", "0::4", "0=Excellent;4=Poor")

    assert derived["choices"] == ""
    assert (derived["minimum"], derived["maximum"]) == ("0", "4")
    assert derived["range_labels"] == "0,Excellent|4,Poor"
    assert derived["free_text_notes"] == ""


# --- Labels on a range (a slider) ---
# Notes naming some values of a min::max range label those values; the range still decides
# which values are allowed, so nothing becomes an enum.


def test_slider_with_labelled_end_points_and_midpoint():
    derived = vlmd_ndar.derive_field(
        "Integer", "0::6", "0=Completely disagree; 3=Unsure; 6=Completely agree"
    )

    assert derived["choices"] == ""
    assert (derived["minimum"], derived["maximum"]) == ("0", "6")
    assert derived["range_labels"] == "0,Completely disagree|3,Unsure|6,Completely agree"
    assert derived["free_text_notes"] == ""


def test_range_labels_include_a_labelled_extra_value():
    derived = vlmd_ndar.derive_field("Integer", "0::10;999", "0=None;10=Worst;999=Not asked")

    assert derived["range_labels"] == "0,None|10,Worst|999,Not asked"
    assert derived["note_suffix"] == " (additional allowed value(s): 999)"
    assert derived["free_text_notes"] == ""


def test_notes_code_outside_the_range_that_is_not_a_missing_code_is_kept_as_text():
    derived = vlmd_ndar.derive_field("Integer", "0::10", "0=None;10=Worst;77=Subject was sedated")

    assert derived["range_labels"] == "0,None|10,Worst"
    assert derived["missing_values"] == ""
    assert derived["free_text_notes"] == "0=None;10=Worst;77=Subject was sedated"


# --- Missing-value codes ---
# A numeric Notes code whose label says "no answer" is a missing value, not an allowed answer:
# it goes to missing_values with its label, and Notes also stays in the description.


def test_missing_codes_with_no_valuerange_become_missing_values():
    derived = vlmd_ndar.derive_field("Integer", "", "996=NA; 997=Do not know")

    assert derived["type"] == "integer"
    assert (derived["minimum"], derived["maximum"], derived["choices"]) == ("", "", "")
    assert derived["missing_values"] == "996,NA|997,Do not know"
    # Notes stays in the description too: HSS and the CDE mapping do not read missingValues.
    assert derived["free_text_notes"] == "996=NA; 997=Do not know"


def test_missing_codes_outside_a_range_become_missing_values():
    derived = vlmd_ndar.derive_field("Integer", "0::100", "0=None;100=Max;-9=Missing;999=Refused")

    assert (derived["minimum"], derived["maximum"]) == ("0", "100")
    assert derived["range_labels"] == "0,None|100,Max"
    assert derived["missing_values"] == "-9,Missing|999,Refused"
    assert derived["free_text_notes"] == "0=None;100=Max;-9=Missing;999=Refused"


def test_missing_code_does_not_stop_notes_labelling_a_code_list():
    derived = vlmd_ndar.derive_field("String", "1;2", "1=Yes;2=No;9=Unknown")

    assert derived["choices"] == "1,Yes|2,No"
    assert derived["missing_values"] == "9,Unknown"
    assert derived["free_text_notes"] == "1=Yes;2=No;9=Unknown"


def test_notes_with_text_besides_the_missing_codes_is_kept():
    derived = vlmd_ndar.derive_field("Integer", "", "996=NA; Ask only if age is known")

    assert derived["missing_values"] == "996,NA"
    assert derived["free_text_notes"] == "996=NA; Ask only if age is known"


def test_answer_like_codes_are_not_missing_values():
    derived = vlmd_ndar.derive_field("Integer", "", "0=No; 1=Yes")

    assert derived["missing_values"] == ""
    assert derived["free_text_notes"] == "0=No; 1=Yes"


def test_float_range_gets_no_labels():
    derived = vlmd_ndar.derive_field("Float", "0::1", "0=Low;1=High")

    assert derived["range_labels"] == ""
    assert derived["free_text_notes"] == "0=Low;1=High"


def test_range_label_reaches_the_vlmd_as_enum_labels_without_an_enum(tmp_path):
    csv_in = tmp_path / "f.csv"
    row = vlmd_ndar._row_to_record(
        {
            "ElementName": "agree",
            "DataType": "Integer",
            "ValueRange": "0::6",
            "Notes": "0=Completely disagree; 3=Unsure; 6=Completely agree",
            "ElementDescription": "I agree",
        }
    )
    row["section"] = "f"
    with open(csv_in, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=vlmd_ndar.OUTPUT_COLUMNS)
        w.writeheader()
        w.writerow(row)
    out = tmp_path / "out.json"
    subprocess.run(
        [
            sys.executable,
            str(REPO / "vlmd_convert.py"),
            "--input",
            str(csv_in),
            "--format",
            str(REPO / "formats" / "ndar_intermediate.yaml"),
            "--output-fields",
            str(out),
            "--output-lint",
            str(tmp_path / "lint.json"),
        ],
        check=True,
        cwd=REPO,
        capture_output=True,
    )
    field = json.loads(out.read_text())[0]

    assert field["type"] == "integer"
    assert field["constraints"] == {"minimum": 0, "maximum": 6}
    assert field["enumLabels"] == {
        "0": "Completely disagree",
        "3": "Unsure",
        "6": "Completely agree",
    }
    assert healdata_utils.validate_vlmd_json({"title": "t", "fields": [field]})["report"]["valid"]


# --- Where Notes ends up ---
# Notes the choices do not use is real source text, so it goes into the label word for word.


@pytest.mark.parametrize(
    ("data_type", "value_range", "notes", "expected_text"),
    [
        ("Integer", "0::4;-9", "-9=Not answered; Else", "-9=Not answered; Else"),
        ("Integer", "0::27", "Total score = sum of items 1-9", "Total score = sum of items 1-9"),
        ("Float", "", "-999=Unusable reading", "-999=Unusable reading"),
        # A Notes code outside the ValueRange list: the codes stay as listed, Notes is text.
        ("Integer", "1;2", "1=Provisional;3=Definite", "1=Provisional;3=Definite"),
        ("String", "M;F", "Gender at birth", "Gender at birth"),
    ],
)
def test_notes_that_do_not_label_the_choices_are_kept_verbatim(
    data_type, value_range, notes, expected_text
):
    assert vlmd_ndar.derive_field(data_type, value_range, notes)["free_text_notes"] == expected_text


def test_notes_that_label_the_choices_are_not_repeated():
    derived = vlmd_ndar.derive_field("Integer", "0;1", "0=No;1=Yes")

    assert derived["free_text_notes"] == ""


def test_an_extra_range_value_is_named_in_the_label():
    derived = vlmd_ndar.derive_field("Integer", "0::4;-9", "")

    assert derived["note_suffix"] == " (additional allowed value(s): -9)"


# --- Label text ---


def test_label_repairs_an_apostrophe_between_letters():
    assert vlmd_ndar._clean_label("the child??s age") == "the child's age"


def test_label_leaves_a_real_double_question_mark_alone():
    assert vlmd_ndar._clean_label("Did you feel ok??") == "Did you feel ok??"


# --- Refusing an HDP ID that could leave the output directory ---


@pytest.mark.parametrize("hdp_id", ["../x", "a/b", "HDP 1", "x\\y"])
def test_convert_workbook_refuses_an_hdp_id_that_is_not_a_plain_name(hdp_id, tmp_path, capsys):
    rc = vlmd_ndar.convert_workbook(
        str(tmp_path / "in.xlsx"), hdp_id, "1", "T", str(tmp_path / "out"), True, "m"
    )

    assert rc == 1
    assert "HDP ID" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_missing_values_reach_the_vlmd_with_their_labels(tmp_path):
    row = vlmd_ndar._row_to_record(
        {
            "ElementName": "adv_exp4_b",
            "DataType": "Integer",
            "ValueRange": "",
            "Notes": "996=NA; 997=Do not know",
            "ElementDescription": "How old were you when this first happened? (years)",
        }
    )
    row["section"] = "f"
    csv_in = tmp_path / "f.csv"
    with open(csv_in, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=vlmd_ndar.OUTPUT_COLUMNS)
        w.writeheader()
        w.writerow(row)
    out = tmp_path / "out.json"
    subprocess.run(
        [
            sys.executable,
            str(REPO / "vlmd_convert.py"),
            "--input",
            str(csv_in),
            "--format",
            str(REPO / "formats" / "ndar_intermediate.yaml"),
            "--output-fields",
            str(out),
            "--output-lint",
            str(tmp_path / "lint.json"),
        ],
        check=True,
        cwd=REPO,
        capture_output=True,
    )
    field = json.loads(out.read_text())[0]

    assert field["type"] == "integer"
    assert "constraints" not in field
    assert field["missingValues"] == ["996", "997"]
    assert field["enumLabels"] == {"996": "NA", "997": "Do not know"}
    assert field["description"] == (
        "How old were you when this first happened? (years) - 996=NA; 997=Do not know"
    )
    assert healdata_utils.validate_vlmd_json({"title": "t", "fields": [field]})["report"]["valid"]


def test_a_comma_before_the_next_numeric_code_ends_a_notes_pair():
    assert vlmd_ndar._parse_key_equals_label("1=Mild, 2=Moderate; 3 = Severe") == {
        "1": "Mild",
        "2": "Moderate",
        "3": "Severe",
    }


def test_a_comma_inside_a_label_is_kept():
    assert vlmd_ndar._parse_key_equals_label("1=Yes, definitely; 2=No") == {
        "1": "Yes, definitely",
        "2": "No",
    }


def test_a_code_list_whose_notes_have_a_comma_typo_is_labelled_in_full():
    notes = (
        "0=No; 1=Yes; -2=Not collected at this time point; -9=Missing; "
        "997=Do not know, 998 = Prefer not to answer"
    )
    derived = vlmd_ndar.derive_field("Integer", "0;1;-2;-9;997;998", notes)

    assert derived["choices"] == (
        "0,No|1,Yes|-2,Not collected at this time point|-9,Missing|997,Do not know|998,Prefer not to answer"
    )
    assert derived["free_text_notes"] == ""

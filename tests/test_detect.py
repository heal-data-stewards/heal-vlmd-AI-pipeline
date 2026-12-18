"""Unit tests for vlmd_detect: picking a format YAML for an input file.

Put tests here for rule-based detection (scoring a header against each
format's signature columns), and for checks that every YAML in formats/ is
usable by detection, and for the column mapping offered for review. Tests
never call the LLM fallback: pass llm_fallback=False, or monkeypatch
llm_detect.
"""

import csv
import json
from pathlib import Path

import pytest

import vlmd_detect
from vlmd_convert import convert

ROOT = Path(__file__).parent.parent
EXAMPLES_DIR = ROOT / "examples"


# --- Detecting the example files ---
# Each synthetic file in examples/ is detected as the format it was written
# for, without the LLM.


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        ("hbcd_sample.csv", "hbcd"),
        ("redcap_sample.csv", "redcap"),
        # A file already in the HEAL CSV layout is recognized by its dotted constraints.* columns.
        ("heal_sample.csv", "heal-csv"),
        # generic-csv is never auto-detected (confidence_threshold > 1); it is
        # only used when named explicitly, so this falls through to "unknown".
        ("generic_sample.csv", None),
    ],
)
def test_detect_examples_without_llm(sample, expected):
    result = vlmd_detect.detect(str(EXAMPLES_DIR / sample), llm_fallback=False)
    assert result["format_name"] == expected
    if expected:
        assert result["method"] == "rule_based"
        assert not result["ambiguous"]


# --- The format YAMLs ---
# Every file in formats/ loads and has what detection needs. Add a check here
# when detection starts relying on a new YAML key.


def test_every_format_yaml_loads():
    """A YAML that fails to load is only a warning at detection time, so check here."""
    yaml_files = sorted((ROOT / "formats").glob("*.yaml"))
    specs = vlmd_detect.load_all_formats()
    # Fewer specs than files means a load failure or two files sharing a format_name.
    assert len(specs) == len(yaml_files)
    for name, spec in specs.items():
        assert "name_column" in spec, name
        assert "signature_columns" in spec.get("detection", {}), name


@pytest.mark.parametrize(
    "text",
    ["format_name: [", "- a list, not a mapping", "format_name: []"],
    ids=["bad syntax", "not a mapping", "unhashable format_name"],
)
def test_malformed_yaml_is_skipped(tmp_path, text):
    (tmp_path / "bad.yaml").write_text(text, encoding="utf-8")
    (tmp_path / "good.yaml").write_text("format_name: good", encoding="utf-8")
    assert list(vlmd_detect.load_all_formats(tmp_path)) == ["good"]


# --- Scoring a header against a format ---
# score_format() on a hand-made spec, so the weighting is tested independently
# of the real YAMLs.

SPEC = {"detection": {"signature_columns": {"strong": ["a", "b"], "supporting": ["c", "d"]}}}


@pytest.mark.parametrize(
    ("columns", "expected"),
    [
        ({"a", "b", "c", "d"}, 1.0),
        ({"x", "y"}, 0.0),
        # Strong columns weigh twice as much as supporting ones: (2*1 + 1) / 6.
        ({"a", "c"}, 0.5),
        ({"c", "d"}, 2 / 6),
    ],
)
def test_score_format(columns, expected):
    assert vlmd_detect.score_format(columns, SPEC) == pytest.approx(expected)


def test_score_format_without_signature_columns():
    assert vlmd_detect.score_format({"a"}, {}) == 0.0
    empty = {"detection": {"signature_columns": {"strong": [], "supporting": []}}}
    assert vlmd_detect.score_format({"a"}, empty) == 0.0


# --- The mapping offered for review ---


def test_mapping_comes_from_the_matched_format():
    result = vlmd_detect.detect(str(EXAMPLES_DIR / "redcap_sample.csv"), llm_fallback=False)
    assert result["mapping"] == {
        "name": "Variable / Field Name",
        "description": "Field Label",
        "title": None,
        "type": "Field Type",
        "section": "Form Name",
    }


def test_mapping_for_an_unrecognized_file_is_what_generic_csv_would_read(tmp_path):
    (tmp_path / "in.csv").write_text("variable,Wording,type\na,b,c\n", encoding="utf-8")
    result = vlmd_detect.detect(str(tmp_path / "in.csv"), llm_fallback=False)
    assert result["format_name"] is None
    assert result["mapping"] == {
        "name": "variable",
        "description": None,
        "title": None,
        "type": "type",
        "section": None,
    }


def test_mapping_comes_from_the_llm_proposal_when_there_is_no_format(tmp_path, monkeypatch):
    (tmp_path / "in.csv").write_text("Item,Wording\na,b\n", encoding="utf-8")
    proposal = {
        "name_column": "Item",
        "description_column": "Wording",
        # A column the model made up, and a block of the wrong shape.
        "title_column": "Short title",
        "type_mapping": "none",
        "section": {"primary_column": None},
    }
    monkeypatch.setattr(vlmd_detect, "llm_detect", lambda *a, **k: {"proposed_mapping": proposal})
    result = vlmd_detect.detect(str(tmp_path / "in.csv"))
    assert result["mapping"] == {
        "name": "Item",
        "description": "Wording",
        "title": None,
        "type": None,
        "section": None,
    }


@pytest.mark.parametrize(
    "description_column",
    [{"combine": None}, {"combine": [{"column": "Wording"}]}, ["Wording", ["Item"]], {"x": 1}],
    ids=["null-combine", "objects-in-combine", "list-in-list", "no-combine"],
)
def test_a_malformed_llm_proposal_still_gives_a_mapping(tmp_path, monkeypatch, description_column):
    (tmp_path / "in.csv").write_text("Item,Wording\na,b\n", encoding="utf-8")
    proposal = {"name_column": "Item", "description_column": description_column}
    monkeypatch.setattr(vlmd_detect, "llm_detect", lambda *a, **k: {"proposed_mapping": proposal})
    result = vlmd_detect.detect(str(tmp_path / "in.csv"))
    assert result["mapping"]["name"] == "Item"
    expected = "Wording" if isinstance(description_column, list) else None
    assert result["mapping"]["description"] == expected


# --- The model's answer to "which column is which" ---
# A model that answers in the wrong shape is asked again, and when no answer is usable the
# result says so, instead of looking like a file with nothing to propose.

GOOD_ANSWER = {
    "format_guess": None,
    "proposed_mapping": {"name_column": "Item", "description_column": "Wording"},
}
FIXUP_SHAPED_ANSWER = [
    {"field": {"name": "Item"}, "justification": "It names the variables.", "sources": ["Item"]}
]


def _unrecognized_file(tmp_path):
    (tmp_path / "in.csv").write_text("Item,Wording\na,b\n", encoding="utf-8")
    return str(tmp_path / "in.csv")


def _model_answers(monkeypatch, *answers):
    """llm_detect gives these answers in turn; returns the list of calls made."""
    calls = []
    script = list(answers)

    def fake(*args, **kwargs):
        calls.append(args)
        return script.pop(0)

    monkeypatch.setattr(vlmd_detect, "llm_detect", fake)
    return calls


@pytest.mark.parametrize(
    "bad_answer",
    [
        FIXUP_SHAPED_ANSWER,
        [],
        {"format_guess": None},
        {"proposed_mapping": {}},
        {"proposed_mapping": None},
        {"format_guess": "not-a-format", "proposed_mapping": {}},
        "text",
    ],
    ids=[
        "fixup-shaped-list",
        "empty-list",
        "no-mapping",
        "empty-mapping",
        "null-mapping",
        "unknown-format-guess",
        "not-json-object",
    ],
)
def test_an_answer_that_is_not_a_column_mapping_is_asked_for_again(
    tmp_path, monkeypatch, bad_answer
):
    calls = _model_answers(monkeypatch, bad_answer, GOOD_ANSWER)
    result = vlmd_detect.detect(_unrecognized_file(tmp_path))
    assert len(calls) == 2
    assert result["mapping"]["name"] == "Item"
    assert result["mapping"]["description"] == "Wording"
    assert "proposal_failed" not in result


def test_a_usable_answer_is_not_asked_for_twice(tmp_path, monkeypatch):
    calls = _model_answers(monkeypatch, GOOD_ANSWER)
    vlmd_detect.detect(_unrecognized_file(tmp_path))
    assert len(calls) == 1


def test_a_call_that_fails_once_is_tried_again(tmp_path, monkeypatch):
    calls = []

    def flaky(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("LLM returned invalid JSON")
        return GOOD_ANSWER

    monkeypatch.setattr(vlmd_detect, "llm_detect", flaky)
    result = vlmd_detect.detect(_unrecognized_file(tmp_path))
    assert len(calls) == 2
    assert result["mapping"]["name"] == "Item"


def test_two_unusable_answers_say_the_proposal_failed(tmp_path, monkeypatch):
    calls = _model_answers(monkeypatch, FIXUP_SHAPED_ANSWER, FIXUP_SHAPED_ANSWER)
    result = vlmd_detect.detect(_unrecognized_file(tmp_path))
    assert len(calls) == 2
    assert result["proposal_failed"] is True
    assert result["proposed_mapping"] is None
    assert result["format_name"] is None
    assert "could not be used" in result["reasoning"]


@pytest.mark.parametrize("mapping", [{}, None], ids=["empty-mapping", "null-mapping"])
def test_an_answer_naming_a_known_format_needs_no_mapping(tmp_path, monkeypatch, mapping):
    calls = _model_answers(monkeypatch, {"format_guess": "redcap", "proposed_mapping": mapping})
    result = vlmd_detect.detect(_unrecognized_file(tmp_path))
    assert len(calls) == 1
    assert result["format_name"] == "redcap"
    assert Path(result["format_yaml_path"]).name == "redcap.yaml"
    assert "proposal_failed" not in result


@pytest.mark.parametrize("interactive", [True, False])
def test_a_failed_proposal_can_be_described(tmp_path, monkeypatch, interactive):
    _model_answers(monkeypatch, FIXUP_SHAPED_ANSWER, FIXUP_SHAPED_ANSWER)
    result = vlmd_detect.detect(_unrecognized_file(tmp_path))
    message = vlmd_detect.format_detection_message(result, interactive=interactive)
    assert "no mapping is available" in message


def test_a_single_record_list_holding_the_mapping_is_still_unwrapped(tmp_path, monkeypatch):
    calls = _model_answers(monkeypatch, [GOOD_ANSWER])
    result = vlmd_detect.detect(_unrecognized_file(tmp_path))
    assert len(calls) == 1
    assert result["mapping"]["name"] == "Item"


def test_detection_does_not_use_the_fixup_step_system_prompt(monkeypatch):
    seen = {}

    def fake_call_llm(system, user, **kwargs):
        seen["system"] = system
        return json.dumps(GOOD_ANSWER), True, ""

    monkeypatch.setattr(vlmd_detect, "call_llm", fake_call_llm)
    assert (
        vlmd_detect.llm_detect(["Item", "Wording"], [{"Item": "a", "Wording": "b"}]) == GOOD_ANSWER
    )
    # The fixup prompt demands a JSON array of {field, justification, sources}, which is not what detection asks for.
    assert "JSON array" not in seen["system"]
    assert "justification" not in seen["system"]
    assert "single JSON object" in seen["system"]


# --- Files in the HEAL layout ---
# A header in the current layout and one in the earlier layout (module, encodings) both reach the
# heal-csv format, which brings the earlier one up to date. heal-csv's threshold (0.25, #133) sits
# between the 7/26 headers below, which qualify, and the CDISC header after them (one strong column
# with only name and description, 4/26), which does not.


@pytest.mark.parametrize(
    "header",
    [
        ["section", "name", "description", "type", "constraints.enum", "enumLabels"],
        ["module", "name", "description", "type", "constraints.enum", "encodings"],
        # 7/26 = 0.27: few of the optional columns filled in.
        ["name", "description", "type", "constraints.enum", "enumLabels"],
        ["module", "name", "type", "constraints.enum", "encodings"],
        # healdata-utils' data/input/adult-demographics-sample-old-schema.csv
        ["module", "name", "title", "description", "type", "encoding", "constraints.enum"],
    ],
    ids=[
        "current layout",
        "earlier layout",
        "few columns",
        "earlier layout without description",
        "healdata-utils old-schema sample",
    ],
)
def test_a_heal_layout_header_is_detected_without_the_llm(tmp_path, header):
    path = tmp_path / "in.csv"
    path.write_text(",".join(header) + "\nx" + ",x" * (len(header) - 1) + "\n", encoding="utf-8")
    result = vlmd_detect.detect(str(path), llm_fallback=False)
    assert result["format_name"] == "heal-csv"
    assert result["method"] == "rule_based"


def test_a_cdisc_header_with_an_encodings_column_is_not_heal_csv(tmp_path):
    """The #86 suite's cdisc-flat-csv: encodings is a strong heal-csv column, but with only name
    and description besides it scores 4/26 = 0.15, under the threshold."""
    path = tmp_path / "in.csv"
    header = (
        "dataset,domain,dataset_description,dataset_structure,order_number,oid,name,"
        "sas_field_name,data_type,length,display_format,description,mandatory,role,"
        "key_sequence,codelist_oid,codelist_name,cl_type,encodings,enum_values"
    )
    path.write_text(header + "\n" + ",".join("x" * 20) + "\n", encoding="utf-8")
    assert vlmd_detect.detect(str(path), llm_fallback=False)["format_name"] != "heal-csv"


def test_a_generic_header_with_an_encodings_column_is_heal_csv(tmp_path):
    """A known false positive, pinned so that a change to it is deliberate: encodings is a strong
    heal-csv column, so this header, which has nothing else specific to HEAL, scores (2 + 5)/26 =
    0.27, the same as healdata-utils' old-schema sample. #159 is about making it not match."""
    path = tmp_path / "in.csv"
    header = ["name", "description", "type", "format", "title", "encodings"]
    path.write_text(",".join(header) + "\nx" + ",x" * (len(header) - 1) + "\n", encoding="utf-8")
    assert vlmd_detect.detect(str(path), llm_fallback=False)["format_name"] == "heal-csv"


# --- Choosing among formats ---
# detect() on a CSV header, with a formats directory of hand-made YAMLs. Only a format that
# clears its own confidence_threshold can win; one that scores higher but falls short does not
# hide a format that qualifies.


def _formats_dir(tmp_path, **formats):
    """Write one YAML per format; each is (strong, supporting, threshold)."""
    fdir = tmp_path / "formats"
    fdir.mkdir()
    for name, (strong, supporting, threshold) in formats.items():
        sig = f"{{strong: {strong}, supporting: {supporting}}}".replace("'", '"')
        (fdir / f"{name}.yaml").write_text(
            f"format_name: {name}\nname_column: name\n"
            f"detection:\n  signature_columns: {sig}\n  confidence_threshold: {threshold}\n",
            encoding="utf-8",
        )
    return str(fdir)


def _csv_with_header(tmp_path, *header):
    path = tmp_path / "in.csv"
    path.write_text(
        ",".join(header) + "\n" + ",".join("x" for _ in header) + "\n", encoding="utf-8"
    )
    return str(path)


def test_a_higher_scoring_format_below_its_own_threshold_does_not_hide_one_that_qualifies(tmp_path):
    # "study" scores 5/6 = 0.83 but needs 0.9; "wide" scores 3/7 = 0.43 and needs only 0.3.
    fdir = _formats_dir(
        tmp_path,
        study=(["name", "description"], ["type", "section"], 0.9),
        wide=(["x1", "y1", "y2"], ["name"], 0.3),
    )
    path = _csv_with_header(tmp_path, "name", "description", "type", "x1")
    result = vlmd_detect.detect(path, formats_dir=fdir, llm_fallback=False)
    assert result["format_name"] == "wide"
    assert result["method"] == "rule_based"
    assert not result["ambiguous"]


def test_two_qualifying_formats_in_a_close_race_are_ambiguous(tmp_path):
    fdir = _formats_dir(tmp_path, a=(["c1"], [], 0.5), b=(["c1"], [], 0.5))
    result = vlmd_detect.detect(
        _csv_with_header(tmp_path, "c1"), formats_dir=fdir, llm_fallback=False
    )
    assert result["format_name"] in ("a", "b")
    assert result["ambiguous"]


def test_no_format_clearing_its_threshold_is_unknown(tmp_path):
    fdir = _formats_dir(tmp_path, a=(["c1", "c2"], [], 0.9))
    result = vlmd_detect.detect(
        _csv_with_header(tmp_path, "c1", "z"), formats_dir=fdir, llm_fallback=False
    )
    assert result["format_name"] is None


# --- A format needs one of its strong columns ---
# Supporting columns alone can reach a low threshold, but they do not identify a format.


def test_a_format_needs_at_least_one_strong_column_to_qualify(tmp_path):
    fdir = _formats_dir(tmp_path, a=(["s1", "s2"], ["p1", "p2", "p3", "p4"], 0.3))
    # 4 supporting columns score 4/8 = 0.5, over the threshold, with no strong column.
    path = _csv_with_header(tmp_path, "p1", "p2", "p3", "p4")
    assert vlmd_detect.detect(path, formats_dir=fdir, llm_fallback=False)["format_name"] is None
    # One strong column (2) plus one supporting (1) is 3/8 = 0.375, and qualifies.
    path = _csv_with_header(tmp_path, "s1", "p1")
    assert vlmd_detect.detect(path, formats_dir=fdir, llm_fallback=False)["format_name"] == "a"


def test_a_format_with_no_strong_columns_is_not_held_to_the_rule(tmp_path):
    fdir = _formats_dir(tmp_path, a=([], ["p1", "p2"], 0.5))
    path = _csv_with_header(tmp_path, "p1", "p2")
    assert vlmd_detect.detect(path, formats_dir=fdir, llm_fallback=False)["format_name"] == "a"


def test_a_real_header_with_only_supporting_heal_columns_is_not_heal_csv(tmp_path):
    """Real HEAL field names, but none of the columns only the HEAL layout has."""
    path = _csv_with_header(
        tmp_path,
        *[
            "name",
            "description",
            "title",
            "type",
            "format",
            "section",
            "missingValues",
            "trueValues",
        ],
    )
    result = vlmd_detect.detect(path, llm_fallback=False)
    assert result["format_name"] != "heal-csv"


# --- Where the other columns go ---
# column_roles is what the review screen tells a person, so it's checked against what
# a conversion actually writes.


def _roles_and_field(tmp_path, header, row):
    source = tmp_path / "in.csv"
    with source.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([header, row])
    result = vlmd_detect.detect(str(source), llm_fallback=False)
    yaml_path = result["format_yaml_path"] or str(vlmd_detect.FORMATS_DIR / "generic-csv.yaml")
    overrides = None if result["format_yaml_path"] else result["mapping"]
    out = tmp_path / "fields.json"
    convert(
        str(source), yaml_path, str(out), str(tmp_path / "lint.json"), column_overrides=overrides
    )
    return result["column_roles"], json.loads(out.read_text(encoding="utf-8"))[0]


def test_column_roles_for_a_redcap_export_match_the_conversion(tmp_path):
    header = [
        "Variable / Field Name",
        "Form Name",
        "Field Type",
        "Field Label",
        "Choices, Calculations, OR Slider Labels",
        "Text Validation Min",
        "Field Annotation",
    ]
    roles, field = _roles_and_field(
        tmp_path, header, ["sex", "demo", "radio", "Sex at birth", "1, Male | 2, Female", "0", "@X"]
    )
    assert roles == {
        "Choices, Calculations, OR Slider Labels": "choices",
        "Text Validation Min": "kept",
        "Field Annotation": "not_carried",
    }
    assert field["constraints"]["enum"] == ["1", "2"]
    assert field["custom"] == {"Text Validation Min": "0"}
    assert "@X" not in json.dumps(field)


def test_column_roles_for_an_unrecognized_file_match_the_conversion(tmp_path):
    roles, field = _roles_and_field(
        tmp_path, ["variable", "type", "values", "owner"], ["a", "int", "1, Yes | 0, No", "lab"]
    )
    assert roles == {"values": "choices", "owner": "kept"}
    assert field["constraints"]["enum"] == ["1", "0"]
    assert field["custom"] == {"owner": "lab"}


def test_column_roles_are_empty_when_there_are_no_columns_to_choose():
    result = vlmd_detect.detect(str(EXAMPLES_DIR / "heal_sample.csv"), llm_fallback=False)
    assert result["column_roles"] == {}

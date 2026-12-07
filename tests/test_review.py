"""Unit tests for vlmd_review: listing flagged fields and applying a person's choices.

Put tests here for list_flagged_fields() and apply_corrections() on small JSON
files in tmp_path, and for what vlmd_merge then makes of the fixes file. The
rules that matter: nothing reaches the output without being accepted, and only a
person's edit changes a description or title.
"""

import json

import pytest

from vlmd_merge import merge
from vlmd_review import apply_corrections, list_flagged_fields

FIELDS = [
    {"name": "age", "description": "Age", "section": "demo"},
    {"name": "sex", "description": "Sex", "type": "string", "constraints": {"enum": ["1", "2"]}},
    {"name": "bmi", "description": "", "type": "number", "title": "BMI"},
]
LINT = [
    {"name": "age", "issues": ["missing_type", "description_too_short"]},
    {"name": "bmi", "issues": ["missing_description"]},
]
# What LLM fixup returns: whole fields, here with a description it was told not to write.
AI_FIXES = [
    {"name": "age", "type": "integer", "section": "demo", "description": "Written by a model"},
]


def _dump(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def _load(path):
    return json.loads(path.read_text("utf-8"))


@pytest.fixture
def files(tmp_path):
    lint = [{**r, "vlmd_field_draft": f} for r in LINT for f in FIELDS if f["name"] == r["name"]]
    return {
        "converted": _dump(tmp_path / "fields.json", FIELDS),
        "lint": _dump(tmp_path / "lint.json", lint),
        "fixes": _dump(tmp_path / "ai.json", AI_FIXES),
        "output": str(tmp_path / "reviewed.json"),
        "log": str(tmp_path / "log.json"),
        "dir": tmp_path,
    }


def _apply(files, corrections, **kwargs):
    kwargs.setdefault("fixes_path", files["fixes"])
    result = apply_corrections(files["converted"], files["output"], corrections, **kwargs)
    return result, _load(files["dir"] / "reviewed.json")


# --- Listing the flagged fields ---


def test_each_flagged_field_has_its_issues_draft_and_proposal(files):
    assert list_flagged_fields(files["lint"], files["fixes"]) == [
        {
            "name": "age",
            "issues": ["missing_type", "description_too_short"],
            "current": FIELDS[0],
            "proposed": {"type": {"before": None, "after": "integer"}},
        },
        {"name": "bmi", "issues": ["missing_description"], "current": FIELDS[2], "proposed": {}},
    ]


def test_without_a_fixes_file_nothing_is_proposed(files):
    assert [f["proposed"] for f in list_flagged_fields(files["lint"])] == [{}, {}]


def test_a_repeated_name_is_listed_once_and_marked(tmp_path):
    record = {"name": "a", "issues": ["missing_type"], "vlmd_field_draft": {"name": "a"}}
    listed = list_flagged_fields(_dump(tmp_path / "lint.json", [record, record]))
    assert [f["issues"] for f in listed] == [["missing_type", "duplicate_name"]]


def test_a_missing_fixes_file_is_an_error(files):
    with pytest.raises(ValueError, match="no fixes file"):
        list_flagged_fields(files["lint"], str(files["dir"] / "nope.json"))


# --- Applying the person's choices ---


def test_accept_takes_the_proposal_but_never_the_models_description(files):
    result, fixes = _apply(files, [{"name": "age", "action": "accept"}])
    assert fixes == [{"name": "age", "type": "integer"}]
    assert result["applied"] == [
        {"name": "age", "key": "type", "before": None, "after": "integer", "stage": "ai-fix"}
    ]
    assert result["rejected"] == []
    assert result["valid"] is True
    assert result["errors"] == []


@pytest.mark.parametrize("corrections", [[], [{"name": "age", "action": "reject"}]])
def test_a_proposal_that_was_not_accepted_is_left_out(files, corrections):
    result, fixes = _apply(files, corrections)
    assert fixes == []
    assert result["applied"] == []
    assert result["rejected"] == []


def test_an_edit_wins_over_the_proposal(files):
    result, fixes = _apply(
        files,
        [
            {
                "name": "age",
                "action": "edit",
                "values": {"type": "number", "description": "Age in years"},
            }
        ],
        log_path=files["log"],
    )
    assert fixes == [{"name": "age", "type": "number", "description": "Age in years"}]
    assert [(a["key"], a["after"], a["stage"]) for a in result["applied"]] == [
        ("type", "number", "user-correction"),
        ("description", "Age in years", "user-correction"),
    ]
    assert _load(files["dir"] / "log.json")["applied"] == result["applied"]


def test_the_log_records_a_declined_proposal(files):
    _apply(files, [{"name": "age", "action": "reject"}], log_path=files["log"])
    assert _load(files["dir"] / "log.json")["declined"] == [
        {"name": "age", "key": "type", "before": None, "after": "integer"}
    ]


@pytest.mark.parametrize("empty", [None, "", {}])
def test_emptying_a_property_removes_it_from_the_final_output(files, empty):
    result, _ = _apply(files, [{"name": "sex", "action": "edit", "values": {"constraints": empty}}])
    assert result["applied"][0]["after"] is None
    rc = merge(
        files["converted"],
        files["output"],
        str(files["dir"] / "out"),
        "HDP00001",
        "123",
        "T",
        "x",
        "generic-csv",
        validate=True,
    )
    assert rc == 0
    sex = _load(files["dir"] / "out" / "123_x.vlmd.json")["fields"][1]
    assert sex == {"name": "sex", "description": "Sex", "type": "string"}


def test_an_invalid_edit_is_written_and_reported_as_invalid(files):
    result, fixes = _apply(
        files, [{"name": "age", "action": "edit", "values": {"type": "wholenumber"}}]
    )
    assert fixes[0]["type"] == "wholenumber"
    assert result["valid"] is False
    assert result["errors"]


@pytest.mark.parametrize(
    "correction, reason",
    [
        ({"name": "nope", "action": "accept"}, "no field with this name"),
        ({"name": "age", "action": "approve"}, "action must be one of"),
        ({"name": "age", "action": "edit"}, "needs the new values"),
        ({"name": "age", "action": "edit", "values": {"name": "x"}}, "not a property"),
        ({"name": "age", "action": "edit", "values": {"_remove": ["type"]}}, "not a property"),
        ({"name": "age", "action": "edit", "values": {"title": 3}}, "must be text"),
        (
            {"name": "age", "action": "edit", "values": {"constraints": {"enum": [1, 2]}}},
            "list of text values",
        ),
    ],
)
def test_a_correction_that_cant_be_used_is_refused_and_the_rest_apply(files, correction, reason):
    other = {"name": "bmi", "action": "edit", "values": {"description": "Body mass index"}}
    result, fixes = _apply(files, [correction, other])
    assert [r["name"] for r in result["rejected"]] == [correction["name"]]
    assert reason in result["rejected"][0]["reason"]
    assert fixes == [{"name": "bmi", "description": "Body mass index"}]


def test_a_name_listed_twice_is_refused(files):
    result, fixes = _apply(
        files, [{"name": "age", "action": "accept"}, {"name": "age", "action": "reject"}]
    )
    assert result["rejected"] == [{"name": "age", "reason": "it was listed more than once"}]
    assert fixes == []


def test_a_name_shared_by_two_rows_is_refused(files):
    files["converted"] = _dump(files["dir"] / "fields.json", [FIELDS[0], FIELDS[0]])
    result, fixes = _apply(files, [{"name": "age", "action": "accept"}])
    assert "share this name" in result["rejected"][0]["reason"]
    assert fixes == []


@pytest.mark.parametrize("clash", ["converted", "fixes"])
def test_the_output_may_not_overwrite_an_input(files, clash):
    with pytest.raises(ValueError, match="must not be one of the input files"):
        apply_corrections(files["converted"], files[clash], [], fixes_path=files["fixes"])

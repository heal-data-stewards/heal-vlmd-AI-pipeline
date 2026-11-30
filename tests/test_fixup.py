"""Unit tests for vlmd_fixup: what is sent to the LLM.

Put tests here for the code around the LLM call, such as choosing which lint records
are sent. Tests never call the LLM.
"""

import json

import vlmd_fixup
from vlmd_convert import REVIEW_ONLY_ISSUES, TRUNCATED_ROW_ISSUE

# --- Review-only issues ---
# An issue a person has to look at is not something the LLM can fix.


def _rec(name, *issues):
    return {"name": name, "issues": list(issues), "source_row": {}, "vlmd_field_draft": {}}


def test_truncated_row_is_review_only():
    assert TRUNCATED_ROW_ISSUE in REVIEW_ONLY_ISSUES


def test_llm_fixable_drops_review_only_records_and_issues():
    records = [
        _rec("a", TRUNCATED_ROW_ISSUE),
        _rec("b", TRUNCATED_ROW_ISSUE, "description_too_short"),
        _rec("c", "missing_type"),
    ]
    out = vlmd_fixup.llm_fixable(records)
    assert [(r["name"], r["issues"]) for r in out] == [
        ("b", ["description_too_short"]),
        ("c", ["missing_type"]),
    ]
    assert records[1]["issues"] == [TRUNCATED_ROW_ISSUE, "description_too_short"]  # input intact


def test_fixup_with_only_review_only_records_makes_no_llm_call(tmp_path, monkeypatch):
    def no_llm(*args, **kwargs):
        raise AssertionError("the LLM must not be called")

    monkeypatch.setattr(vlmd_fixup, "call_llm", no_llm)
    lint = tmp_path / "lint.json"
    lint.write_text(json.dumps([_rec("a", TRUNCATED_ROW_ISSUE)]), encoding="utf-8")
    out = tmp_path / "fixes.json"
    assert vlmd_fixup.fixup(str(lint), str(out), str(tmp_path / "cp.json"), None, "m") == 0
    assert json.loads(out.read_text(encoding="utf-8")) == []

"""Unit tests for run_pipeline's helpers, called directly rather than through run().

Put tests here for a single helper in run_pipeline.py, such as the description
review gate, with its stage calls monkeypatched. End-to-end runs of run() go in
test_examples.py instead.
"""

import json

import run_pipeline
import vlmd_description_triage
import vlmd_detect


def lint_record(name):
    return {
        "name": name,
        "issues": [run_pipeline.DESCRIPTION_REVIEW_ISSUE],
        "vlmd_field_draft": {"description": "n/a", "section": "s"},
    }


# --- Description review gate ---
# Triage suggestions become the review file and exit code 3.


def test_review_file_marks_fields_triage_could_not_handle(monkeypatch, tmp_path):
    suggestions = {
        "a": {"name": "a", "decision": "flag_for_human", "justification": "jargon"},
        "b": {
            "name": "b",
            "decision": "flag_for_human",
            "justification": "no usable suggestion",
            "triage_failed": True,
        },
    }
    monkeypatch.setattr(vlmd_description_triage, "triage", lambda *a, **k: suggestions)

    _, exit_code = run_pipeline._apply_description_review_gate(
        [lint_record("a"), lint_record("b")], "unused", tmp_path, None, False, "test-model"
    )

    assert exit_code == 3
    review = {
        e["name"]: e
        for e in json.loads((tmp_path / "vlmd_description_review.json").read_text("utf-8"))
    }
    assert "triage_failed" not in review["a"]
    assert review["b"]["triage_failed"] is True
    assert review["b"]["decision"] == ""


# --- Format detection ---
# run() with vlmd_detect.detect monkeypatched, so no LLM can be reached.


def test_skip_llm_turns_off_the_detection_llm_fallback(monkeypatch, tmp_path):
    seen = {}

    def fake_detect(input_file, formats_dir, model_key, llm_fallback):
        seen["llm_fallback"] = llm_fallback
        return {"format_name": None, "method": "unknown", "confidence": 0.0, "columns": ["x"]}

    monkeypatch.setattr(vlmd_detect, "detect", fake_detect)
    monkeypatch.setattr(vlmd_detect, "format_detection_message", lambda *a, **k: "")
    src = tmp_path / "dd.csv"
    src.write_text("x\n1\n", encoding="utf-8")

    rc = run_pipeline.run(
        input_file=str(src),
        format_yaml=None,
        appl_id="1",
        hdp_id="",
        title="t",
        study_label="t",
        skip_llm=True,
        output_dir=tmp_path / "out",
    )

    assert seen["llm_fallback"] is False
    assert rc == 1  # unknown format

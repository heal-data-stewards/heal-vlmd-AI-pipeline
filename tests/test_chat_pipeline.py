"""Unit tests for chat_pipeline: the conversational generator's pause points.

Put tests here for what run_conversational() yields at each checkpoint and how
it resumes from .send(). Stub the stage functions it calls (detection, the LLM)
rather than calling an LLM, and point WORK_DIR, output_dir and
vlmd_interview.FORMATS_DIR at tmp_path so nothing is written into the repo.
"""

import pytest

import chat_pipeline
import vlmd_detect
import vlmd_interview


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_pipeline, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(vlmd_interview, "FORMATS_DIR", tmp_path / "formats")
    (tmp_path / "formats").mkdir()
    input_file = tmp_path / "dd.csv"
    input_file.write_text("Var,Units\nage,years\n", encoding="utf-8")
    return tmp_path, input_file


# --- Saving an LLM-proposed mapping ---
# An unrecognized file gets a proposed mapping from the LLM; once the user
# confirms it, chat_pipeline saves it with save_format, which refuses a mapping
# with problems.


@pytest.mark.parametrize(
    "proposed",
    [
        {"name_column": None},  # the detection prompt allows "ColumnName or null"
        {"name_column": "Var", "custom_columns": ["Unit"]},  # not a column of the file
    ],
)
def test_a_proposed_mapping_save_format_refuses_yields_an_error_prompt(
    isolated, monkeypatch, proposed
):
    tmp_path, input_file = isolated
    monkeypatch.setattr(
        vlmd_detect,
        "detect",
        lambda *a, **kw: {
            "format_name": None,
            "confidence": 0.0,
            "method": "llm",
            "reasoning": "",
            "row_count": 1,
            "column_count": 2,
            "columns": ["Var", "Units"],
            "proposed_mapping": proposed,
        },
    )
    gen = chat_pipeline.run_conversational(str(input_file), output_dir=tmp_path / "output")
    assert next(gen).kind == "confirm_mapping"

    prompt = gen.send("yes")

    assert prompt.kind == "error"
    assert "couldn't save the proposed mapping" in prompt.message
    assert prompt.payload["proposed_mapping"] == proposed
    assert list((tmp_path / "formats").iterdir()) == []
    with pytest.raises(StopIteration):
        next(gen)

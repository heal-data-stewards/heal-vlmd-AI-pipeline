"""Tests for chat_pipeline.run_conversational(): the prompts it yields at each pause point.

Put tests here for how the generator moves between checkpoints and what it yields, with
detection and other LLM-backed stages monkeypatched. What a stage computes belongs in
that stage's test file.
"""

import shutil

import pytest

import chat_pipeline
import vlmd_detect
import vlmd_interview


@pytest.fixture
def unrecognized(tmp_path, monkeypatch):
    """Detection that finds no format and proposes a mapping; work/ and formats/ move into tmp_path.

    formats/ gets a copy of the built-in generic-csv.yaml, so a save under that name is
    still refused, and a save that goes through lands in tmp_path rather than the repo.
    """
    monkeypatch.setattr(chat_pipeline, "WORK_DIR", tmp_path / "work")
    formats_dir = tmp_path / "formats"
    formats_dir.mkdir()
    shutil.copy(vlmd_interview.FORMATS_DIR / "generic-csv.yaml", formats_dir)
    monkeypatch.setattr(vlmd_interview, "FORMATS_DIR", formats_dir)
    monkeypatch.setattr(
        vlmd_detect,
        "detect",
        lambda *a, **k: {"format_name": None, "proposed_mapping": {"name_column": "name"}},
    )


# --- Saving a confirmed mapping ---


@pytest.mark.parametrize("file_name", [".dd.csv", "generic-csv.csv"], ids=["hidden", "built-in"])
def test_a_mapping_save_refused_for_the_files_name_yields_an_error(
    unrecognized, tmp_path, file_name
):
    """Without an APPL_ID the file's name is the applid, and save_format may refuse it."""
    before = sorted(p.name for p in vlmd_interview.FORMATS_DIR.iterdir())
    input_file = tmp_path / file_name
    input_file.write_text("name,description\nx,y\n", encoding="utf-8")

    chat = chat_pipeline.run_conversational(str(input_file), output_dir=tmp_path / "output")
    assert next(chat).kind == "confirm_mapping"
    prompt = chat.send("yes")

    assert prompt.kind == "error"
    assert "couldn't save this mapping" in prompt.message
    assert sorted(p.name for p in vlmd_interview.FORMATS_DIR.iterdir()) == before

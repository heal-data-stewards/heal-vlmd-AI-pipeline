"""Tests for chat_pipeline.run_conversational, the conversational driver of the stages.

Put tests here for what the generator does at its pause points: what it yields, and what
it passes on to the stages after an answer. Drive it with next() and .send(), as a
frontend would. The LLM is never called: vlmd_fixup.process_chunk is monkeypatched, and
format_yaml is given so detection doesn't run.
"""

import json
from pathlib import Path

import chat_pipeline
import vlmd_fixup

ROOT = Path(__file__).resolve().parent.parent

# --- Leaving columns out of the LLM's context ---
# The answer to confirm_llm_columns names columns to exclude. generic-csv.yaml copies an
# unmapped column into each field's `custom`, so the exclusion has to reach the draft too,
# not only source_row (#170).


def test_excluded_column_does_not_reach_the_llm_and_stays_in_the_output(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_pipeline, "WORK_DIR", tmp_path / "work")
    sent = []

    def fake_process_chunk(system, base_prompt, chunk, model_key):
        sent.extend(chunk)
        return [
            {"field": {**item["vlmd_field_draft"], "type": "string"}, "sources": []}
            for item in chunk
        ]

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fake_process_chunk)
    source = tmp_path / "dd.csv"
    source.write_text(
        "variable,description,type,participant_email\n"
        "score,A score from the intake survey,mystery_type,someone@example.org\n",
        encoding="utf-8",
    )

    gen = chat_pipeline.run_conversational(
        str(source),
        output_dir=tmp_path / "output",
        format_yaml=str(ROOT / "formats" / "generic-csv.yaml"),
    )
    prompt = next(gen)
    assert prompt.kind == "confirm_mapping"
    prompt = gen.send("yes")
    assert prompt.kind == "confirm_llm_columns"
    assert "participant_email" in prompt.payload["columns"]
    prompts = [gen.send("participant_email")]
    prompts.extend(gen)

    assert sent, "the flagged field should have gone to the LLM"
    assert "someone@example.org" not in json.dumps(sent)
    assert prompts[-1].kind == "done", prompts[-1]
    (vlmd_json,) = (tmp_path / "output").rglob("*.vlmd.json")
    (field,) = json.loads(vlmd_json.read_text(encoding="utf-8"))["fields"]
    assert field["custom"]["participant_email"] == "someone@example.org"

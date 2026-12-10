"""Unit tests for vlmd_fixup: LLM repair of lint-flagged fields.

Put tests here for fixup() and its helpers. The LLM is never called:
vlmd_fixup.call_llm (or process_chunk) is monkeypatched, so these tests cover
what fixup does with the model's replies, not the prompts.
"""

import json
from pathlib import Path

import pytest
import yaml

import vlmd_fixup

FORMATS_DIR = Path(__file__).parent.parent / "formats"

# --- Retrying an unparseable reply ---
# process_chunk() when the model's reply isn't valid JSON.


def test_retry_after_unparseable_reply_keeps_the_token_limit(monkeypatch):
    # The usual reason a reply doesn't parse is that it was cut off at the limit, so a
    # retry with a lower limit would be cut off sooner.
    limits = []
    replies = iter(['[{"field": {"name": "a"}, "justifi', json.dumps([{"field": {"name": "a"}}])])

    def fake_call_llm(system, user, model_key, max_tokens):
        limits.append(max_tokens)
        return next(replies), True, ""

    monkeypatch.setattr(vlmd_fixup, "call_llm", fake_call_llm)

    result = vlmd_fixup.process_chunk("sys", "prompt", [{"name": "a"}], "test-model")

    assert result == [{"field": {"name": "a"}}]
    assert limits == [vlmd_fixup.MAX_TOKENS_OUT, vlmd_fixup.MAX_TOKENS_OUT]


def test_second_unparseable_reply_fails_with_a_clear_error(monkeypatch):
    calls = []

    def fake_call_llm(system, user, model_key, max_tokens):
        calls.append(user)
        return "Sure! Here are the fixes:", True, ""

    monkeypatch.setattr(vlmd_fixup, "call_llm", fake_call_llm)

    with pytest.raises(RuntimeError, match="after one retry"):
        vlmd_fixup.process_chunk("sys", "prompt", [{"name": "a"}], "test-model")
    assert len(calls) == 2


# --- Choosing source columns to send as context ---
# allowed_context_columns() on the real format YAMLs, whose column settings may
# be one name or a list of candidate names.


def test_allowed_context_columns_takes_lists_of_candidate_names(tmp_path):
    # generic-csv.yaml's column settings without its capture_unmapped_as_custom,
    # which would make the allowlist None and skip the lists altogether.
    spec = yaml.safe_load((FORMATS_DIR / "generic-csv.yaml").read_text(encoding="utf-8"))
    del spec["capture_unmapped_as_custom"]
    yaml_path = tmp_path / "lists.yaml"
    yaml_path.write_text(yaml.safe_dump(spec), encoding="utf-8")

    cols = vlmd_fixup.allowed_context_columns(str(yaml_path))

    assert {"Variable Name", "Variable Label", "Data Type", "choices", "Form Name"} <= cols


def test_allowed_context_columns_keeps_every_column_a_format_captures_as_custom():
    # generic-csv.yaml, which PDF extraction also uses, carries every unmapped
    # column into custom, so a filter would hide units, ranges or notes the
    # converter kept from the model repairing the field.
    assert vlmd_fixup.allowed_context_columns(str(FORMATS_DIR / "generic-csv.yaml")) is None


@pytest.mark.parametrize("yaml_path", sorted(FORMATS_DIR.glob("*.yaml")), ids=lambda p: p.name)
def test_allowed_context_columns_reads_every_format(yaml_path):
    cols = vlmd_fixup.allowed_context_columns(str(yaml_path))
    assert cols is None or all(isinstance(c, str) for c in cols)

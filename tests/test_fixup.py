"""Unit tests for vlmd_fixup: LLM repair of lint-flagged fields.

Put tests here for fixup() and its helpers. The LLM is never called:
vlmd_fixup.call_llm (or process_chunk) is monkeypatched, so these tests cover
what fixup does with the model's replies, not the prompts.
"""

import json

import pytest

import vlmd_fixup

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


# --- Progress reporting ---
# fixup()'s on_progress callback, which the MCP server turns into progress
# notifications so a client can show how far a long run has got.


def _lint_records(n):
    return [
        {
            "name": f"f{i}",
            "issues": ["missing_description"],
            "source_row": {},
            "vlmd_field_draft": {"name": f"f{i}"},
        }
        for i in range(n)
    ]


def _fake_process_chunk(system, base_prompt, chunk, model_key):
    return [{"field": {"name": item["name"]}, "justification": "", "sources": []} for item in chunk]


def test_on_progress_reports_cumulative_fields_per_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(vlmd_fixup, "process_chunk", _fake_process_chunk)
    monkeypatch.setattr(vlmd_fixup, "MAX_ROWS_PER_CHUNK", 10)
    lint = tmp_path / "lint.json"
    lint.write_text(json.dumps(_lint_records(25)), encoding="utf-8")
    calls = []

    rc = vlmd_fixup.fixup(
        str(lint),
        str(tmp_path / "fixed.json"),
        str(tmp_path / "checkpoint.json"),
        None,
        "azure-gpt-4.1-mini",
        on_progress=lambda done, total: calls.append((done, total)),
    )

    assert rc == 0
    assert calls == [(10, 25), (20, 25), (25, 25)]


def test_on_progress_counts_batches_restored_from_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(vlmd_fixup, "process_chunk", _fake_process_chunk)
    monkeypatch.setattr(vlmd_fixup, "MAX_ROWS_PER_CHUNK", 10)
    lint = tmp_path / "lint.json"
    lint.write_text(json.dumps(_lint_records(25)), encoding="utf-8")
    args = (str(lint), str(tmp_path / "fixed.json"), str(tmp_path / "checkpoint.json"), None)
    vlmd_fixup.fixup(*args, "azure-gpt-4.1-mini")

    def must_not_be_called(*a):
        raise AssertionError("every batch should come from the checkpoint")

    monkeypatch.setattr(vlmd_fixup, "process_chunk", must_not_be_called)
    calls = []
    vlmd_fixup.fixup(*args, "azure-gpt-4.1-mini", on_progress=lambda d, t: calls.append((d, t)))

    assert calls == [(10, 25), (20, 25), (25, 25)]

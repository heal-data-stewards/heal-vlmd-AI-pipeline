"""Unit tests for vlmd_fixup: LLM repair of lint-flagged fields.

Put tests here for fixup() and its helpers. The LLM is never called:
vlmd_fixup.call_llm (or process_chunk) is monkeypatched, so these tests cover
what fixup does with the model's replies, not the prompts.
"""

import json
from pathlib import Path

import pytest

import vlmd_fixup

FORMATS = Path(__file__).resolve().parent.parent / "formats"

# --- Retrying an unparseable reply ---
# process_chunk() with a fake call_llm, so the retry rules are tested without a model.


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


# --- Keeping description and title out of the LLM's hands ---
# fixup() with process_chunk faked. Description-content issues never reach the model, and
# no fix may set description or title, even on a field sent for another issue (#82, #91).


def _lint_record(name, issues, description="Original text."):
    return {
        "name": name,
        "issues": issues,
        "source_row": {},
        "vlmd_field_draft": {"name": name, "description": description, "title": name},
    }


def _run_fixup(tmp_path, records):
    lint = tmp_path / "lint.json"
    lint.write_text(json.dumps(records), encoding="utf-8")
    out, log = tmp_path / "fixes.json", tmp_path / "cleanup.json"
    rc = vlmd_fixup.fixup(
        str(lint), str(out), str(tmp_path / "ckpt.json"), None, "test-model", str(log)
    )
    assert rc == 0
    log_entries = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
    return json.loads(out.read_text(encoding="utf-8")), log_entries


@pytest.mark.parametrize(
    "issue", ["missing_description", "description_too_short", "encoding_corruption"]
)
def test_description_only_record_is_not_sent(tmp_path, monkeypatch, issue):
    def fail(*args):
        raise AssertionError("process_chunk should not be called")

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fail)

    fixes, _ = _run_fixup(tmp_path, [_lint_record("a", [issue])])

    assert fixes == []


def test_description_issue_is_stripped_from_a_mixed_record(tmp_path, monkeypatch):
    sent = []

    def fake_process_chunk(system, base_prompt, chunk, model_key):
        sent.extend(chunk)
        return [{"field": {"name": item["name"], "type": "integer"}} for item in chunk]

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fake_process_chunk)

    records = [
        _lint_record("a", ["missing_description", "missing_type"]),
        _lint_record("b", ["description_too_short"]),
    ]
    fixes, _ = _run_fixup(tmp_path, records)

    assert [(item["name"], item["issues"]) for item in sent] == [("a", ["missing_type"])]
    assert fixes == [{"name": "a", "type": "integer"}]


def test_fix_cannot_change_description_or_title(tmp_path, monkeypatch):
    def fake_process_chunk(system, base_prompt, chunk, model_key):
        return [
            {
                "field": {
                    "name": "a",
                    "type": "integer",
                    "description": "A description the model wrote.",
                    "title": "A new title",
                },
                "justification": "",
            }
        ]

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fake_process_chunk)

    fixes, log = _run_fixup(tmp_path, [_lint_record("a", ["missing_type"])])

    assert fixes == [{"name": "a", "type": "integer"}]
    assert log[0]["rejected_keys"] == ["description", "title"]
    assert log[0]["after"] == {"name": "a", "type": "integer"}


def test_fix_cannot_ask_for_a_property_to_be_removed(tmp_path, monkeypatch):
    # Removal is how a person's emptied box reaches merge_fixes; a model may not use it.
    reply = {"field": {"name": "age", "type": "integer", "_remove": ["section"]}}
    monkeypatch.setattr(vlmd_fixup, "process_chunk", lambda *a, **k: [reply])
    fixes, _ = _run_fixup(tmp_path, [_lint_record("age", ["missing_type"])])
    assert fixes == [{"name": "age", "type": "integer"}]


# --- Which source columns are sent as context ---


def test_context_columns_include_the_columns_a_person_chose():
    overrides = {"name": "Item", "description": "Wording", "title": None}
    columns = vlmd_fixup.allowed_context_columns(str(FORMATS / "generic-csv.yaml"), overrides)
    assert {"Item", "Wording"} <= columns
    assert None not in columns


@pytest.mark.parametrize("format_yaml", sorted(FORMATS.glob("*.yaml")), ids=lambda p: p.stem)
def test_context_columns_load_for_every_format(format_yaml):
    # generic-csv lists candidate names where other formats give one string, which used
    # to raise "unhashable type: 'list'" and crash fixup for every PDF or unknown file.
    columns = vlmd_fixup.allowed_context_columns(str(format_yaml))
    assert all(isinstance(c, str) for c in columns)

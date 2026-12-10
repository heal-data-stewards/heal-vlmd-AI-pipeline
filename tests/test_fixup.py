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

ROOT = Path(__file__).resolve().parent.parent
FORMATS_DIR = ROOT / "formats"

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


# --- Progress reporting ---
# fixup()'s on_progress callback, which the MCP server turns into progress
# notifications so a client can show how far a long run has got.


def _lint_records(n):
    # missing_type, not a description issue: fixup never sends a field flagged only for its
    # description to the model, so such records would never reach a batch.
    return [
        {
            "name": f"f{i}",
            "issues": ["missing_type"],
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


def test_a_failing_on_progress_does_not_stop_the_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(vlmd_fixup, "process_chunk", _fake_process_chunk)
    monkeypatch.setattr(vlmd_fixup, "MAX_ROWS_PER_CHUNK", 10)
    lint = tmp_path / "lint.json"
    lint.write_text(json.dumps(_lint_records(25)), encoding="utf-8")
    calls = []

    def on_progress(done, total):
        calls.append((done, total))
        raise RuntimeError("client went away")

    rc = vlmd_fixup.fixup(
        str(lint),
        str(tmp_path / "fixed.json"),
        str(tmp_path / "checkpoint.json"),
        None,
        "azure-gpt-4.1-mini",
        on_progress=on_progress,
    )

    assert rc == 0
    assert len(json.loads((tmp_path / "fixed.json").read_text(encoding="utf-8"))) == 25
    # Reported once, then left alone: a client that has gone away stays gone.
    assert calls == [(10, 25)]
    assert "client went away" in capsys.readouterr().err


# --- Keeping excluded columns away from the model ---
# fixup(excluded_columns=...) with process_chunk faked. An excluded column is taken out of
# both source_row and the draft's `custom`, where the converter copies source columns under
# their own names, and the output still carries it (#170).


def _record_with_custom(custom, source_row=None):
    return {
        "name": "age",
        "issues": ["missing_type"],
        "source_row": source_row or {"variable": "age", **{k: str(v) for k, v in custom.items()}},
        "vlmd_field_draft": {"name": "age", "description": "Age in years.", "custom": custom},
    }


_NO_CUSTOM = object()


def _run_excluding(
    tmp_path, monkeypatch, record, excluded, reply_custom=_NO_CUSTOM, format_yaml=None
):
    """Run fixup on one record; return what the model was sent and the fix written.

    The fake model answers with reply_custom as the fix's `custom`, None included, or
    with no `custom` at all when it isn't given.
    """
    sent = []

    def fake_process_chunk(system, base_prompt, chunk, model_key):
        sent.extend(chunk)
        field = {"name": "age", "type": "integer"}
        if reply_custom is not _NO_CUSTOM:
            field["custom"] = reply_custom
        return [{"field": field, "justification": "", "sources": []}]

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fake_process_chunk)
    lint = tmp_path / "lint.json"
    lint.write_text(json.dumps([record]), encoding="utf-8")
    out = tmp_path / "fixes.json"
    rc = vlmd_fixup.fixup(
        str(lint),
        str(out),
        str(tmp_path / "ck.json"),
        format_yaml,
        "test-model",
        excluded_columns=excluded,
    )
    assert rc == 0
    (fix,) = json.loads(out.read_text(encoding="utf-8"))
    return sent, fix


def test_excluded_column_is_not_sent_in_source_row_or_custom(tmp_path, monkeypatch):
    record = _record_with_custom({"participant_email": "someone@example.org", "units": "years"})
    sent, _ = _run_excluding(tmp_path, monkeypatch, record, ["participant_email"])

    assert "someone@example.org" not in json.dumps(sent)
    assert sent[0]["vlmd_field_draft"]["custom"] == {"units": "years"}
    assert "units" in sent[0]["source_row"]


def test_custom_left_empty_by_an_exclusion_is_not_sent(tmp_path, monkeypatch):
    record = _record_with_custom({"participant_email": "someone@example.org"})
    sent, _ = _run_excluding(tmp_path, monkeypatch, record, ["participant_email"])
    assert "custom" not in sent[0]["vlmd_field_draft"]


def test_excluded_column_is_kept_when_the_fix_echoes_custom(tmp_path, monkeypatch):
    """merge_fixes replaces a fix's top-level keys, so an echoed custom must carry it back."""
    record = _record_with_custom({"participant_email": "someone@example.org", "units": "years"})
    _, fix = _run_excluding(
        tmp_path, monkeypatch, record, ["participant_email"], reply_custom={"units": "yrs"}
    )
    assert fix["custom"] == {"units": "yrs", "participant_email": "someone@example.org"}


def test_a_value_the_model_puts_at_an_excluded_column_is_replaced(tmp_path, monkeypatch):
    record = _record_with_custom({"participant_email": "someone@example.org"})
    _, fix = _run_excluding(
        tmp_path,
        monkeypatch,
        record,
        ["participant_email"],
        reply_custom={"participant_email": "x"},
    )
    assert fix["custom"] == {"participant_email": "someone@example.org"}


def test_a_null_custom_in_the_fix_gets_the_excluded_values_back(tmp_path, monkeypatch):
    """A draft whose custom held only excluded columns goes out without one; a model that
    answers `"custom": null` must not have merge_fixes blank the field's real custom."""
    record = _record_with_custom({"participant_email": "someone@example.org"})
    _, fix = _run_excluding(tmp_path, monkeypatch, record, ["participant_email"], reply_custom=None)
    assert fix["custom"] == {"participant_email": "someone@example.org"}


def test_a_null_custom_with_nothing_excluded_to_restore_is_left_as_given(tmp_path, monkeypatch):
    record = _record_with_custom({"units": "years"})
    _, fix = _run_excluding(tmp_path, monkeypatch, record, ["participant_email"], reply_custom=None)
    assert fix["custom"] is None


def test_a_fix_without_custom_is_left_without_one(tmp_path, monkeypatch):
    """merge_fixes then keeps the converted field's custom as it was."""
    record = _record_with_custom({"participant_email": "someone@example.org"})
    _, fix = _run_excluding(tmp_path, monkeypatch, record, ["participant_email"])
    assert "custom" not in fix


def test_dotted_heal_csv_column_is_excluded_from_nested_custom(tmp_path, monkeypatch):
    """A HEAL CSV's custom.contact.email column is custom["contact"]["email"] in the draft."""
    custom = {"contact": {"email": "someone@example.org", "role": "PI"}}
    record = _record_with_custom(
        custom, source_row={"name": "age", "custom.contact.email": "someone@example.org"}
    )
    sent, fix = _run_excluding(
        tmp_path,
        monkeypatch,
        record,
        ["custom.contact.email"],
        reply_custom={"contact": {"role": "PI"}},
    )
    assert "someone@example.org" not in json.dumps(sent)
    assert sent[0]["vlmd_field_draft"]["custom"] == {"contact": {"role": "PI"}}
    assert fix["custom"] == custom


# --- Naming excluded columns that still reach the model ---
# Only `custom` is cleaned of excluded columns. excluded_in_properties() names those the
# format maps into any other VLMD property, which the model sees in the draft it is fixing.


def _format(tmp_path, spec):
    path = tmp_path / "fmt.yaml"
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    return str(path)


def test_excluded_in_properties_names_columns_mapped_beyond_name_type_and_levels(tmp_path):
    fmt = _format(
        tmp_path,
        {
            "name_column": "variable",
            "section": {"primary_column": "site_contact"},
            "minimum_column": ["min", "lowest"],
            "description_column": {"combine": ["label", "notes"]},
            "related_concepts": [{"url_column": "link", "title_column": "link_title"}],
            "custom_columns": ["participant_email"],
        },
    )
    excluded = ["site_contact", "lowest", "notes", "link_title", "participant_email"]
    assert vlmd_fixup.excluded_in_properties(excluded, fmt) == [
        "link_title",
        "lowest",
        "notes",
        "site_contact",
    ]


def test_excluded_in_properties_in_a_heal_csv_is_every_column_but_custom(tmp_path):
    fmt = str(Path(__file__).resolve().parent.parent / "formats" / "heal-csv.yaml")
    excluded = ["standardsMappings.url", "section", "custom.contact.email"]
    assert vlmd_fixup.excluded_in_properties(excluded, fmt) == [
        "section",
        "standardsMappings.url",
    ]


def test_excluded_in_properties_without_a_format_names_none():
    assert vlmd_fixup.excluded_in_properties(["section"], None) == []


def test_fixup_warns_about_an_excluded_column_the_format_maps_to_section(
    tmp_path, monkeypatch, capsys
):
    fmt = _format(tmp_path, {"name_column": "variable", "section": {"primary_column": "site"}})
    record = _record_with_custom({"units": "years"})
    _run_excluding(tmp_path, monkeypatch, record, ["site"], format_yaml=fmt)
    out = capsys.readouterr().out
    assert "WARNING: the format maps site into VLMD properties other than custom" in out


def test_exclusion_does_not_change_the_lint_file(tmp_path, monkeypatch):
    record = _record_with_custom({"participant_email": "someone@example.org"})
    _run_excluding(tmp_path, monkeypatch, record, ["participant_email"])
    assert json.loads((tmp_path / "lint.json").read_text(encoding="utf-8")) == [record]

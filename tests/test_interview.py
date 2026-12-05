"""Unit tests for vlmd_interview: saving a confirmed column mapping as a format YAML.

Put tests here for checking a mapping (check_mapping), turning it into a format
YAML (build_format_yaml, save_format) and the `save` command line, plus the MCP
tool save_format_mapping that wraps them. Mappings are written inline, in
detect_format's proposed_mapping shape.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import TypeAdapter, ValidationError

import vlmd_interview

ROOT = Path(__file__).parent.parent
COLUMNS = ["Var", "Label", "Desc", "Type", "Form", "Choices", "Units"]


def _mapping(**overrides):
    """A complete, valid mapping over COLUMNS, with `overrides` applied."""
    mapping = {
        "name_column": "Var",
        "description_column": "Desc",
        "title_column": "Label",
        "type_mapping": {"source_column": "Type", "lookup": {"text": "string", "radio": "string"}},
        "enum_ordered": {"source_column": None, "trigger_values": []},
        "section": {"primary_column": "Form", "fallback_column": None},
        "levels": {
            "source_column": "Choices",
            "format": "pipe_separated",
            "pair_separator": ",",
            "choice_separator": "|",
        },
        "minimum_column": None,
        "maximum_column": None,
        "value_labels_column": None,
        "related_concepts": [],
        "custom_columns": ["Units"],
        "capture_unmapped_as_custom": True,
    }
    mapping.update(overrides)
    return mapping


# --- Checking a mapping ---
# check_mapping() lists every problem with a mapping, so nothing the user
# confirmed is dropped when it is saved.


def test_check_mapping_accepts_a_proposed_mapping():
    assert vlmd_interview.check_mapping(_mapping(), COLUMNS) == []


def test_check_mapping_accepts_a_minimal_mapping():
    assert vlmd_interview.check_mapping({"name_column": "Var"}) == []


def test_check_mapping_rejects_unknown_keys_at_both_levels():
    problems = vlmd_interview.check_mapping(
        _mapping(type_column="Type", section={"primary_column": "Form", "column": "Form"})
    )
    assert any("unknown key 'type_column'" in p for p in problems)
    assert any("unknown key 'column' in section" in p for p in problems)


def test_check_mapping_rejects_a_column_name_where_an_object_belongs():
    problems = vlmd_interview.check_mapping(_mapping(section="Form"))
    expected = 'section must be an object like {"primary_column": ..., "fallback_column": ...}'
    assert problems == [f"{expected}, not 'Form'"]


def test_check_mapping_rejects_wrong_value_shapes():
    problems = vlmd_interview.check_mapping(
        _mapping(title_column=["Label"], custom_columns="Units", capture_unmapped_as_custom="yes")
    )
    assert len(problems) == 3


def test_check_mapping_requires_a_name_column():
    assert vlmd_interview.check_mapping({"description_column": "Desc"}) == [
        "name_column is required: the column holding each variable's name"
    ]


def test_check_mapping_rejects_columns_the_file_does_not_have():
    problems = vlmd_interview.check_mapping(
        _mapping(levels={"source_column": "Choice"}, custom_columns=["Unit"]), COLUMNS
    )
    assert problems == [
        "levels.source_column names 'Choice', which is not a column of the file",
        "custom_columns[0] names 'Unit', which is not a column of the file",
    ]


# --- Saving a mapping ---


def test_save_format_writes_every_confirmed_setting(tmp_path):
    path = vlmd_interview.save_format("demo", _mapping(), columns=COLUMNS, formats_dir=tmp_path)
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    assert doc["type_mapping"]["source_column"] == "Type"
    assert doc["section"]["primary_column"] == "Form"
    assert doc["levels"]["source_column"] == "Choices"
    assert doc["title_column"] == "Label"


def test_save_format_writes_nothing_and_logs_when_the_mapping_has_problems(tmp_path, capsys):
    with pytest.raises(ValueError, match="unknown key 'type_column'"):
        vlmd_interview.save_format("demo", _mapping(type_column="Type"), formats_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert "Rejected format mapping for demo" in capsys.readouterr().err


def test_save_command_exits_1_on_a_mapping_with_problems(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "vlmd_interview.py"),
            "save",
            "--applid",
            "demo",
            "--mapping-json",
            json.dumps(_mapping(section="Form")),
            "--formats-dir",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "section must be an object" in result.stderr
    assert list(tmp_path.iterdir()) == []


# --- The MCP tool ---
# save_format_mapping's typed `mapping` is what the model sees as the tool's
# input schema; the MCP server validates arguments against it before the call.


def test_tool_schema_forbids_keys_outside_the_mapping_shape():
    from mcp_server import server

    adapter = TypeAdapter(server.FormatMapping)
    adapter.validate_python(_mapping())
    with pytest.raises(ValidationError, match="type_column"):
        adapter.validate_python(_mapping(type_column="Type"))
    with pytest.raises(ValidationError):
        adapter.validate_python(_mapping(section="Form"))
    assert adapter.json_schema()["additionalProperties"] is False


def test_tool_returns_the_problems_instead_of_saving(tmp_path, monkeypatch):
    from mcp_server import server

    monkeypatch.setattr(vlmd_interview, "FORMATS_DIR", tmp_path)
    result = server.save_format_mapping(
        "demo", _mapping(levels={"source_column": "Choice"}), columns=COLUMNS
    )
    assert result["success"] is False
    assert "'Choice', which is not a column of the file" in result["error"]
    assert list(tmp_path.iterdir()) == []


def test_tool_schema_and_check_mapping_know_the_same_keys():
    from mcp_server import server

    schema = TypeAdapter(server.FormatMapping).json_schema()
    known = (
        set(vlmd_interview.COLUMN_KEYS)
        | set(vlmd_interview.NESTED_KEYS)
        | set(vlmd_interview.OTHER_KEYS)
    )
    assert set(schema["properties"]) == known
    # Each nested setting is anyOf [a $ref to its object, null].
    for key, fields in vlmd_interview.NESTED_KEYS.items():
        ref = next(o["$ref"] for o in schema["properties"][key]["anyOf"] if "$ref" in o)
        assert set(schema["$defs"][ref.split("/")[-1]]["properties"]) == set(fields), key

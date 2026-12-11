"""Unit tests for vlmd_interview: saving a confirmed column mapping as a format YAML.

Put tests here for checking a mapping (check_mapping), turning it into a format
YAML (build_format_yaml, save_format) and the `save` command line, plus the MCP
tool save_format_mapping that wraps them. Mappings are written inline, in
detect_format's proposed_mapping shape. Call save_format with a tmp_path
formats_dir so nothing is written into the repo's formats/.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import TypeAdapter, ValidationError

import vlmd_interview
from vlmd_interview import save_format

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


def _run_save(tmp_path, mapping, *extra):
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "vlmd_interview.py"),
            "save",
            "--applid",
            "demo",
            "--mapping-json",
            json.dumps(mapping),
            "--formats-dir",
            str(tmp_path),
            *extra,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_save_command_keeps_column_names_that_contain_commas(tmp_path):
    """REDCap's choices column has commas in its name, so --columns-json is a JSON array."""
    redcap_choices = "Choices, Calculations, OR Slider Labels"
    columns = ["Variable / Field Name", "Field Type", redcap_choices, " Padded "]
    mapping = {
        "name_column": "Variable / Field Name",
        "levels": {"source_column": redcap_choices, "format": "redcap"},
        "custom_columns": [" Padded "],
    }
    result = _run_save(tmp_path, mapping, "--columns-json", json.dumps(columns))
    assert result.returncode == 0, result.stderr
    doc = yaml.safe_load((tmp_path / "demo.yaml").read_text(encoding="utf-8"))
    assert doc["levels"]["source_column"] == redcap_choices
    assert doc["custom_columns"] == [" Padded "]


@pytest.mark.parametrize("columns_json", ["Var,Desc", '{"Var": 1}', '["Var", 2]'])
def test_save_command_exits_1_on_columns_that_arent_a_json_array_of_strings(tmp_path, columns_json):
    result = _run_save(tmp_path, {"name_column": "Var"}, "--columns-json", columns_json)
    assert result.returncode == 1
    assert "--columns-json" in result.stderr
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


# --- Where a mapping is saved ---
# save_format writes formats_dir/{applid}.yaml for a plain file name only.

MAPPING = {"name_column": "Variable", "description_column": "Label"}


@pytest.mark.parametrize(
    "applid",
    [
        "10154341",
        "VLMD_06162026",
        "HDP01477_WachsLab_edited",
        "Study-A.v1.2",
        # chat_pipeline falls back to the uploaded file's name when the APPL_ID is unknown.
        "My DD (v2)",
    ],
)
def test_save_format_writes_applid_yaml(tmp_path, applid):
    path = save_format(applid, MAPPING, formats_dir=tmp_path)
    assert path == str(tmp_path / f"{applid}.yaml")
    assert (tmp_path / f"{applid}.yaml").exists()


@pytest.mark.parametrize(
    "applid", ["../escaped", "sub/escaped", "sub\\escaped", ".hidden", "..", ""]
)
def test_save_format_refuses_an_applid_that_isnt_a_plain_file_name(tmp_path, applid):
    formats_dir = tmp_path / "formats"
    formats_dir.mkdir()
    with pytest.raises(ValueError, match="can't be used as a file name"):
        save_format(applid, MAPPING, formats_dir=formats_dir)
    assert list(tmp_path.rglob("*.yaml")) == []


def test_save_format_does_not_back_up_a_file_outside_formats_dir(tmp_path):
    """save_format refuses a traversal applid before backing anything up, so the file stays put."""
    formats_dir = tmp_path / "formats"
    formats_dir.mkdir()
    victim = tmp_path / "victim.yaml"
    victim.write_text("keep: me\n", encoding="utf-8")
    with pytest.raises(ValueError):
        save_format("../victim", MAPPING, formats_dir=formats_dir)
    assert victim.read_text(encoding="utf-8") == "keep: me\n"
    assert not (tmp_path / "victim.yaml.bak").exists()


# --- Built-in formats are never replaced ---
# save_format replaces only a YAML it saved itself (one with a top-level _source block).


def test_save_format_refuses_to_replace_a_built_in_format(tmp_path):
    builtin = tmp_path / "generic-csv.yaml"
    builtin.write_text("name: generic-csv\n", encoding="utf-8")
    with pytest.raises(ValueError, match="built-in format"):
        save_format("generic-csv", MAPPING, formats_dir=tmp_path)
    assert builtin.read_text(encoding="utf-8") == "name: generic-csv\n"
    assert not (tmp_path / "generic-csv.yaml.bak").exists()


@pytest.mark.parametrize("name", ["cde", "generic-csv", "hbcd", "redcap", "stata"])
def test_every_shipped_built_in_format_is_recognised_as_built_in(name):
    assert not vlmd_interview._is_saved_study_format(vlmd_interview.FORMATS_DIR / f"{name}.yaml")


@pytest.mark.parametrize("name", ["10154341", "VLMD_06162026"])
def test_committed_study_formats_can_be_saved_again(name):
    assert vlmd_interview._is_saved_study_format(vlmd_interview.FORMATS_DIR / f"{name}.yaml")


def test_save_format_replaces_an_earlier_save_for_the_same_applid(tmp_path):
    save_format("10154341", MAPPING, formats_dir=tmp_path)
    save_format("10154341", {"name_column": "Var"}, formats_dir=tmp_path)
    assert (tmp_path / "10154341.yaml.bak").exists()
    assert "Var" in (tmp_path / "10154341.yaml").read_text(encoding="utf-8")


def test_save_format_without_replace_saved_keeps_an_earlier_save(tmp_path):
    save_format("10154341", MAPPING, formats_dir=tmp_path)
    before = (tmp_path / "10154341.yaml").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="already holds a saved mapping"):
        save_format("10154341", {"name_column": "Var"}, formats_dir=tmp_path, replace_saved=False)
    assert (tmp_path / "10154341.yaml").read_text(encoding="utf-8") == before
    assert not (tmp_path / "10154341.yaml.bak").exists()


def test_save_format_reads_formats_dir_when_called(tmp_path, monkeypatch):
    monkeypatch.setattr(vlmd_interview, "FORMATS_DIR", tmp_path)
    assert save_format("10154341", MAPPING) == str(tmp_path / "10154341.yaml")


def test_cli_save_exits_1_for_an_unsafe_applid(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "vlmd_interview.py",
            "save",
            "--applid",
            "../escaped",
            "--mapping-json",
            '{"name_column": "Variable"}',
            "--formats-dir",
            str(tmp_path),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        vlmd_interview.main()
    assert exc.value.code == 1
    assert "can't be used as a file name" in capsys.readouterr().err
    assert list(tmp_path.parent.rglob("escaped*")) == []

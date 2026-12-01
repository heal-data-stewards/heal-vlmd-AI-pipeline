"""Unit tests for vlmd_interview: saving a confirmed column mapping as a format YAML.

Put tests here for save_format() and its helpers, and for the MCP tool that wraps it,
save_format_mapping in mcp_server/server.py, where what's tested is how the tool reports
save_format's errors. Every test writes into tmp_path, never into formats/.
"""

import functools

import pytest
import yaml

import vlmd_interview
from mcp_server import server

MAPPING = {
    "name_column": "var_key",
    "description_column": "human_label",
    "type_mapping": {"source_column": "kind", "lookup": {"int": "integer"}},
    "section": {"primary_column": "group_name", "fallback_column": None},
}

# --- Naming the saved format ---
# The file is formats/{APPL_ID}.yaml, or formats/{HDP ID}.yaml without an APPL_ID (#74).


def test_saved_under_the_appl_id(tmp_path):
    path = vlmd_interview.save_format("12345678", MAPPING, hdp_id="HDP01234", formats_dir=tmp_path)

    doc = yaml.safe_load((tmp_path / "12345678.yaml").read_text(encoding="utf-8"))
    assert path == str(tmp_path / "12345678.yaml")
    assert doc["format_name"] == "12345678"
    assert doc["_source"]["appl_id"] == "12345678"


def test_numeric_appl_id_is_accepted(tmp_path):
    vlmd_interview.save_format(12345678, MAPPING, formats_dir=tmp_path)

    assert (tmp_path / "12345678.yaml").exists()


@pytest.mark.parametrize("applid", [None, ""])
def test_without_an_appl_id_the_hdp_id_names_it(tmp_path, applid):
    path = vlmd_interview.save_format(applid, MAPPING, hdp_id="HDP99996", formats_dir=tmp_path)

    doc = yaml.safe_load((tmp_path / "HDP99996.yaml").read_text(encoding="utf-8"))
    assert path == str(tmp_path / "HDP99996.yaml")
    assert doc["format_name"] == "HDP99996"
    assert doc["_source"]["appl_id"] == ""
    assert doc["_source"]["hdp_id"] == "HDP99996"


def test_neither_id_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="APPL_ID or an HDP ID"):
        vlmd_interview.save_format("", MAPPING, formats_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("applid", ["HDP/99996", "../escape", "12 34", "."])
def test_names_that_are_not_a_plain_file_name_are_refused(tmp_path, applid):
    with pytest.raises(ValueError, match="letters, digits"):
        vlmd_interview.save_format(applid, MAPPING, formats_dir=tmp_path / "formats")
    assert not (tmp_path / "escape.yaml").exists()


# --- Checking the mapping ---
# A mapping that can't be saved is refused with a message saying what to fix.


def test_mapping_without_a_name_column_is_refused(tmp_path):
    with pytest.raises(ValueError, match="name_column"):
        vlmd_interview.save_format("1", {"description_column": "d"}, formats_dir=tmp_path)


@pytest.mark.parametrize("key", vlmd_interview.MAPPING_OBJECT_KEYS)
def test_parts_that_must_be_objects_are_checked(tmp_path, key):
    with pytest.raises(TypeError, match=rf"mapping\['{key}'\] must be an object"):
        vlmd_interview.save_format("1", {**MAPPING, key: "group_name"}, formats_dir=tmp_path)


# --- The save_format_mapping MCP tool ---
# The tool must return success false with a reason, never raise: a raised exception
# reaches the model as a bare "Error executing tool", which it then explains by guessing.


@pytest.fixture
def save_into_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(
        vlmd_interview,
        "save_format",
        functools.partial(vlmd_interview.save_format, formats_dir=tmp_path),
    )
    return tmp_path


def test_tool_saves_under_the_hdp_id_without_an_appl_id(save_into_tmp):
    result = server.save_format_mapping(MAPPING, hdp_id="HDP99996")

    assert result == {"success": True, "format_yaml": str(save_into_tmp / "HDP99996.yaml")}


def test_tool_accepts_columns_as_a_comma_separated_string(save_into_tmp, monkeypatch):
    seen = {}
    real = vlmd_interview.save_format

    def spy(*args, **kwargs):
        seen["columns"] = kwargs["columns"]
        return real(*args, **kwargs)

    monkeypatch.setattr(vlmd_interview, "save_format", spy)

    result = server.save_format_mapping(MAPPING, applid="1", columns="var_key, human_label")

    assert result["success"] is True
    assert seen["columns"] == ["var_key", "human_label"]


def test_tool_reports_a_bad_mapping_as_a_failure(save_into_tmp):
    result = server.save_format_mapping({**MAPPING, "section": "group_name"}, applid="1")

    assert result["success"] is False
    assert "mapping['section'] must be an object" in result["error"]


def test_tool_reports_an_unexpected_error_with_its_text(monkeypatch):
    def broken(*args, **kwargs):
        raise PermissionError("[Errno 13] Permission denied: 'formats/1.yaml'")

    monkeypatch.setattr(vlmd_interview, "save_format", broken)

    result = server.save_format_mapping(MAPPING, applid="1")

    assert result == {
        "success": False,
        "error": "Saving the format failed: PermissionError: "
        "[Errno 13] Permission denied: 'formats/1.yaml'",
    }

"""Unit tests for vlmd_interview: saving a confirmed mapping as a format YAML.

Put tests here for save_format() and its helpers, and for how the MCP tool that wraps it,
save_format_mapping in mcp_server/server.py, reports their errors (which names that tool
may write is tested in test_mcp_server.py). Every test writes into tmp_path, never into
the repo's formats/.
"""

import sys

import pytest
import yaml

import vlmd_interview
from mcp_server import server
from vlmd_interview import save_format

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


@pytest.mark.parametrize("applid", ["../escaped", "sub/escaped", "sub\\escaped", ".hidden", ".."])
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


def test_an_hdp_id_that_isnt_a_plain_file_name_is_refused(tmp_path):
    with pytest.raises(ValueError, match="hdp_id '../escape' can't be used as a file name"):
        save_format(None, MAPPING, hdp_id="../escape", formats_dir=tmp_path / "formats")
    assert not (tmp_path / "escape.yaml").exists()


@pytest.mark.parametrize("applid", [None, ""])
def test_saving_again_under_an_hdp_id_backs_up_under_that_name(tmp_path, applid):
    for _ in range(2):
        save_format(applid, MAPPING, hdp_id="HDP99996", formats_dir=tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["HDP99996.yaml", "HDP99996.yaml.bak"]


# --- Checking the mapping ---
# A mapping that can't be saved is refused with a message saying what to fix.


def test_mapping_without_a_name_column_is_refused(tmp_path):
    with pytest.raises(ValueError, match="name_column"):
        vlmd_interview.save_format("1", {"description_column": "d"}, formats_dir=tmp_path)


@pytest.mark.parametrize(
    "mapping",
    [
        {"name": "var_key", "description": "human_label", "type": "kind", "section": "group_name"},
        # A retry that adds only name_column would save a format without descriptions.
        {"name": "var_key", "description": "human_label", "name_column": "var_key"},
    ],
)
def test_the_short_review_mapping_is_refused_by_name(tmp_path, mapping):
    with pytest.raises(ValueError, match="Pass its `proposed_mapping` instead.*description_column"):
        save_format("1", mapping, formats_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_review_mapping_keys_match_what_detection_returns():
    """The short mapping's keys, apart from section, which proposed_mapping has too."""
    from vlmd_detect import review_mapping

    spec = {"format_yaml_path": None, "proposed_mapping": MAPPING, "columns": ["Variable", "Label"]}
    short = review_mapping(spec, vlmd_interview.FORMATS_DIR)
    assert set(short) - {"section"} == set(vlmd_interview.REVIEW_MAPPING_KEYS)


@pytest.mark.parametrize("key", vlmd_interview.MAPPING_OBJECT_KEYS)
def test_parts_that_must_be_objects_are_checked(tmp_path, key):
    with pytest.raises(TypeError, match=rf"mapping\['{key}'\] must be an object"):
        vlmd_interview.save_format("1", {**MAPPING, key: "group_name"}, formats_dir=tmp_path)


# --- The save_format_mapping MCP tool ---
# The tool must return success false with a reason, never raise: a raised exception
# reaches the model as a bare "Error executing tool", which it then explains by guessing.


@pytest.fixture
def save_into_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(vlmd_interview, "FORMATS_DIR", tmp_path)
    return tmp_path


def test_tool_saves_under_the_hdp_id_without_an_appl_id(save_into_tmp):
    result = server.save_format_mapping(MAPPING, hdp_id="HDP99996")

    assert result == {"success": True, "format_yaml": str(save_into_tmp / "HDP99996.yaml")}


def test_tool_does_not_replace_a_format_saved_under_the_hdp_id(save_into_tmp):
    assert server.save_format_mapping(MAPPING, hdp_id="HDP99996")["success"] is True

    result = server.save_format_mapping({"name_column": "other"}, hdp_id="HDP99996")

    assert result["success"] is False
    assert "already holds a saved mapping" in result["error"]
    assert [p.name for p in save_into_tmp.iterdir()] == ["HDP99996.yaml"]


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

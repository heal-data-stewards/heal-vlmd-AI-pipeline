"""Unit tests for vlmd_interview: saving a confirmed mapping as formats/{applid}.yaml.

Put tests here for save_format() and build_format_yaml(), called with a tmp_path
formats_dir so nothing is written into the repo's formats/.
"""

import sys

import pytest

import vlmd_interview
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

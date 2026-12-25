"""Unit tests for vlmd_ndar_catalog: the reuse catalog of reviewed NDA structure conversions.

Put tests here for the stamp, the lookup statuses, writing an entry, and writing a structure's
VLMD files from an entry. Each test builds its own small catalog in tmp_path; none reads the
committed data/ndar-catalog (tests/test_ndar_catalog_data.py checks that). How fetch_and_convert
uses the catalog is tested in test_ndar_lookup.py.
"""

import json

import pandas as pd
import pytest

import vlmd_ndar
import vlmd_ndar_catalog as cat


def definition(**changes):
    """An NDA definition of two elements, as vlmd_ndar reads one."""
    rows = [
        {
            "ElementName": "q1",
            "DataType": "Integer",
            "Size": "",
            "Required": "Recommended",
            "Condition": "",
            "ElementDescription": "Question 1",
            "ValueRange": "0;1",
            "Notes": "0=No; 1=Yes",
            "Aliases": "",
        },
        {
            "ElementName": "q2",
            "DataType": "String",
            "Size": "20",
            "Required": "Recommended",
            "Condition": "",
            "ElementDescription": "Question 2",
            "ValueRange": "",
            "Notes": "",
            "Aliases": "",
        },
    ]
    rows[0].update(changes)
    return pd.DataFrame(rows, columns=vlmd_ndar.NDA_COLUMNS)


FIELDS = [
    {
        "name": "q1",
        "description": "Question 1",
        "type": "integer",
        "section": "phq01",
        "constraints": {"enum": ["0", "1"]},
        "enumLabels": {"0": "No", "1": "Yes"},
    },
    {"name": "q2", "description": "Question 2", "type": "string", "section": "phq01"},
]


def make_entry(tmp_path, reviewed=True, df=None, fields=None, short_name="phq01"):
    rc = cat.write_entry(
        short_name,
        fields or FIELDS,
        definition() if df is None else df,
        {"base_study": "HDP00001"},
        reviewed=reviewed,
        catalog=tmp_path / "catalog",
    )
    assert rc == 0
    return tmp_path / "catalog"


# --- The stamp ---
# definition_hash() is what tells a fresh entry from a stale one.


def test_hash_is_the_same_for_the_same_definition():
    assert cat.definition_hash(definition()) == cat.definition_hash(definition())


@pytest.mark.parametrize("column", ["ValueRange", "Notes", "DataType", "ElementDescription"])
def test_hash_changes_when_a_column_the_output_depends_on_changes(column):
    assert cat.definition_hash(definition()) != cat.definition_hash(definition(**{column: "x"}))


@pytest.mark.parametrize("column", ["Size", "Condition"])
def test_hash_ignores_columns_that_do_not_reach_the_output(column):
    assert cat.definition_hash(definition()) == cat.definition_hash(definition(**{column: "99"}))


def test_hash_changes_when_elements_are_reordered():
    df = definition()
    assert cat.definition_hash(df) != cat.definition_hash(df.iloc[::-1])


# --- Looking a structure up ---


def test_a_structure_not_in_the_catalog_is_new(tmp_path):
    assert cat.check("phq01", definition(), tmp_path / "empty")["status"] == cat.NEW


def test_a_reviewed_entry_that_matches_nda_is_used_without_approval(tmp_path):
    catalog = make_entry(tmp_path)
    result = cat.check("phq01", definition(), catalog)
    assert result["status"] == cat.REVIEWED
    assert not cat.needs_approval(result["status"])


def test_an_unreviewed_entry_that_matches_nda_needs_approval(tmp_path):
    catalog = make_entry(tmp_path, reviewed=False)
    result = cat.check("phq01", definition(), catalog)
    assert result["status"] == cat.UNREVIEWED
    assert cat.needs_approval(result["status"])


def test_an_entry_is_stale_once_nda_changes_the_definition(tmp_path):
    catalog = make_entry(tmp_path)
    result = cat.check("phq01", definition(ValueRange="0;1;2"), catalog)
    assert result["status"] == cat.STALE
    assert cat.needs_approval(result["status"])


def test_a_short_name_that_is_not_a_plain_name_is_refused(tmp_path):
    with pytest.raises(ValueError):
        cat.load_entry("../phq01", tmp_path)


def test_the_catalog_directory_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(cat.CATALOG_ENV, str(tmp_path / "elsewhere"))
    assert cat.catalog_dir() == tmp_path / "elsewhere"
    assert cat.catalog_dir(tmp_path / "given") == tmp_path / "given"


# --- Writing an entry ---


def test_an_entry_has_the_vlmd_files_and_its_provenance(tmp_path):
    catalog = make_entry(tmp_path)

    folder = catalog / "phq01"
    assert {p.name for p in folder.iterdir()} == {
        "entry.json",
        "phq01.vlmd.csv",
        "phq01.vlmd.json",
    }
    entry = json.loads((folder / "entry.json").read_text())
    assert entry["reviewed"] is True
    assert entry["base_study"] == "HDP00001"
    assert entry["nda_definition_hash"] == cat.definition_hash(definition())
    assert entry["nda_element_count"] == 2
    assert [f["name"] for f in cat.load_fields("phq01", catalog)] == ["q1", "q2"]


def test_writing_an_entry_again_replaces_it(tmp_path):
    catalog = make_entry(tmp_path, reviewed=False)
    make_entry(tmp_path, reviewed=True)
    assert cat.load_entry("phq01", catalog)["reviewed"] is True


def test_fields_that_fail_validation_leave_no_entry(tmp_path):
    bad = [{"name": "q1", "description": "Q", "type": "not-a-type"}]
    rc = cat.write_entry("phq01", bad, definition(), {}, True, tmp_path / "catalog")
    assert rc == 2
    assert cat.load_entry("phq01", tmp_path / "catalog") is None


def test_decimal_limits_are_kept_and_the_entry_says_why(tmp_path):
    """healdata_utils rejects decimal minimum/maximum that the platform schema allows (#136)."""
    fields = [
        {
            "name": "t",
            "description": "T-score",
            "type": "number",
            "section": "phq01",
            "constraints": {"minimum": 27.5, "maximum": 64.2},
        }
    ]
    catalog = make_entry(tmp_path, fields=fields)
    assert cat.load_fields("phq01", catalog)[0]["constraints"] == {"minimum": 27.5, "maximum": 64.2}
    assert "#136" in cat.load_entry("phq01", catalog)["validator_mismatch"]


# --- Writing a structure's files from an entry ---
# The layout is the one run_pipeline.run() writes, so a catalog hit sits in the output beside
# the structures converted afresh.


def test_files_are_written_where_run_pipeline_writes_them(tmp_path):
    catalog = make_entry(tmp_path)
    definition_file = tmp_path / "phq01_definitions.csv"
    definition().to_csv(definition_file, index=False)
    out, dest = tmp_path / "out", tmp_path / "dest"

    rc = cat.write_from_catalog(
        "phq01", "HDP00009", "7", "Study - phq01", "Study", out, dest, definition_file, catalog
    )

    assert rc == 0
    folder = out / "vlmd" / "HDP00009_phq01"
    assert {p.name for p in folder.iterdir()} == {
        "HDP00009_phq01.vlmd.csv",
        "HDP00009_phq01.vlmd.json",
        "metadata.yaml",
    }
    doc = json.loads((folder / "HDP00009_phq01.vlmd.json").read_text())
    assert doc["title"] == "Study - phq01"
    assert [f["name"] for f in doc["fields"]] == ["q1", "q2"]
    assert (out / "input" / "phq01_definitions.csv").exists()
    assert (dest / "HDP00009" / "vlmd" / "HDP00009_phq01" / "HDP00009_phq01.vlmd.json").exists()
    assert (dest / "HDP00009" / "input" / "phq01_definitions.csv").exists()
    assert not list(folder.glob("_catalog*"))

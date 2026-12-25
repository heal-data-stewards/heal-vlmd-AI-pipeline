"""Checks on the committed catalog, data/ndar-catalog/.

Put tests here for what every catalog entry must satisfy, so a hand edit or a bad rebuild shows
up in CI. How the catalog code behaves is tested in test_ndar_catalog.py, on small catalogs built
in tmp_path.
"""

import json

import pytest

import vlmd_merge
import vlmd_ndar_catalog as cat

ENTRIES = sorted(p for p in cat.DEFAULT_CATALOG_DIR.iterdir() if p.is_dir())


def test_the_catalog_is_not_empty():
    assert ENTRIES


@pytest.mark.parametrize("folder", ENTRIES, ids=lambda p: p.name)
def test_entry_has_its_files_and_provenance(folder):
    assert {p.name for p in folder.iterdir()} == {
        "entry.json",
        f"{folder.name}.vlmd.csv",
        f"{folder.name}.vlmd.json",
    }
    entry = json.loads((folder / "entry.json").read_text())
    assert entry["short_name"] == folder.name
    assert isinstance(entry["reviewed"], bool)
    assert len(entry["nda_definition_hash"]) == 64
    assert entry["base_study"]
    assert entry["nda_element_count"] > 0


@pytest.mark.parametrize("folder", ENTRIES, ids=lambda p: p.name)
def test_entry_fields_are_valid_and_named_once(folder):
    fields = cat.load_fields(folder.name)
    names = [f["name"] for f in fields]
    assert len(names) == len(set(names))

    entry = json.loads((folder / "entry.json").read_text())
    errors: list[str] = []
    doc = {"schemaVersion": "0.3.2", "title": folder.name, "fields": fields}
    valid = vlmd_merge.validate_output(doc, errors)
    if not valid:
        # The only errors an entry may have are the known decimal-limit mismatch, and it says so.
        assert "validator_mismatch" in entry
        assert all(cat._DECIMAL_LIMIT_ERROR.fullmatch(e) for e in errors), errors

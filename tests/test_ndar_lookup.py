"""Unit tests for vlmd_ndar_lookup: fetching NDA structures and converting them in a batch.

Put tests here for the code around the network and the conversion, with
vlmd_ndar_lookup.fetch_structures and vlmd_ndar.convert_workbook replaced by stubs. Tests never
touch the network or call an LLM.
"""

from pathlib import Path

import pandas as pd
import pytest

import vlmd_ndar
import vlmd_ndar_catalog
import vlmd_ndar_lookup


@pytest.fixture(autouse=True)
def empty_catalog(tmp_path, monkeypatch):
    """No test here reads the committed catalog: an empty one unless a test builds its own."""
    monkeypatch.setenv(vlmd_ndar_catalog.CATALOG_ENV, str(tmp_path / "no-catalog"))


# --- Which structures count as converted ---
# fetch_and_convert() learns from convert_workbook's return value whether every form succeeded,
# and only falls back to looking at the output files when it didn't.


def _stub_fetch(monkeypatch):
    monkeypatch.setattr(
        vlmd_ndar_lookup,
        "fetch_structures",
        lambda names, dest: [
            {"short_name": n, "success": True, "path": str(dest / n)} for n in names
        ],
    )


def test_all_forms_succeeding_marks_every_structure_converted(tmp_path, monkeypatch):
    _stub_fetch(monkeypatch)
    # Succeeds without writing the file name the lookup's glob looks for.
    monkeypatch.setattr(vlmd_ndar, "convert_workbook", lambda *args, **kwargs: 0)

    result = vlmd_ndar_lookup.fetch_and_convert(
        ["phq901", "ndar_subject01"], "", "1", "T", str(tmp_path)
    )

    assert result["converted"] == ["phq901", "ndar_subject01"]
    assert result["failed"] == []


def test_failed_run_with_no_output_marks_every_structure_failed(tmp_path, monkeypatch):
    _stub_fetch(monkeypatch)
    monkeypatch.setattr(vlmd_ndar, "convert_workbook", lambda *args, **kwargs: 1)

    result = vlmd_ndar_lookup.fetch_and_convert(["phq901"], "", "1", "T", str(tmp_path))

    assert result["converted"] == []
    assert result["failed"] == ["phq901"]


def test_failed_run_still_counts_a_structure_whose_files_were_written(tmp_path, monkeypatch):
    """convert_workbook does not say which form failed, so output on disk is the fallback."""
    _stub_fetch(monkeypatch)

    def convert_one_of_two(*args, **kwargs):
        vlmd_dir = tmp_path / "vlmd" / "phq901"
        vlmd_dir.mkdir(parents=True)
        (vlmd_dir / "phq901.vlmd.json").write_text("{}", encoding="utf-8")
        return 1

    monkeypatch.setattr(vlmd_ndar, "convert_workbook", convert_one_of_two)

    result = vlmd_ndar_lookup.fetch_and_convert(["phq901", "other01"], "", "1", "T", str(tmp_path))

    assert result["converted"] == ["phq901"]
    assert result["failed"] == ["other01"]


# --- Refusing names that could leave the output directory ---
# short_name goes into a URL and a file name, and hdp_id into a directory name; both reach
# fetch_and_convert from vlmd-app's request body.


@pytest.mark.parametrize("short_name", ["../x", "a/b", "phq 9", "", "phq9\u00e9"])
def test_fetch_structure_csv_refuses_a_short_name_that_is_not_a_plain_name(short_name, tmp_path):
    with pytest.raises(ValueError, match="short_name"):
        vlmd_ndar_lookup.fetch_structure_csv(short_name, tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_a_bad_short_name_is_one_structure_failing_not_the_batch(tmp_path):
    results = vlmd_ndar_lookup.fetch_structures(["../x"], tmp_path)

    assert results[0]["success"] is False
    assert "short_name" in results[0]["error"]


@pytest.mark.parametrize("hdp_id", ["../x", "a/b", "HDP 1"])
def test_fetch_and_convert_refuses_an_hdp_id_that_is_not_a_plain_name(hdp_id, tmp_path):
    with pytest.raises(ValueError, match="HDP ID"):
        vlmd_ndar_lookup.fetch_and_convert(["phq901"], hdp_id, "1", "T", str(tmp_path))

    assert list(tmp_path.iterdir()) == []


# --- A second batch for the same HDP ID ---
# convert_workbook converts every definitions file in the fetch directory.


def test_fetch_and_convert_removes_definitions_an_earlier_batch_fetched(tmp_path, monkeypatch):
    fetch_dir = tmp_path / "ndar_fetch" / "HDP00001"
    fetch_dir.mkdir(parents=True)
    old = fetch_dir / "old01_definitions.csv"
    old.write_text("ElementName\n")
    seen = {}
    _stub_fetch(monkeypatch)

    def stub_convert(*args, **kwargs):
        seen["old_present"] = old.exists()
        return 0

    monkeypatch.setattr(vlmd_ndar, "convert_workbook", stub_convert)

    vlmd_ndar_lookup.fetch_and_convert(["phq901"], "HDP00001", "1", "T", str(tmp_path))

    assert seen == {"old_present": False}


# --- Reusing the catalog ---
# A structure whose reviewed entry matches NDA's current definition is written from the entry and
# is not handed to convert_workbook.

DEFINITION = pd.DataFrame(
    [["q1", "Integer", "", "Recommended", "", "Question 1", "0;1", "0=No; 1=Yes", ""]],
    columns=vlmd_ndar.NDA_COLUMNS,
)
ENTRY_FIELDS = [
    {
        "name": "q1",
        "description": "Question 1",
        "type": "integer",
        "section": "phq01",
        "constraints": {"enum": ["0", "1"]},
        "enumLabels": {"0": "No", "1": "Yes"},
    }
]


def _stub_fetch_writing(monkeypatch, changed=()):
    """fetch_structures that writes each short_name's definition file; those in changed differ."""

    def fetch(names, dest):
        dest.mkdir(parents=True, exist_ok=True)
        results = []
        for n in names:
            df = DEFINITION.copy()
            if n in changed:
                df.loc[0, "ValueRange"] = "0;1;2"
            path = dest / f"{n}_definitions.csv"
            df.to_csv(path, index=False)
            results.append({"short_name": n, "success": True, "path": str(path)})
        return results

    monkeypatch.setattr(vlmd_ndar_lookup, "fetch_structures", fetch)


def _add_entry(tmp_path, short_name, reviewed=True):
    catalog = tmp_path / "catalog"
    rc = vlmd_ndar_catalog.write_entry(
        short_name, ENTRY_FIELDS, DEFINITION, {}, reviewed=reviewed, catalog=catalog
    )
    assert rc == 0
    return str(catalog)


def test_a_reviewed_entry_is_written_without_converting(tmp_path, monkeypatch):
    _stub_fetch_writing(monkeypatch)
    catalog = _add_entry(tmp_path, "phq01")
    calls = []
    monkeypatch.setattr(vlmd_ndar, "convert_workbook", lambda *a, **k: calls.append(a) or 0)

    result = vlmd_ndar_lookup.fetch_and_convert(
        ["phq01"], "HDP00009", "7", "Study", str(tmp_path / "out"), catalog=catalog
    )

    assert calls == []
    assert result["converted"] == ["phq01"]
    assert result["failed"] == []
    assert result["catalog"] == {
        "phq01": {
            "status": "catalog_reviewed",
            "needs_approval": False,
            "reason": "reviewed entry",
        }
    }
    assert (tmp_path / "out" / "vlmd" / "HDP00009_phq01" / "HDP00009_phq01.vlmd.json").exists()


def test_the_rest_of_a_batch_is_converted_and_the_hit_is_not(tmp_path, monkeypatch):
    _stub_fetch_writing(monkeypatch)
    catalog = _add_entry(tmp_path, "phq01")
    seen = {}

    def convert(input_path, *args, **kwargs):
        seen["files"] = sorted(p.name for p in Path(input_path).iterdir())
        return 0

    monkeypatch.setattr(vlmd_ndar, "convert_workbook", convert)

    result = vlmd_ndar_lookup.fetch_and_convert(
        ["phq01", "other01"], "HDP00009", "7", "Study", str(tmp_path / "out"), catalog=catalog
    )

    assert seen["files"] == ["other01_definitions.csv"]
    assert result["converted"] == ["phq01", "other01"]
    assert result["catalog"]["phq01"]["needs_approval"] is False
    assert result["catalog"]["other01"] == {
        "status": "new",
        "needs_approval": True,
        "reason": "not in the catalog",
    }


def test_a_stale_entry_is_converted_afresh_and_needs_approval(tmp_path, monkeypatch):
    _stub_fetch_writing(monkeypatch, changed=("phq01",))
    catalog = _add_entry(tmp_path, "phq01")
    monkeypatch.setattr(vlmd_ndar, "convert_workbook", lambda *a, **k: 0)

    result = vlmd_ndar_lookup.fetch_and_convert(
        ["phq01"], "", "7", "Study", str(tmp_path / "out"), catalog=catalog
    )

    assert result["catalog"]["phq01"]["status"] == "catalog_stale"
    assert result["catalog"]["phq01"]["needs_approval"] is True
    assert not (tmp_path / "out" / "vlmd").exists()


def test_an_unreviewed_entry_is_used_and_flagged(tmp_path, monkeypatch):
    _stub_fetch_writing(monkeypatch)
    catalog = _add_entry(tmp_path, "phq01", reviewed=False)
    monkeypatch.setattr(vlmd_ndar, "convert_workbook", lambda *a, **k: 1 / 0)

    result = vlmd_ndar_lookup.fetch_and_convert(
        ["phq01"], "", "7", "Study", str(tmp_path / "out"), catalog=catalog
    )

    assert result["converted"] == ["phq01"]
    assert result["catalog"]["phq01"]["status"] == "catalog_unreviewed"
    assert result["catalog"]["phq01"]["needs_approval"] is True


def test_use_catalog_false_converts_everything(tmp_path, monkeypatch):
    _stub_fetch_writing(monkeypatch)
    catalog = _add_entry(tmp_path, "phq01")
    calls = []
    monkeypatch.setattr(vlmd_ndar, "convert_workbook", lambda *a, **k: calls.append(a) or 0)

    result = vlmd_ndar_lookup.fetch_and_convert(
        ["phq01"], "", "7", "Study", str(tmp_path / "out"), use_catalog=False, catalog=catalog
    )

    assert len(calls) == 1
    assert result["catalog"]["phq01"]["status"] == "new"
    assert result["catalog"]["phq01"]["needs_approval"] is True

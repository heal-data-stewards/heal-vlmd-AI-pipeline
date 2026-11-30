"""Unit tests for vlmd_ndar_lookup: fetching NDA structures and converting them in a batch.

Put tests here for the code around the network and the conversion, with
vlmd_ndar_lookup.fetch_structures and vlmd_ndar.convert_workbook replaced by stubs. Tests never
touch the network or call an LLM.
"""

import vlmd_ndar
import vlmd_ndar_lookup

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

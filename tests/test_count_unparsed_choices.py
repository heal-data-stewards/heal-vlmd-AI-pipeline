"""Tests for scripts/count_unparsed_choices.py, the count of flagged fields in published
dictionaries, run on small dictionaries written to a temp dir. What the check flags is
tested in test_convert.py; put tests here only for how the script finds and reads files.
"""

import json

from scripts.count_unparsed_choices import main


def test_counts_both_layouts_and_only_fields_with_an_enum(tmp_path, capsys):
    one_value = {"name": "a", "constraints": {"enum": ["0;1;2;3"]}}
    split = {"name": "b", "constraints": {"enum": ["0", "1"]}}
    no_enum = {"name": "c", "type": "string"}
    (tmp_path / "new.vlmd.json").write_text(json.dumps({"fields": [one_value, no_enum]}))
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "old.vlmd.json").write_text(json.dumps({"data_dictionary": [split]}))

    assert main([str(tmp_path), "--show", "5"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "2 files, 2 fields with an enum, 1 flagged"
    assert out[1].split() == ["new.vlmd.json", "a:", '["0;1;2;3"]']


def test_a_directory_without_dictionaries_is_an_error(tmp_path):
    assert main([str(tmp_path)]) == 1

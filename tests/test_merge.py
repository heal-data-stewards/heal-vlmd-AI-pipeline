"""Unit tests for vlmd_merge: applying LLM fixes to the converted fields.

Put tests here for merge_fixes() and the steps that shape the final output
(normalize_fields, fields_to_csv_rows, output_stem), called directly on small inline
field lists. A test that needs the output files written to disk belongs in
test_examples.py.
"""

import pytest

from vlmd_merge import merge_fixes, output_stem

# --- Merging fixes onto fields ---
# merge_fixes() on small inline field lists.


def test_merge_fixes_updates_only_the_keys_in_the_fix():
    fields = [
        {"name": "a", "description": "old", "section": "Demographics"},
        {"name": "b", "description": "untouched"},
    ]
    merged = merge_fixes(fields, [{"name": "a", "description": "new"}])
    assert merged == [
        {"name": "a", "description": "new", "section": "Demographics"},
        {"name": "b", "description": "untouched"},
    ]


def test_merge_fixes_ignores_unknown_or_unnamed_fixes():
    fields = [{"name": "a", "description": "old"}]
    merged = merge_fixes(fields, [{"name": "zzz", "description": "x"}, {"description": "y"}])
    assert merged == [{"name": "a", "description": "old"}]


def test_merge_fixes_drops_labels_of_an_enum_the_fix_replaced():
    fields = [
        {
            "name": "a",
            "constraints": {"enum": ["Never"]},
            "enumLabels": {"Never": "Former, Current"},
        }
    ]
    merged = merge_fixes(
        fields, [{"name": "a", "constraints": {"enum": ["Never", "Former", "Current"]}}]
    )
    assert merged == [{"name": "a", "constraints": {"enum": ["Never", "Former", "Current"]}}]


def test_merge_fixes_keeps_labels_when_the_enum_is_unchanged():
    fields = [
        {
            "name": "a",
            "constraints": {"enum": ["1", "2"]},
            "enumLabels": {"1": "Yes", "2": "No"},
        }
    ]
    merged = merge_fixes(fields, [{"name": "a", "constraints": {"enum": ["1", "2"]}}])
    assert merged[0]["enumLabels"] == {"1": "Yes", "2": "No"}


def test_merge_fixes_keeps_the_labels_of_codes_a_person_kept():
    # vlmd_review sends only the keys a person changed, here one code added to the enum.
    fields = [
        {
            "name": "a",
            "constraints": {"enum": ["1", "2"]},
            "enumLabels": {"1": "Yes", "2": "No"},
        }
    ]
    merged = merge_fixes(fields, [{"name": "a", "constraints": {"enum": ["1", "2", "9"]}}])
    assert merged[0]["enumLabels"] == {"1": "Yes", "2": "No"}


def test_merge_fixes_drops_the_label_of_a_code_no_longer_in_the_enum():
    fields = [
        {
            "name": "a",
            "constraints": {"enum": ["1", "2", "9"]},
            "enumLabels": {"1": "Yes", "2": "No", "9": "Unknown"},
        }
    ]
    merged = merge_fixes(fields, [{"name": "a", "constraints": {"enum": ["1", "2"]}}])
    assert merged[0]["enumLabels"] == {"1": "Yes", "2": "No"}


# --- The output filename ---
# output_stem() is what merge() writes and what merge_vlmd reports, so the two cannot disagree.


@pytest.mark.parametrize(
    ("study_label", "file_stem", "expected"),
    [
        ("My Study", None, "123_My_Study"),
        # An empty label falls back to the default, as the CLI's --study-label does.
        ("", None, "123_DataDictionary"),
        ("My Study", "custom_name", "custom_name"),
        ("", "custom_name", "custom_name"),
    ],
)
def test_output_stem(study_label, file_stem, expected):
    assert output_stem("123", study_label, file_stem) == expected

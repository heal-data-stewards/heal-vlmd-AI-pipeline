"""Unit tests for vlmd_convert: turning input rows into VLMD fields.

Put tests here for the converter's functions called directly with small
inline inputs: parse_levels(), column resolution (resolve_column_spec,
resolve_all_columns), row_to_vlmd_field(), encoding cleanup
(clean_field_encoding), HTML cleanup (strip_html, clean_field_html) and the lint
flags (flag_field). A test that needs a
whole input file and runs the pipeline belongs in test_examples.py.
"""

import pytest

from vlmd_convert import (
    clean_field_html,
    flag_field,
    is_placeholder_description,
    parse_levels,
    strip_html,
)

JSON_ARRAY = {"format": "json_array", "value_key": "value", "label_key": "label"}
PIPE = {"format": "pipe_separated", "pair_separator": ",", "choice_separator": "|"}

# --- Parsing each levels.format ---
# parse_levels() with each `levels.format` value a format YAML can name. A new
# value in vlmd_convert needs a test here.


def test_json_array():
    raw = '[{"label": "Male", "value": "1"}, {"label": "Female", "value": "2"}]'
    assert parse_levels(raw, JSON_ARRAY) == (["1", "2"], {"1": "Male", "2": "Female"})


def test_pipe_separated():
    assert parse_levels("1, Yes | 0, No", PIPE) == (["1", "0"], {"1": "Yes", "0": "No"})


def test_comma_separated():
    assert parse_levels("red, green, blue", {"format": "comma_separated"}) == (
        ["red", "green", "blue"],
        {"red": "red", "green": "green", "blue": "blue"},
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('[{"label": "Yes", "value": "1"}]', (["1"], {"1": "Yes"})),
        ("1, Yes | 0, No", (["1", "0"], {"1": "Yes", "0": "No"})),
    ],
)
def test_auto_detect(raw, expected):
    assert parse_levels(raw, {"format": "auto_detect"}) == expected


# --- Input with no levels ---
# Blank cells, pandas' "nan", and a missing or unknown levels spec all give no
# levels rather than an error.


@pytest.mark.parametrize("raw", ["", "nan", "NaN", "  "])
def test_blank_input_has_no_levels(raw):
    assert parse_levels(raw, JSON_ARRAY) == ([], {})


def test_no_spec_or_unknown_format_has_no_levels():
    assert parse_levels("1, Yes", None) == ([], {})
    assert parse_levels("1, Yes", {"format": "not-a-format"}) == ([], {})


# --- HTML in descriptions ---
# strip_html() keeps the visible text word for word and only removes markup, so
# nothing here may add, drop or reorder words.


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<b>Welcome</b> to the study.<br>Please answer.", "Welcome to the study. Please answer."),
        # inline tags vanish without leaving a gap inside a word
        (
            "Pain in the <strong>back</strong>, not the <i>ne</i>ck",
            "Pain in the back, not the neck",
        ),
        # link text is kept, the URL is not
        ('See <a href="https://example.org/x" target=_blank"> the guide</a>.', "See the guide."),
        # block tags separate words; whitespace and non-breaking spaces collapse
        ("<p>First</p><p>\xa0</p>\n<p>Second  line</p>", "First Second line"),
        ("<h3>Name: [name]<br />Date: [dob]</h3>", "Name: [name] Date: [dob]"),
        ("<ul><li>one</li><li>two</li></ul>", "one two"),
        ("Fish &amp; chips&nbsp;&lt;5 &euro; &#8364; &#x20AC;", "Fish & chips <5 € € €"),
        ("a<!-- hidden -->b <script>alert(1)</script>c", "a b c"),
        ("<div></div>", ""),
    ],
)
def test_strip_html(raw, expected):
    assert strip_html(raw) == expected


@pytest.mark.parametrize(
    "plain",
    [
        "Weight in kg",
        "Line one\nline two  with  spacing",  # plain text keeps its whitespace
        "Q&A session",
        "R&D budget &param",  # an entity needs its ';'
        "Value <5 mg and >10 mg",
        "Enter <name> here",  # not an HTML element
        "if a < b and b > c",
        "",
    ],
)
def test_strip_html_leaves_plain_text_untouched(plain):
    assert strip_html(plain) == plain


def test_strip_html_does_not_turn_escaped_tags_into_nothing():
    assert strip_html("Use &lt;b&gt; for bold") == "Use <b> for bold"


def test_clean_field_html_logs_what_it_changed():
    field = {"name": "intro", "description": "<b>Hi</b> there"}
    fixes = clean_field_html(field)
    assert field["description"] == "Hi there"
    assert fixes == [
        {"field": "intro", "key": "description", "before": "<b>Hi</b> there", "after": "Hi there"}
    ]


def test_clean_field_html_ignores_plain_and_missing_descriptions():
    for field in (
        {"name": "a", "description": "plain"},
        {"name": "b"},
        {"name": "c", "description": ""},
    ):
        before = dict(field)
        assert clean_field_html(field) == []
        assert field == before


# --- Placeholder descriptions ---
# is_placeholder_description() and flag_field(): a placeholder is flagged
# `description_too_short` whatever its length. The whole description has to be the
# placeholder, so a real sentence that starts like one is not flagged.


@pytest.mark.parametrize(
    "desc",
    [
        "TBD",
        "N/A.",
        "(TBD)",
        "see protocol",
        "See Protocol.",
        "See the study protocol",
        "see  data dictionary",
        "Refer to codebook for details",
        "please see attached",
        "see below",
        "to be added",
        "To be determined",
        "to be filled in later",
        "To be completed.",
        "coming soon",
        "Description TBD",
        "not yet available",
        "tba",
    ],
)
def test_placeholder_phrasings_are_detected(desc):
    assert is_placeholder_description(desc)
    assert "description_too_short" in flag_field({"description": desc, "type": "string"})


@pytest.mark.parametrize(
    "desc",
    [
        "Date of visit",
        "Participant is to be added to the registry after consent",
        "To be completed by the clinician at the baseline visit",
        "See Table 3 for the scoring rules",
        "Pending surgery indicator at admission",
        "Result of the protocol deviation review",
        "Number of notes recorded per visit",
    ],
)
def test_real_descriptions_are_not_placeholders(desc):
    assert not is_placeholder_description(desc)
    assert flag_field({"description": desc, "type": "string"}) == []

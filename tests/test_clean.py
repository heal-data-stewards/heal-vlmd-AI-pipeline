"""Unit tests for vlmd_clean: the no-LLM cleanup of a dictionary's rows.

Put tests here for the three repairs (HTML, encoding, choices), for what each
must leave alone, and for clean_rows() on a small CSV written to tmp_path.
Whatever changes here, no word of a description may.
"""

import csv
import json
import re
import time

import pytest

import vlmd_clean
from vlmd_clean import clean_rows, fix_choices, strip_html
from vlmd_detect import load_all_formats

# --- Removing HTML ---


@pytest.mark.parametrize(
    "before, after",
    [
        (
            "<b>Welcome</b> to the study.<br>Please answer every question.",
            "Welcome to the study.\nPlease answer every question.",
        ),
        (
            '<div class="rich-text-field-label"><p>Any <span style="x: y;">pain</span>?</p></div>',
            "Any pain?",
        ),
        ("<ul><li>Fever</li><li>Cough</li></ul>", "Fever\nCough"),
        ("<table><tr><td>Yes</td><td>No</td></tr></table>", "Yes No"),
        ('Email <a href="mailto:a@example.org">the team</a>.', "Email the team."),
        ("<p>Unclosed paragraph", "Unclosed paragraph"),
        ("<style>p {color: red}</style><p>Age</p><!-- note -->", "Age"),
        ("Pain&nbsp;&amp; fatigue", "Pain & fatigue"),
        ("10<sup>6</sup> cells per m<sup>2</sup>", "10^6 cells per m2"),
        ("<div> </div>", ""),
        ('See <a href="https://example.org" target=_blank"> the guide</a>.', "See the guide."),
    ],
)
def test_strip_html_removes_markup(before, after):
    assert strip_html(before) == after


@pytest.mark.parametrize(
    "text",
    [
        "Age < 18 or > 65",
        "BMI <18.5 and >30",
        "[age]<18 and [sex]>0",
        "x <= 5, y <> 6",
        "Reply <b and c> d",
        "Replace <name> and <code> here",
        "item <i> of the list",
        "Write the participant <address> here",
        "Use the <summary> score from <section> 2",
        "Enter the <title> and <header> of the form",
        "R&D and AT&T",
        "https://example.org/?a=1&lt=2",
        "Yes &#124; No",
        "Plain text\n\nwith blank lines",
    ],
)
def test_strip_html_leaves_text_that_is_not_markup(text):
    assert strip_html(text) == text


def test_strip_html_keeps_every_word():
    before = (
        '<div><p style="margin: 0in;"><strong>Study Title: </strong>iHOPE (improving Health)</p>'
        "<p>Who are we?</p><p>We are <i>clinical</i> researchers.</p></div>"
    )
    assert strip_html(before).split() == re.sub(r"<[^>]+>", " ", before).split()


@pytest.mark.parametrize(
    "text",
    ["<a " + "a=b" * 5000 + " !", "<p " + "a=b' " * 3000 + "!", "<!--" * 20000],
    ids=["glued-attributes", "stray-quotes", "unclosed-comments"],
)
def test_strip_html_does_not_hang_on_a_malformed_tag(text):
    # An earlier attribute pattern was exponential on the first of these.
    started = time.monotonic()
    strip_html(text)
    assert time.monotonic() - started < 5


# --- Fixing the punctuation of a choices cell ---


@pytest.mark.parametrize(
    "before, after",
    [
        ("1: Male | 2: Female", "1, Male | 2, Female"),
        ("0=No|1=Yes", "0, No | 1, Yes"),
        ("1, Yes\n2, No", "1, Yes | 2, No"),
        ("1=Yes; 2=No", "1, Yes | 2, No"),
        ("1, Yes | 2, No | 1, Yes", "1, Yes | 2, No"),
        ("Yes | No | Yes", "Yes | No"),
    ],
)
def test_fix_choices_rewrites_a_list_the_converter_cannot_read(before, after):
    assert fix_choices(before) == after


def test_fix_choices_uses_the_formats_own_separators():
    assert fix_choices("1, Male\n2, Female", "=", ";") == "1=Male; 2=Female"
    assert fix_choices("1=Male; 2=Female", "=", ";") == "1=Male; 2=Female"


@pytest.mark.parametrize(
    "raw",
    [
        "1, Yes | 2, No",
        "1,Yes|2,No|",
        "1, Yes; sometimes | 2, No",
        "1, Yes | 1, No",
        "1:00 | 2:00",
        "1,000; 2,000",
        "Time: morning | Time: night",
        "if([nrs]>=4,1,0)",
        "No pain |  | Worst pain imaginable",
        '[{"value":"1","label":"Yes"}]',
        "1=Yes",
        "",
    ],
)
def test_fix_choices_leaves_anything_else_alone(raw):
    assert fix_choices(raw) == raw


# --- Cleaning a file ---

HEADER = [
    "Variable / Field Name",
    "Form Name",
    "Field Type",
    "Field Label",
    "Choices, Calculations, OR Slider Labels",
    "Branching Logic (Show field only if...)",
]


def _write(path, rows, encoding="utf-8"):
    with open(path, "w", encoding=encoding, newline="") as fh:
        csv.writer(fh).writerows(rows)
    return path


def _read(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


def test_clean_rows_reports_each_change_and_keeps_the_columns(tmp_path):
    source = _write(
        tmp_path / "in.csv",
        [
            HEADER,
            ["intro", "f", "descriptive", "<b>Welcome</b>", "", ""],
            [],
            ["sex", "f", "radio", "Sex at birth", "1: Male | 2: Female", "[age]<18 and [x]>0"],
            ["cafe", "f", "text", "CafÃ© visits", "", ""],
            ["pain", "f", "slider", "Pain", "1: low | 2: high", ""],
        ],
    )
    result = clean_rows(str(source), str(tmp_path / "out.csv"), str(tmp_path / "changes.json"))

    assert result["counts"] == {"html": 1, "encoding": 1, "enum": 1}
    assert [(c["row"], c["field_name"], c["kind"]) for c in result["changes"]] == [
        (1, "intro", "html"),
        (2, "sex", "enum"),
        (3, "cafe", "encoding"),
    ]
    assert result["changes"][0] == {
        "row": 1,
        "field_name": "intro",
        "column": "Field Label",
        "kind": "html",
        "before": "<b>Welcome</b>",
        "after": "Welcome",
    }
    cleaned = _read(tmp_path / "out.csv")
    assert cleaned[0] == HEADER
    assert cleaned[3][4] == "1, Male | 2, Female"
    assert cleaned[3][5] == "[age]<18 and [x]>0"
    assert cleaned[4][3] == "Café visits"
    # A slider's labels live in the choices column and aren't choices.
    assert cleaned[5][4] == "1: low | 2: high"
    assert json.loads((tmp_path / "changes.json").read_text("utf-8")) == result["changes"]


def test_clean_rows_never_touches_the_variable_name(tmp_path):
    source = _write(tmp_path / "in.csv", [["name", "description"], ["<b>x</b>", "<b>y</b>"]])
    clean_rows(str(source), str(tmp_path / "out.csv"))
    assert _read(tmp_path / "out.csv")[1] == ["<b>x</b>", "y"]


def test_clean_rows_leaves_the_name_column_it_is_given(tmp_path):
    source = _write(tmp_path / "in.csv", [["Item", "Wording"], ["CafÃ©_score", "<b>x</b>"]])
    clean_rows(str(source), str(tmp_path / "out.csv"), column_overrides={"name": "Item"})
    assert _read(tmp_path / "out.csv")[1] == ["CafÃ©_score", "x"]


def test_clean_rows_refuses_a_file_whose_name_column_it_cannot_find(tmp_path):
    # Cleaning every column would repair the names too, and they are kept verbatim
    # until #178 decides whether a garbled name may be repaired.
    source = _write(tmp_path / "in.csv", [["Item", "Wording"], ["CafÃ©_score", "<b>x</b>"]])
    with pytest.raises(ValueError, match="variable names"):
        clean_rows(str(source), str(tmp_path / "out.csv"))
    assert not (tmp_path / "out.csv").exists()


def test_clean_rows_reads_the_columns_of_the_format_it_is_given(tmp_path):
    # Detection would pick REDCap from this header; the format given wins.
    fmt = tmp_path / "study.yaml"
    fmt.write_text(
        "format_name: study\nname_column: Field Label\n"
        "levels: {format: pipe_separated, source_column: Field Note}\n",
        encoding="utf-8",
    )
    source = _write(
        tmp_path / "in.csv",
        [
            [*HEADER, "Field Note"],
            ["CafÃ©", "f", "radio", "CafÃ©", "1: a | 2: b", "", "1: a | 2: b"],
        ],
    )
    clean_rows(str(source), str(tmp_path / "out.csv"), format_yaml=str(fmt))
    row = _read(tmp_path / "out.csv")[1]
    assert row[0] == "Café"  # no longer the name column
    assert row[3] == "CafÃ©"  # the name column now
    assert row[4] == "1: a | 2: b"  # not this format's choices column
    assert row[6] == "1, a | 2, b"


def test_clean_rows_keeps_odd_headers_as_they_are(tmp_path):
    # pandas would rename the repeated and the empty header on the way through.
    source = _write(tmp_path / "in.csv", [["name", "note", "note", ""], ["a", "1", "2", "3"]])
    clean_rows(str(source), str(tmp_path / "out.csv"))
    assert _read(tmp_path / "out.csv") == [["name", "note", "note", ""], ["a", "1", "2", "3"]]


def test_clean_rows_cleans_inside_a_json_cell_without_breaking_it(tmp_path):
    levels = json.dumps([{"value": "1", "label": "the “best”"}], ensure_ascii=False)
    source = _write(tmp_path / "in.csv", [["name", "levels"], ["a", levels]])
    clean_rows(str(source), str(tmp_path / "out.csv"))
    assert json.loads(_read(tmp_path / "out.csv")[1][1]) == [{"value": "1", "label": 'the "best"'}]


def test_clean_rows_reads_a_file_that_is_not_utf8(tmp_path):
    source = _write(tmp_path / "in.csv", [["name", "description"], ["a", "Café “x”"]], "cp1252")
    clean_rows(str(source), str(tmp_path / "out.csv"))
    assert _read(tmp_path / "out.csv")[1] == ["a", 'Café "x"']


@pytest.mark.parametrize("name", ["in.xlsx", "in.pdf", "in.dta", "in.tsv"])
def test_clean_rows_refuses_a_file_that_is_not_a_csv(tmp_path, name):
    (tmp_path / name).write_bytes(b"x")
    with pytest.raises(ValueError, match="comma-separated"):
        clean_rows(str(tmp_path / name), str(tmp_path / "out.csv"))


def test_clean_rows_will_not_overwrite_its_input(tmp_path):
    source = _write(tmp_path / "in.csv", [["name"], ["a"]])
    with pytest.raises(ValueError, match="different file"):
        clean_rows(str(source), str(source))


def test_clean_rows_picks_the_format_detection_would(tmp_path, monkeypatch):
    # "decoy" scores 3/5 = 0.6 over its 0.3 threshold, but from supporting columns alone, so
    # detection rejects it; "real" scores 2/4 = 0.5 and qualifies. Its choices column is cleaned.
    def spec(name, choices, strong, supporting, threshold):
        return {
            "format_name": name,
            "name_column": "name",
            "levels": {"format": "pipe_separated", "source_column": choices},
            "detection": {
                "signature_columns": {"strong": strong, "supporting": supporting},
                "confidence_threshold": threshold,
            },
        }

    specs = {
        "decoy": spec("decoy", "notes", ["absent"], ["name", "notes", "opts"], 0.3),
        "real": spec("real", "opts", ["opts", "x1"], [], 0.4),
        "generic-csv": load_all_formats()["generic-csv"],
    }
    monkeypatch.setattr(vlmd_clean, "load_all_formats", lambda: specs)
    source = _write(
        tmp_path / "in.csv", [["name", "notes", "opts"], ["a", "1: x | 2: y", "1: x | 2: y"]]
    )
    clean_rows(str(source), str(tmp_path / "out.csv"))
    assert _read(tmp_path / "out.csv")[1] == ["a", "1: x | 2: y", "1, x | 2, y"]

"""Unit tests for vlmd_define_xml: reading a CDISC Define-XML file's variables to a CSV.

Put tests here for what read() takes out of a Define-XML file (which elements are variables,
how a code list becomes the `choices` text, what a file that isn't Define-XML does) and for
the CSV extract() writes. Build each file inline in tmp_path, so a test shows the layout it
depends on; a regression fixture from a real file belongs in tests/suite. The MCP tool's own
behaviour (paths, the shape of its result) is in test_mcp_server.py.
"""

import csv
import json

import pytest

import run_pipeline
import vlmd_convert
from vlmd_define_xml import DefineXmlError, extract, read

ODM13 = "http://www.cdisc.org/ns/odm/v1.3"
ODM12 = "http://www.cdisc.org/ns/odm/v1.2"


def _define(body, ns=ODM13):
    """A minimal Define-XML document around body (ItemGroupDefs, ItemDefs, CodeLists)."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<ODM xmlns="{ns}" xmlns:def="http://www.cdisc.org/ns/def/v2.1" ODMVersion="1.3.2">'
        '<Study OID="S"><MetaDataVersion OID="M" Name="Data definitions" def:DefineVersion="2.1.0">'
        f"{body}"
        "</MetaDataVersion></Study></ODM>"
    )


def _file(tmp_path, xml, name="define.xml"):
    path = tmp_path / name
    path.write_text(xml, encoding="utf-8")
    return str(path)


def _item(oid, name, label, data_type="text", codelist=None):
    ref = f'<CodeListRef CodeListOID="{codelist}"/>' if codelist else ""
    desc = (
        f'<Description><TranslatedText xml:lang="en">{label}</TranslatedText></Description>'
        if label
        else ""
    )
    return f'<ItemDef OID="{oid}" Name="{name}" DataType="{data_type}" Length="8">{desc}{ref}</ItemDef>'


def _dataset(name, *oids):
    refs = "".join(
        f'<ItemRef ItemOID="{o}" OrderNumber="{i}" Mandatory="Yes"/>' for i, o in enumerate(oids, 1)
    )
    return f'<ItemGroupDef OID="IG.{name}" Name="{name}" Repeating="No">{refs}</ItemGroupDef>'


# --- Which elements are variables ---
# A variable is an ItemRef inside an ItemGroupDef (a dataset). ItemRefs inside a
# ValueListDef are value-level metadata, not variables.


def test_each_dataset_variable_is_a_row_with_its_dataset_as_section(tmp_path):
    xml = _define(
        _dataset("DM", "IT.STUDYID", "IT.AGE")
        + _dataset("EX", "IT.STUDYID")
        + _item("IT.STUDYID", "STUDYID", "Study Identifier")
        + _item("IT.AGE", "AGE", "Age", "integer")
    )
    rows, counts = read(_file(tmp_path, xml))
    assert [(r["section"], r["name"], r["description"], r["type"]) for r in rows] == [
        ("DM", "STUDYID", "Study Identifier", "text"),
        ("DM", "AGE", "Age", "integer"),
        ("EX", "STUDYID", "Study Identifier", "text"),  # a variable in two datasets has two rows
    ]
    assert counts == {"datasets": 2, "variables": 3, "value_level_items_not_read": 0}


def test_value_level_items_are_counted_but_not_read_as_variables(tmp_path):
    value_list = (
        '<def:ValueListDef OID="VL.QSORRES">'
        '<ItemRef ItemOID="IT.Q1" OrderNumber="1"/><ItemRef ItemOID="IT.Q2" OrderNumber="2"/>'
        "</def:ValueListDef>"
    )
    xml = _define(
        _dataset("QS", "IT.QSORRES")
        + value_list
        + _item("IT.QSORRES", "QSORRES", "Result")
        + _item("IT.Q1", "Q1", "Question one")
        + _item("IT.Q2", "Q2", "Question two")
    )
    rows, counts = read(_file(tmp_path, xml))
    assert [r["name"] for r in rows] == ["QSORRES"]
    assert counts["value_level_items_not_read"] == 2


def test_a_variable_with_no_description_gets_an_empty_one_not_its_name(tmp_path):
    # Making one up would hide the gap from the lint that flags it for a person.
    xml = _define(_dataset("DM", "IT.X") + _item("IT.X", "X", ""))
    rows, _ = read(_file(tmp_path, xml))
    assert rows[0]["description"] == ""


def test_an_itemref_to_a_missing_itemdef_is_skipped(tmp_path):
    xml = _define(_dataset("DM", "IT.A", "IT.GONE") + _item("IT.A", "A", "Kept"))
    rows, _ = read(_file(tmp_path, xml))
    assert [r["name"] for r in rows] == ["A"]


def test_define_xml_1_0_uses_odm_1_2_and_is_read_too(tmp_path):
    xml = _define(_dataset("DM", "IT.A") + _item("IT.A", "A", "Kept"), ns=ODM12)
    rows, _ = read(_file(tmp_path, xml))
    assert [r["name"] for r in rows] == ["A"]


@pytest.mark.parametrize(
    ("define_type", "expected"),
    [
        ("text", "text"),
        ("integer", "integer"),
        ("float", "float"),
        ("date", "date"),
        ("datetime", "datetime"),
        ("partialDate", "text"),  # not a date a person could parse as one
        ("durationDatetime", "text"),
        ("somethingNew", "text"),
    ],
)
def test_data_types_become_types_generic_csv_knows(tmp_path, define_type, expected):
    xml = _define(_dataset("DM", "IT.A") + _item("IT.A", "A", "Kept", define_type))
    rows, _ = read(_file(tmp_path, xml))
    assert rows[0]["type"] == expected


# --- Code lists become choices ---
# `choices` is read by generic-csv's levels parser (auto_detect), so what read() writes is
# checked by running it through vlmd_convert.parse_levels, not only by comparing text.


def _choices_of(tmp_path, codelist_body):
    xml = _define(
        _dataset("DM", "IT.A")
        + _item("IT.A", "A", "Kept", codelist="CL.A")
        + f'<CodeList OID="CL.A" Name="A" DataType="text">{codelist_body}</CodeList>'
    )
    rows, _ = read(_file(tmp_path, xml))
    return rows[0]["choices"]


def _coded(code, decode):
    return f'<CodeListItem CodedValue="{code}"><Decode><TranslatedText>{decode}</TranslatedText></Decode></CodeListItem>'


def test_a_code_list_with_decodes_gives_code_and_label_pairs(tmp_path):
    choices = _choices_of(tmp_path, _coded("1", "Male") + _coded("2", "Female"))
    assert choices == "1, Male | 2, Female"
    assert vlmd_convert.parse_levels(choices, {"format": "auto_detect"}) == (
        ["1", "2"],
        {"1": "Male", "2": "Female"},
    )


def test_a_code_list_of_bare_values_gives_those_values(tmp_path):
    choices = _choices_of(
        tmp_path, '<EnumeratedItem CodedValue="BASELINE"/><EnumeratedItem CodedValue="WEEK 1"/>'
    )
    assert choices == "BASELINE | WEEK 1"
    values, labels = vlmd_convert.parse_levels(choices, {"format": "auto_detect"})
    assert values == ["BASELINE", "WEEK 1"]
    assert labels == {"BASELINE": "BASELINE", "WEEK 1": "WEEK 1"}


def test_text_that_the_choice_syntax_could_not_hold_is_written_as_json(tmp_path):
    # A comma in a code, or a "|" in a code or label, would split the pair wrongly.
    choices = _choices_of(tmp_path, _coded("A,B", "Both") + _coded("C", "Either | or"))
    assert json.loads(choices) == [
        {"value": "A,B", "label": "Both"},
        {"value": "C", "label": "Either | or"},
    ]
    assert vlmd_convert.parse_levels(choices, {"format": "auto_detect"}) == (
        ["A,B", "C"],
        {"A,B": "Both", "C": "Either | or"},
    )


def test_a_code_list_with_no_items_gives_no_choices(tmp_path):
    # An external dictionary (MedDRA, say) is named in the file but its terms are not in it.
    assert _choices_of(tmp_path, '<ExternalCodeList Dictionary="MedDRA" Version="26.0"/>') == ""


# --- Files that aren't Define-XML ---


def test_xml_that_is_not_odm_is_refused_with_its_root_element(tmp_path):
    with pytest.raises(DefineXmlError, match="isn't CDISC ODM"):
        read(_file(tmp_path, '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"/>'))


def test_odm_with_no_datasets_is_refused(tmp_path):
    with pytest.raises(DefineXmlError, match="no datasets with variables"):
        read(_file(tmp_path, _define("")))


def test_text_that_is_not_xml_is_refused(tmp_path):
    with pytest.raises(DefineXmlError, match="well-formed"):
        read(_file(tmp_path, "name,description\nage,Age\n"))


@pytest.mark.parametrize(
    "prolog",
    [
        '<!DOCTYPE ODM [<!ENTITY a "aaaa">]>',
        '<!DOCTYPE ODM SYSTEM "http://example.org/odm.dtd">',
    ],
    ids=["entity", "external-dtd"],
)
def test_a_file_with_a_dtd_is_refused_before_it_is_parsed(tmp_path, prolog):
    xml = _define(_dataset("DM", "IT.A") + _item("IT.A", "A", "&a;"))
    xml = xml.replace("<ODM ", prolog + "<ODM ", 1)
    with pytest.raises(DefineXmlError, match="document type or entities"):
        read(_file(tmp_path, xml))


def test_a_utf16_file_with_a_dtd_is_refused_too(tmp_path):
    xml = _define(_dataset("DM", "IT.A") + _item("IT.A", "A", "x")).replace(
        "<ODM ", '<!DOCTYPE ODM [<!ENTITY a "aaaa">]><ODM ', 1
    )
    path = tmp_path / "u16.xml"
    path.write_bytes(xml.replace("UTF-8", "UTF-16").encode("utf-16"))
    with pytest.raises(DefineXmlError, match="document type or entities"):
        read(str(path))


# --- The CSV ---


def test_extract_writes_generic_csv_columns_and_reports_what_it_skipped(tmp_path, capsys):
    xml = _define(_dataset("DM", "IT.A") + _item("IT.A", "A", "Kept"))
    out = tmp_path / "out" / "variables.csv"
    assert extract(_file(tmp_path, xml), str(out)) == 0
    with open(out, newline="", encoding="utf-8") as fh:
        assert list(csv.DictReader(fh)) == [
            {"name": "A", "description": "Kept", "section": "DM", "type": "text", "choices": ""}
        ]
    assert "1 variables in 1 datasets" in capsys.readouterr().out


def test_extract_returns_1_and_writes_nothing_for_a_file_it_cannot_read(tmp_path, capsys):
    out = tmp_path / "variables.csv"
    assert extract(_file(tmp_path, "not xml"), str(out)) == 1
    assert not out.exists()
    assert "ERROR:" in capsys.readouterr().err


def test_extract_returns_1_for_a_missing_file(tmp_path):
    assert extract(str(tmp_path / "gone.xml"), str(tmp_path / "out.csv")) == 1


# --- Through the whole pipeline ---
# run_pipeline.run() on an .xml input, offline, as the generic-csv format.


def test_an_xml_input_converts_and_validates_with_its_choices_and_sections(tmp_path):
    xml = _define(
        _dataset("DM", "IT.SEX", "IT.AGE")
        + _dataset("EX", "IT.AGE")
        + _item("IT.SEX", "SEX", "Sex of the participant", codelist="CL.SEX")
        + _item("IT.AGE", "AGE", "Age of the participant in years", "integer")
        + f'<CodeList OID="CL.SEX" Name="Sex" DataType="text">{_coded("M", "Male")}{_coded("F", "Female")}</CodeList>'
    )
    path = tmp_path / "study_define.xml"
    path.write_text(xml, encoding="utf-8")
    output_dir = tmp_path / "output"
    rc = run_pipeline.run(
        input_file=str(path),
        format_yaml=None,
        appl_id="1",
        hdp_id="",
        title="Define-XML test",
        study_label="Define",
        skip_llm=True,
        no_detect=False,
        output_dir=output_dir,
    )
    assert rc == 0
    doc = json.loads(
        (output_dir / "vlmd" / "study_define" / "study_define.vlmd.json").read_text(
            encoding="utf-8"
        )
    )
    fields = {(f["section"], f["name"]): f for f in doc["fields"]}
    assert set(fields) == {("DM", "SEX"), ("DM", "AGE"), ("EX", "AGE")}
    assert fields[("DM", "SEX")]["enumLabels"] == {"M": "Male", "F": "Female"}
    assert fields[("DM", "SEX")]["constraints"]["enum"] == ["M", "F"]
    assert fields[("DM", "AGE")]["type"] == "integer"


def test_xml_that_is_not_define_xml_stops_the_pipeline_with_a_nonzero_code(tmp_path):
    path = tmp_path / "other.xml"
    path.write_text('<?xml version="1.0"?><note>hello</note>', encoding="utf-8")
    rc = run_pipeline.run(
        input_file=str(path),
        format_yaml=None,
        appl_id="1",
        hdp_id="",
        title="x",
        study_label="x",
        skip_llm=True,
        no_detect=False,
        output_dir=tmp_path / "output",
    )
    assert rc != 0

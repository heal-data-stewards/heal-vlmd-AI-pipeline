"""Read the variables of a CDISC Define-XML file into a CSV, without an LLM.

Define-XML (CDISC ODM, as written by tools such as Pinnacle 21) describes a study's
datasets: each ItemGroupDef is a dataset, its ItemRef children are the dataset's
variables, each ItemRef points at an ItemDef (name, label, data type), and an ItemDef
may point at a CodeList (the allowed values, with their decoded labels).

The CSV has one row per variable, in the columns of formats/generic-csv.yaml (name,
description, section, type, choices), so conversion needs no format of its own and
format detection is skipped, as it is after a PDF. `section` is the dataset's name.

Not read: value-level metadata (ValueListDef), which describes how one variable
behaves for particular values of another, such as one row of a findings dataset per
test. Those are further ItemRefs, but not further variables. A Define-XML file usually
has many more of them than variables, so read() counts them for the caller to report.
"""

import argparse
import csv
import json
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

COLUMNS = ["name", "description", "section", "type", "choices"]

# The ODM namespaces a Define-XML file can use: Define-XML 1.0 is ODM 1.2; 2.0 and 2.1 are ODM 1.3.
ODM_NAMESPACES = (
    "http://www.cdisc.org/ns/odm/v1.2",
    "http://www.cdisc.org/ns/odm/v1.3",
)

# Define-XML data type -> a type generic-csv.yaml's type_mapping knows. Everything not here
# (the partial and incomplete date forms, durations, intervals, binary, URI) is text.
TYPES = {
    "text": "text",
    "string": "text",
    "integer": "integer",
    "float": "float",
    "double": "double",
    "decimal": "decimal",
    "date": "date",
    "datetime": "datetime",
    "time": "time",
    "boolean": "boolean",
}


class DefineXmlError(ValueError):
    """The file isn't a Define-XML file this module can read; the message says why."""


def _tag(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _label(element: ET.Element, ns: str) -> str:
    """The text of an element's first Description/TranslatedText, or ''."""
    node = element.find(f"{_tag(ns, 'Description')}/{_tag(ns, 'TranslatedText')}")
    return node.text.strip() if node is not None and node.text else ""


def _choices(codelist: ET.Element, ns: str) -> str:
    """A code list as text generic-csv's levels parser reads: "code, label | code, label".

    A code list of bare values (EnumeratedItem) gives "a | b | c". When a code holds a
    comma, or a code or label holds the "|", that text can't be split back apart, so the
    list is written as a JSON array, which the parser tries first.
    """
    pairs = []
    for item in codelist.findall(_tag(ns, "CodeListItem")):
        code = item.get("CodedValue", "")
        decode = item.find(f"{_tag(ns, 'Decode')}/{_tag(ns, 'TranslatedText')}")
        label = decode.text.strip() if decode is not None and decode.text else code
        pairs.append((code, label))
    if not pairs:
        pairs = [
            (v, v)
            for v in (i.get("CodedValue", "") for i in codelist.findall(_tag(ns, "EnumeratedItem")))
        ]
    pairs = [(c, label) for c, label in pairs if c != ""]
    if not pairs:
        return ""
    if any("," in c or "|" in c or "|" in label for c, label in pairs):
        return json.dumps([{"value": c, "label": label} for c, label in pairs], ensure_ascii=False)
    if all(c == label for c, label in pairs):
        return " | ".join(c for c, _ in pairs)
    return " | ".join(f"{c}, {label}" for c, label in pairs)


def read(xml_path: str) -> tuple[list[dict], dict]:
    """The variables of a Define-XML file, as rows of COLUMNS, and a dict of counts.

    The counts are datasets, variables, and value_level_items_not_read. Raises
    DefineXmlError when the file isn't Define-XML or can't be parsed.
    """
    raw = Path(xml_path).read_bytes()

    # A Define-XML file has no use for a DTD, and entity definitions are how an XML file
    # makes a parser expand it into gigabytes. Scan for both first, in whatever encoding
    # the file is in, and refuse before ElementTree builds anything.
    def refuse(*_args):
        raise DefineXmlError(
            "This XML file declares a document type or entities, which a Define-XML file "
            "doesn't need, so it isn't read."
        )

    scanner = expat.ParserCreate()
    scanner.StartDoctypeDeclHandler = refuse
    scanner.EntityDeclHandler = refuse
    try:
        scanner.Parse(raw, True)
        root = ET.fromstring(raw)
    except (expat.ExpatError, ET.ParseError) as e:
        raise DefineXmlError(f"This file isn't well-formed XML ({e}).") from e

    ns = root.tag[1 : root.tag.index("}")] if root.tag.startswith("{") else ""
    if ns not in ODM_NAMESPACES or root.tag != _tag(ns, "ODM"):
        raise DefineXmlError(
            "This XML file isn't CDISC ODM, which Define-XML is written in: its root element "
            f"is {root.tag!r}."
        )

    codelists = {cl.get("OID", ""): cl for cl in root.iter(_tag(ns, "CodeList"))}
    items = {item.get("OID", ""): item for item in root.iter(_tag(ns, "ItemDef"))}
    datasets = list(root.iter(_tag(ns, "ItemGroupDef")))

    rows: list[dict] = []
    refs = 0
    for dataset in datasets:
        for ref in dataset.findall(_tag(ns, "ItemRef")):
            refs += 1
            item = items.get(ref.get("ItemOID", ""))
            if item is None:
                continue
            ref_to_codelist = item.find(_tag(ns, "CodeListRef"))
            codelist = (
                codelists.get(ref_to_codelist.get("CodeListOID", ""))
                if ref_to_codelist is not None
                else None
            )
            rows.append(
                {
                    "name": item.get("Name", ""),
                    "description": _label(item, ns),
                    "section": dataset.get("Name", ""),
                    "type": TYPES.get(item.get("DataType", "").lower(), "text"),
                    "choices": _choices(codelist, ns) if codelist is not None else "",
                }
            )
    if not refs:
        raise DefineXmlError(
            "This is an ODM file, but it defines no datasets with variables, so there is "
            "nothing to read as a data dictionary."
        )
    if not rows:
        raise DefineXmlError("No variable in this file points at a definition (ItemDef).")
    all_item_refs = sum(1 for _ in root.iter(_tag(ns, "ItemRef")))
    return rows, {
        "datasets": len(datasets),
        "variables": len(rows),
        "value_level_items_not_read": all_item_refs - refs,
    }


def write(rows: list[dict], output_csv: str) -> None:
    """Write rows (as read() returns them) to output_csv."""
    out = Path(output_csv)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def extract(xml_path: str, output_csv: str) -> int:
    """Write the file's variables to output_csv. Returns 0, or 1 after printing why not."""
    try:
        rows, counts = read(xml_path)
    except (DefineXmlError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    write(rows, output_csv)
    print(
        f"  Extracted CSV → {output_csv}  ({counts['variables']} variables in {counts['datasets']} datasets)",
        flush=True,
    )
    if counts["value_level_items_not_read"]:
        print(
            f"  Value-level metadata not read: {counts['value_level_items_not_read']} items",
            flush=True,
        )
    return 0


def main():
    ap = argparse.ArgumentParser(description="Convert a CDISC Define-XML file's variables to CSV.")
    ap.add_argument("--input", required=True, help="Path to the Define-XML file")
    ap.add_argument("--output", required=True, help="Path for the output CSV file")
    args = ap.parse_args()
    sys.exit(extract(args.input, args.output))


if __name__ == "__main__":
    main()

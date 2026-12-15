"""Save a confirmed column mapping as a reusable format YAML.

Used when vlmd_detect.py returns an unknown format. After the user confirms
(or corrects) the proposed mapping through conversation with Claude, this
script saves it as formats/{applid}.yaml so future files from the same study
are recognized automatically.

Usage:
    python vlmd_interview.py save \
        --applid 12345 \
        --mapping-json '{"name_column":"VarName",...}' \
        --hdp-id HDP01258 \
        --source-file "my_data_dictionary.csv" \
        --columns "VarName,QuestionText,DataType,..." \
        [--formats-dir formats]

    python vlmd_interview.py show \
        --detection-json work/vlmd_detection.json
"""

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

import yaml

FORMATS_DIR = Path(__file__).parent / "formats"

# The APPL_ID, or the HDP ID without one, becomes a file name in formats/, so it may not
# contain a path separator or start with "." ("../x" would write outside formats/, and
# rename whatever .yaml it pointed at to .bak). Anything else is allowed, rather than
# digits only: chat_pipeline falls back to the uploaded file's name, which can hold spaces
# and brackets, and some saved formats are named for something other than an APPL_ID
# (formats/VLMD_06162026.yaml, HDP01372).
SAFE_NAME = re.compile(r"[^/\\\x00.][^/\\\x00]*")

# Parts of a proposed mapping that must be objects (dicts) when present.
MAPPING_OBJECT_KEYS = ("type_mapping", "levels", "section", "enum_ordered")

# detect_format also returns a short `mapping` for review screens, keyed by property. Chat
# agents pass it here by mistake (#74), and save_format would ignore these keys, so each is
# refused unless the proposed_mapping key that replaces it is there too.
REVIEW_MAPPING_KEYS = {
    "name": "name_column",
    "description": "description_column",
    "title": "title_column",
    "type": "type_mapping",
}


def _clean_id(value: str | int | None) -> str:
    """An APPL_ID or HDP ID as stripped text, "" when there is none."""
    return "" if value is None else str(value).strip()


def format_name_for(applid: str | int | None, hdp_id: str = "") -> str:
    """Name for the saved format: the APPL_ID if given, else the HDP ID.

    Raises ValueError, with a message meant for the user, if neither is usable.
    """
    appl_id = _clean_id(applid)
    name = appl_id or _clean_id(hdp_id)
    if not name:
        raise ValueError("Give an APPL_ID or an HDP ID: the saved format is named after one.")
    if not SAFE_NAME.fullmatch(name):
        raise ValueError(
            f"{'applid' if appl_id else 'hdp_id'} {name!r} can't be used as a file name: it must "
            "not contain '/' or '\\', or start with '.'."
        )
    return name


def validate_mapping(mapping: dict) -> None:
    """Raise ValueError or TypeError, with a message meant for the user, if the mapping
    can't be saved."""
    if not isinstance(mapping, dict):
        raise TypeError(f"The mapping must be an object, not {type(mapping).__name__}.")
    ignored = [
        k for k, full in REVIEW_MAPPING_KEYS.items() if mapping.get(k) and not mapping.get(full)
    ]
    if ignored:
        raise ValueError(
            f"The mapping uses {', '.join(ignored)}, which are keys of detect_format's short "
            "`mapping`. Pass its `proposed_mapping` instead, whole and unchanged: it has "
            f"{', '.join(REVIEW_MAPPING_KEYS[k] for k in ignored)}."
        )
    if not mapping.get("name_column"):
        raise ValueError(
            "The mapping has no name_column: say which column holds the variable names."
        )
    for key in MAPPING_OBJECT_KEYS:
        value = mapping.get(key)
        if value is not None and not isinstance(value, dict):
            raise TypeError(
                f"mapping[{key!r}] must be an object (as in detect_format's proposed_mapping), "
                f"not {type(value).__name__} {value!r}."
            )


def build_format_yaml(
    applid: str | int | None,
    mapping: dict,
    hdp_id: str = "",
    source_file: str = "",
    columns: list[str] | None = None,
) -> dict:
    """Convert a proposed_mapping dict to a full format YAML structure.

    The format is named after the APPL_ID, or after the HDP ID when there is no APPL_ID.
    """
    today = date.today().isoformat()
    name = format_name_for(applid, hdp_id)
    appl_id = _clean_id(applid)
    named_for = f"APPL_ID {appl_id}" if appl_id else f"study {name}"

    # Derive signature columns for future detection from the mapped columns
    strong_cols = [
        v
        for k, v in {
            "name_column": mapping.get("name_column"),
            "description_column": mapping.get("description_column"),
        }.items()
        if v
    ]
    supporting_cols = [
        v
        for v in [
            (mapping.get("type_mapping") or {}).get("source_column"),
            (mapping.get("levels") or {}).get("source_column"),
            (mapping.get("section") or {}).get("primary_column"),
            mapping.get("minimum_column"),
            mapping.get("maximum_column"),
            mapping.get("value_labels_column"),
        ]
        if v
    ]

    doc: dict = {
        "format_name": name,
        "description": f"Custom format for {named_for}",
        "_source": {
            "appl_id": appl_id,
            "hdp_id": hdp_id or "",
            "created": today,
            "source_file": source_file or "",
            "note": "Auto-generated from interactive column mapping session",
        },
        "input_reader": mapping.get("input_reader", "csv"),
        "name_column": mapping.get("name_column"),
        "description_column": mapping.get("description_column"),
        "title_column": mapping.get("title_column"),
    }

    # type_mapping
    tm = mapping.get("type_mapping") or {}
    if tm.get("source_column"):
        doc["type_mapping"] = {
            "source_column": tm["source_column"],
            "lookup": tm.get("lookup", {}),
        }

    # enum_ordered
    eo = mapping.get("enum_ordered") or {}
    doc["enum_ordered"] = {
        "source_column": eo.get("source_column"),
        "trigger_values": eo.get("trigger_values", []),
    }

    # section
    sec = mapping.get("section") or {}
    doc["section"] = {
        "primary_column": sec.get("primary_column"),
        "fallback_column": sec.get("fallback_column"),
    }

    # levels
    lev = mapping.get("levels") or {}
    if lev.get("source_column"):
        doc["levels"] = {
            "source_column": lev["source_column"],
            "format": lev.get("format", "auto_detect"),
            "pair_separator": lev.get("pair_separator", ","),
            "choice_separator": lev.get("choice_separator", "|"),
        }

    if mapping.get("minimum_column"):
        doc["minimum_column"] = mapping["minimum_column"]
    if mapping.get("maximum_column"):
        doc["maximum_column"] = mapping["maximum_column"]
    if mapping.get("value_labels_column"):
        doc["value_labels_column"] = mapping["value_labels_column"]

    doc["related_concepts"] = mapping.get("related_concepts", [])
    doc["custom_columns"] = mapping.get("custom_columns", [])
    doc["capture_unmapped_as_custom"] = mapping.get("capture_unmapped_as_custom", True)

    doc["fixup_prompt"] = "prompts/generic_fixup_prompt.md"
    doc["system_invariants_prompt"] = "prompts/system_invariants_vlmd.md"

    doc["detection"] = {
        "signature_columns": {
            "strong": strong_cols,
            "supporting": supporting_cols,
        },
        "confidence_threshold": 0.6,
        "file_extensions": [],
        "source_study_appl_id": appl_id,
    }

    return doc


def _is_saved_study_format(path: Path) -> bool:
    """Whether `path` was written by save_format, which alone gives a format a `_source` block.

    Built-in formats (generic-csv, redcap, hbcd, ...) don't set it, so save_format won't
    replace them: an applid of "generic-csv" would otherwise swap the mapping that every
    later PDF conversion uses. A file that doesn't parse counts as built-in, so it's kept.
    """
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return False
    return isinstance(doc, dict) and "_source" in doc


def save_format(
    applid: str | int | None,
    mapping: dict,
    hdp_id: str = "",
    source_file: str = "",
    columns: list[str] | None = None,
    formats_dir: Path | None = None,
    replace_saved: bool = True,
) -> str:
    """Write formats/{name}.yaml, backing up an earlier save under the same name.

    {name} is the APPL_ID, or the HDP ID when there is no APPL_ID.

    formats_dir defaults to FORMATS_DIR as it is when called, not when this function
    was defined, so a test can point the module's FORMATS_DIR at a temporary directory.

    replace_saved=False refuses to replace even an earlier save. The MCP server passes
    it, because a saved study format may be committed and every later detection that
    picks it uses it, and a chat agent can be steered by text in an uploaded file; a
    person replaces one with `vlmd_interview.py save` or chat_pipeline instead.

    Raises ValueError or TypeError, with a message meant for the user, if the mapping
    can't be saved, if there is no ID or it isn't a plain file name, if the name is a
    built-in format's rather than one this function saved, or, with replace_saved=False,
    if its YAML already exists.
    """
    if formats_dir is None:
        formats_dir = FORMATS_DIR
    validate_mapping(mapping)
    doc = build_format_yaml(applid, mapping, hdp_id, source_file, columns)
    name = doc["format_name"]
    out_path = formats_dir / f"{name}.yaml"

    if out_path.exists():
        if not _is_saved_study_format(out_path):
            raise ValueError(
                f"{name!r} would replace {out_path.name}, a built-in format that every "
                "conversion can use; save this mapping under the study's APPL_ID instead."
            )
        if not replace_saved:
            raise ValueError(
                f"{out_path.name} already holds a saved mapping for {name!r}, and "
                "this caller may not replace it. Convert with that format if it fits; "
                "otherwise a maintainer can replace it with `python vlmd_interview.py save`."
            )
        backup = formats_dir / f"{name}.yaml.bak"
        out_path.rename(backup)
        print(f"  Existing format backed up to {backup.name}", flush=True)

    with open(out_path, "w", encoding="utf-8") as fh:
        yaml.dump(doc, fh, default_flow_style=False, allow_unicode=True, sort_keys=False, indent=2)

    print(f"  Saved format YAML → {out_path}", flush=True)
    return str(out_path)


def show_detection(detection_path: str):
    """Pretty-print detection result for the user (called by skill)."""
    from vlmd_detect import format_detection_message

    result = json.loads(Path(detection_path).read_text(encoding="utf-8"))
    print(format_detection_message(result))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")

    save_p = sub.add_parser(
        "save", help="Save a confirmed mapping as {applid}.yaml, or {hdp-id}.yaml without one"
    )
    save_p.add_argument("--applid", default="", help="APPL_ID; without it, --hdp-id names the file")
    save_p.add_argument(
        "--mapping-json", required=True, help="JSON string of the confirmed proposed_mapping dict"
    )
    save_p.add_argument("--hdp-id", default="")
    save_p.add_argument("--source-file", default="")
    save_p.add_argument(
        "--columns", default="", help="Comma-separated list of original file columns"
    )
    save_p.add_argument("--formats-dir", default=str(FORMATS_DIR))

    show_p = sub.add_parser("show", help="Display detection result")
    show_p.add_argument("--detection-json", required=True)

    args = ap.parse_args()
    if not args.command:
        ap.print_help()
        sys.exit(1)

    if args.command == "save":
        try:
            mapping = json.loads(args.mapping_json)
        except json.JSONDecodeError as e:
            print(f"ERROR: --mapping-json is not valid JSON: {e}", file=sys.stderr)
            sys.exit(1)

        cols = [c.strip() for c in args.columns.split(",")] if args.columns else None
        try:
            yaml_path = save_format(
                applid=args.applid,
                mapping=mapping,
                hdp_id=args.hdp_id,
                source_file=args.source_file,
                columns=cols,
                formats_dir=Path(args.formats_dir),
            )
        except (TypeError, ValueError) as e:
            print(f"ERROR: {e}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps({"saved_yaml": yaml_path}))

    elif args.command == "show":
        show_detection(args.detection_json)


if __name__ == "__main__":
    main()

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
        --columns-json '["VarName","QuestionText","DataType",...]' \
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

# An APPL_ID becomes a file name in formats/, so it may not contain a path separator or
# start with "." ("../x" would write outside formats/, and rename whatever .yaml it pointed
# at to .bak). Anything else is allowed, rather than digits only: chat_pipeline falls back
# to the uploaded file's name, which can hold spaces and brackets, and some saved formats
# are named for something other than an APPL_ID (formats/VLMD_06162026.yaml, HDP01372).
SAFE_APPLID = re.compile(r"[^/\\\x00.][^/\\\x00]*")


# The mapping shape build_format_yaml reads: detection's proposed_mapping
# (prompts/detect_format_prompt.md). check_mapping rejects anything else,
# because build_format_yaml would drop it without a word or crash on it.
# A new mapping key goes in four places: build_format_yaml, these lists,
# FormatMapping in mcp_server/server.py (the MCP tool's input schema) and the
# detection prompt. tests/test_interview.py checks that the lists agree with
# FormatMapping.
COLUMN_KEYS = (
    "name_column",
    "description_column",
    "title_column",
    "minimum_column",
    "maximum_column",
    "value_labels_column",
)
NESTED_KEYS = {
    "type_mapping": {"source_column": "column", "lookup": "dict"},
    "enum_ordered": {"source_column": "column", "trigger_values": "list"},
    "section": {"primary_column": "column", "fallback_column": "column"},
    "levels": {
        "source_column": "column",
        "format": "str",
        "pair_separator": "str",
        "choice_separator": "str",
    },
}
OTHER_KEYS = {
    "input_reader": "str",
    "related_concepts": "list",
    "custom_columns": "list",
    "capture_unmapped_as_custom": "bool",
}
_KINDS = {"str": str, "list": list, "dict": dict, "bool": bool}


def check_mapping(mapping: dict, columns: list[str] | None = None) -> list[str]:
    """Return every problem with `mapping`, or [] if build_format_yaml can use all of it.

    Checks for keys it doesn't know (at the top level and inside type_mapping,
    enum_ordered, section and levels), values of the wrong shape, and, when
    `columns` is given, column names the file doesn't have. Each message says
    what is expected, so an agent can correct the mapping and try again.
    """
    if not isinstance(mapping, dict):
        return [f"the mapping must be an object, not {type(mapping).__name__}"]
    problems: list[str] = []
    known = set(COLUMN_KEYS) | set(NESTED_KEYS) | set(OTHER_KEYS)
    for key in sorted(set(mapping) - known):
        problems.append(f"unknown key {key!r}; the keys are: {', '.join(sorted(known))}")

    def check_column(where: str, value) -> None:
        if value is None:
            return
        if not isinstance(value, str):
            problems.append(f"{where} must be a column name or null, not {value!r}")
        elif columns is not None and value not in columns:
            problems.append(f"{where} names {value!r}, which is not a column of the file")

    if not mapping.get("name_column"):
        problems.append("name_column is required: the column holding each variable's name")
    for key in COLUMN_KEYS:
        check_column(key, mapping.get(key))

    for key, fields in NESTED_KEYS.items():
        value = mapping.get(key)
        if value is None:
            continue
        if not isinstance(value, dict):
            shape = ", ".join(f'"{f}": ...' for f in fields)
            problems.append(f"{key} must be an object like {{{shape}}}, not {value!r}")
            continue
        for sub in sorted(set(value) - set(fields)):
            problems.append(f"unknown key {sub!r} in {key}; its keys are: {', '.join(fields)}")
        for sub, kind in fields.items():
            if kind == "column":
                check_column(f"{key}.{sub}", value.get(sub))
            elif value.get(sub) is not None and not isinstance(value[sub], _KINDS[kind]):
                problems.append(f"{key}.{sub} must be a {kind}, not {value[sub]!r}")

    for key, kind in OTHER_KEYS.items():
        value = mapping.get(key)
        if value is not None and not isinstance(value, _KINDS[kind]):
            problems.append(f"{key} must be a {kind}, not {value!r}")
    if isinstance(mapping.get("custom_columns"), list):
        for i, col in enumerate(mapping["custom_columns"]):
            check_column(f"custom_columns[{i}]", col)
    return problems


def build_format_yaml(
    applid: str,
    mapping: dict,
    hdp_id: str = "",
    source_file: str = "",
    columns: list[str] | None = None,
) -> dict:
    """Convert a proposed_mapping dict to a full format YAML structure."""
    today = date.today().isoformat()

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
        "format_name": str(applid),
        "description": f"Custom format for APPL_ID {applid}",
        "_source": {
            "appl_id": str(applid),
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
        "source_study_appl_id": str(applid),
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


def _refuse(applid: str, message: str) -> ValueError:
    """Print why save_format won't save `applid` to stderr and return the error to raise."""
    print(f"  Rejected format mapping for {applid}: {message}", file=sys.stderr, flush=True)
    return ValueError(message)


def save_format(
    applid: str,
    mapping: dict,
    hdp_id: str = "",
    source_file: str = "",
    columns: list[str] | None = None,
    formats_dir: Path | None = None,
    replace_saved: bool = True,
) -> str:
    """Write `mapping` as formats_dir/{applid}.yaml, backing up an earlier save for the same applid.

    formats_dir defaults to FORMATS_DIR as it is when called, not when this function
    was defined, so a test can point the module's FORMATS_DIR at a temporary directory.

    replace_saved=False refuses to replace even an earlier save. The MCP server passes
    it, because a saved study format may be committed and every later detection that
    picks it uses it, and a chat agent can be steered by text in an uploaded file; a
    person replaces one with `vlmd_interview.py save` or chat_pipeline instead.

    Raises ValueError, and writes nothing, for an applid that isn't a plain file name,
    a mapping in which check_mapping finds problems (the error lists every one), an
    applid whose YAML is a built-in format rather than one this function saved, or,
    with replace_saved=False, one whose YAML already exists. Each refusal is also
    printed to stderr, so it shows up in the MCP server's log.
    """
    if formats_dir is None:
        formats_dir = FORMATS_DIR
    if not SAFE_APPLID.fullmatch(str(applid)):
        raise _refuse(
            applid,
            f"applid {applid!r} can't be used as a file name: it must not be empty, contain "
            "'/' or '\\', or start with '.'.",
        )
    problems = check_mapping(mapping, columns)
    if problems:
        raise _refuse(
            applid, "The mapping was not saved:\n" + "\n".join(f"- {p}" for p in problems)
        )
    doc = build_format_yaml(applid, mapping, hdp_id, source_file, columns)
    out_path = formats_dir / f"{applid}.yaml"

    if out_path.exists():
        if not _is_saved_study_format(out_path):
            raise _refuse(
                applid,
                f"applid {applid!r} would replace {out_path.name}, a built-in format that every "
                "conversion can use; save this mapping under the study's APPL_ID instead.",
            )
        if not replace_saved:
            raise _refuse(
                applid,
                f"{out_path.name} already holds a saved mapping for applid {applid!r}, and "
                "this caller may not replace it. Convert with that format if it fits; "
                "otherwise a maintainer can replace it with `python vlmd_interview.py save`.",
            )
        backup = formats_dir / f"{applid}.yaml.bak"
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

    save_p = sub.add_parser("save", help="Save a confirmed mapping as {applid}.yaml")
    save_p.add_argument("--applid", required=True)
    save_p.add_argument(
        "--mapping-json", required=True, help="JSON string of the confirmed proposed_mapping dict"
    )
    save_p.add_argument("--hdp-id", default="")
    save_p.add_argument("--source-file", default="")
    # A JSON array, not a comma-separated list, because column names can contain
    # commas (REDCap's "Choices, Calculations, OR Slider Labels") and edge spaces,
    # and check_mapping compares every mapped column against these names exactly.
    save_p.add_argument(
        "--columns-json",
        default=None,
        help='JSON array of the original file\'s column names, e.g. \'["VarName","Label"]\'; '
        "every column the mapping names must be one of them",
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

        cols = None
        if args.columns_json is not None:
            try:
                cols = json.loads(args.columns_json)
            except json.JSONDecodeError as e:
                print(f"ERROR: --columns-json is not valid JSON: {e}", file=sys.stderr)
                sys.exit(1)
            if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols):
                print("ERROR: --columns-json must be a JSON array of strings", file=sys.stderr)
                sys.exit(1)
        try:
            yaml_path = save_format(
                applid=args.applid,
                mapping=mapping,
                hdp_id=args.hdp_id,
                source_file=args.source_file,
                columns=cols,
                formats_dir=Path(args.formats_dir),
            )
        except ValueError:
            sys.exit(1)  # save_format has printed why to stderr
        print(json.dumps({"saved_yaml": yaml_path}))

    elif args.command == "show":
        show_detection(args.detection_json)


if __name__ == "__main__":
    main()

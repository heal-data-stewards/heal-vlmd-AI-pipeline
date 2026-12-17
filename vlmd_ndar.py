"""NDAR/NDA data dictionary extractor for the VLMD conversion pipeline.

Converts NDA "Data Structure Definitions" exports (the fixed 9-column
ElementName/DataType/Size/Required/Condition/ElementDescription/ValueRange/
Notes/Aliases schema) directly to VLMD-shaped intermediate CSVs — one per
NDA structure ("form") — skipping the old NDAR -> REDCap-shaped-CSV ->
VLMD round trip (see NDAR_CONVERSION_NOTES.md for why).

Handles both raw-export shapes:
  - a directory of single-structure `{short_name}_definitions.xlsx` files
  - one combined multi-sheet workbook, one sheet per structure, each sheet
    named `{short_name}_definitions`

The hard part is that DataType + ValueRange + Notes together decide the
final VLMD type/choices *per row*, polymorphically — that logic lives here
in derive_field(); formats/ndar_intermediate.yaml that consumes this
extractor's output is deliberately thin (near-identity mapping).

Usage (standalone):
    python vlmd_ndar.py --input ndar_workbook.xlsx --output-dir work/ndar_extracted
    python vlmd_ndar.py --input OriginalDataDictionaries/HDP00201/ --output-dir work/ndar_extracted

Each form is also convertible end-to-end via vlmd_ndar_pipeline (see
convert_workbook / the --run-pipeline CLI flag), which calls run_pipeline.run()
once per form with formats/ndar_intermediate.yaml and --no-detect.
"""

import argparse
import csv
import math
import re
import sys
from pathlib import Path

import pandas as pd

NDA_COLUMNS = [
    "ElementName",
    "DataType",
    "Size",
    "Required",
    "Condition",
    "ElementDescription",
    "ValueRange",
    "Notes",
    "Aliases",
]

OUTPUT_COLUMNS = [
    "name",
    "label",
    "section",
    "type",
    "choices",
    "minimum",
    "maximum",
    "range_labels",
    "missing_values",
    "required",
    "aliases",
]

# \W+ (one-or-more non-word chars) collapses straight to a single "_" in one
# pass — deliberately NOT re.sub(r"\W", "_", ...) followed by a separate
# "_{2,}" -> "_" collapse: that two-pass version also collapsed genuine
# pre-existing double underscores in NDA's own element names (underscore is
# \w, untouched by the \W pass), which silently merged two different ache01
# elements ("ace__q6" and "ace_q6") into one name — confirmed against NDA's
# own structured datastructure endpoint, which gives each a distinct
# dataElementId.
_clean_name = lambda name: re.sub(r"\W+", "_", name.lower().strip()).strip("_")

# A handful of recurring ValueRange/Notes strings that don't fit the general
# key=label parsing rule (bare semicolon-separated lists with no explicit
# codes, where the "code" is actually embedded in the label text itself).
# Flagged in NDAR_CONVERSION_NOTES.md as needing ad hoc handling — this is
# the "~5 entries" the original notebook hardcoded; kept minimal on purpose.
NDAR_VALUE_OVERRIDES: dict[str, dict[str, str]] = {
    "Yes;No": {"1": "Yes", "0": "No"},
}

_RANGE_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*::\s*(-?\d+(?:\.\d+)?)\s*$")
_RANGE_WITH_EXTRA_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*::\s*(-?\d+(?:\.\d+)?)\s*;\s*(.+)$")


def _is_blank(v) -> bool:
    return (
        v is None
        or (isinstance(v, float) and math.isnan(v))
        or (isinstance(v, str) and not v.strip())
    )


def _clean(v) -> str:
    return "" if _is_blank(v) else str(v).strip()


def _looks_like_kv_list(text: str) -> bool:
    """True if text has at least one 'key=label' pair (';'-separated)."""
    return bool(text) and "=" in text


def _parse_key_equals_label(text: str) -> dict[str, str]:
    """Parse 'key=label;key=label' (or 'key=mid=label' triples, middle dropped)."""
    pairs: dict[str, str] = {}
    if not text:
        return pairs
    # ';' ends a pair. So does a ',' that is followed by a numeric code and '=', because NDA
    # Notes sometimes use one by mistake ("997=Do not know, 998 = Prefer not to answer").
    for chunk in re.split(r";|,\s*(?=-?\d+(?:\.\d+)?\s*=)", text):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        parts = [p.strip() for p in chunk.split("=")]
        key = parts[0]
        label = parts[-1]
        if key:
            pairs[key] = label or key
    return pairs


def _parse_code_list(text: str) -> list[str]:
    """'0;1;2' or 'Male;Female' -> the items, in order."""
    return [p.strip() for p in text.split(";") if p.strip()]


def _choices_str(kv: dict[str, str]) -> str:
    return "|".join(f"{k},{v}" for k, v in kv.items())


# A Notes label that says a code means "no answer" rather than an answer.
_MISSING_LABEL_RE = re.compile(
    r"missing|unknown|\bn/?a\b|not applicable|refus|prefer not|\bskip|do not know|don't know|"
    r"\bdk\b|\bnk\b|no data|not collected|declin|not answered|not reported|unavailable|"
    r"not assessed|not available",
    re.IGNORECASE,
)


def _is_missing_pair(code: str, label: str) -> bool:
    """A Notes pair whose numeric code means "no answer" (996=NA, -9=Missing)."""
    return (
        re.fullmatch(r"-?\d+(?:\.\d+)?", code) is not None
        and _MISSING_LABEL_RE.search(label) is not None
    )


def _choices_from_value_range(vr: str, notes: str) -> tuple[dict[str, str], bool]:
    """Choices that ValueRange defines, and whether Notes was used for them.

    ValueRange is NDA's definition of the allowed values; Notes only labels them.
    - 'code=label;...' in ValueRange: those pairs are the choices.
    - 'code;code;...' in ValueRange: those codes are the choices. Notes supplies the labels
      only if it has pairs and every one of its codes is in that list.
    The second value is True when Notes added nothing that isn't already in the choices, so the
    caller need not repeat it in the description.
    """
    notes_kv = _parse_key_equals_label(notes)
    if _looks_like_kv_list(vr):
        vr_kv = _parse_key_equals_label(vr)
        return vr_kv, bool(notes_kv) and all(k in vr_kv for k in notes_kv)
    codes = _parse_code_list(vr)
    if len(codes) > 1 and "=" not in vr:
        # A Notes code outside the list blocks the labels, unless it is a missing-value code
        # ('9=Unknown'): those are handled separately (see _missing_codes).
        if any(k in codes for k in notes_kv) and all(
            k in codes or _is_missing_pair(k, v) for k, v in notes_kv.items()
        ):
            return {c: notes_kv.get(c, c) for c in codes}, all(k in codes for k in notes_kv)
        return {c: c for c in codes}, False
    return {}, False


def _choices_from_labelled_range(
    low: str, high: str, extra: str, notes: str
) -> tuple[dict[str, str], bool] | None:
    """Choices for an integer range whose Notes label every value in it, else None.

    'None' to 'Extreme' for 0::4 is a coded scale, not a free integer, so Notes supplies the
    labels. That needs every integer from low to high labelled; a lone missing-value code
    ('-9=Not answered') or a formula ('Total score = sum of items') doesn't qualify, and stays a
    range with Notes in the description.

    The choices are the range's values plus its extra values, so a Notes code outside both
    ('blank = Not expected') is not an allowed value. The second item says whether Notes had no
    such code; if it did, the caller keeps Notes in the description too.
    """
    if not (re.fullmatch(r"-?\d+", low) and re.fullmatch(r"-?\d+", high)):
        return None
    notes_kv = _parse_key_equals_label(notes)
    # Every value needs its own label, so a range wider than Notes' list cannot qualify. Checked
    # first so a huge range ('0::1000000') is never expanded.
    if int(high) - int(low) + 1 > len(notes_kv):
        return None
    in_range = [str(i) for i in range(int(low), int(high) + 1)]
    if not all(code in notes_kv for code in in_range):
        return None
    extras = _parse_code_list(extra)
    allowed = in_range + extras
    choices = {code: notes_kv.get(code, code) for code in allowed}
    return choices, all(code in allowed for code in notes_kv)


def _labels_within_range(
    low: str, high: str, extra: str, notes: str
) -> tuple[dict[str, str], bool]:
    """Labels for the codes Notes gives that lie inside an integer range, or its extra values.

    A range such as 0::6 with Notes '0=Completely disagree; 3=Unsure; 6=Completely agree' is a
    slider: any integer is allowed and Notes names three of them. The range stays the constraint
    and those three codes become labels. The second item says whether every code in Notes is
    allowed (so Notes adds nothing the labels don't already say); a Notes code outside the range,
    like '-9=Missing', is not an allowed value and sends Notes to the description as well.
    """
    if not (re.fullmatch(r"-?\d+", low) and re.fullmatch(r"-?\d+", high)):
        return {}, False
    lo, hi = int(low), int(high)
    extras = set(_parse_code_list(extra))
    notes_kv = _parse_key_equals_label(notes)

    def allowed(code: str) -> bool:
        return code in extras or (
            re.fullmatch(r"-?\d+", code) is not None and lo <= int(code) <= hi
        )

    labels = {k: v for k, v in notes_kv.items() if allowed(k)}
    # Notes is fully expressed only if every ';'-separated piece is a pair we labelled; a piece
    # with no '=' ("Else", a caveat) would otherwise be dropped.
    pieces = [c for c in notes.split(";") if c.strip()]
    return labels, bool(labels) and len(labels) == len(pieces)


def _missing_codes(notes: str, is_allowed) -> tuple[dict[str, str], bool]:
    """Numeric Notes codes that mean "no answer" and that the field does not already allow.

    '996=NA; 997=Do not know' on an Integer with no ValueRange are not ages or counts, so they
    become missing values with their labels instead of text in the description. is_allowed says
    whether a code is already a choice, a labelled value or in the range. The second item says
    whether every piece of Notes is now accounted for (a missing code or an allowed one), so the
    caller need not repeat Notes in the description; any other piece keeps it.
    """
    kv = _parse_key_equals_label(notes)
    missing = {
        k: v
        for k, v in kv.items()
        if re.fullmatch(r"-?\d+(?:\.\d+)?", k) and not is_allowed(k) and _MISSING_LABEL_RE.search(v)
    }
    pieces = [c for c in notes.split(";") if c.strip()]
    return missing, bool(missing) and all(
        "=" in c and (c.split("=")[0].strip() in missing or is_allowed(c.split("=")[0].strip()))
        for c in pieces
    )


def derive_field(data_type: str, value_range, notes) -> dict:
    """Decide VLMD type/choices/min/max from DataType + ValueRange + Notes.

    Returns {"type", "choices", "minimum", "maximum", "range_labels", "note_suffix",
    "free_text_notes"}.

    ValueRange is NDA's definition of the allowed values, and Notes labels or explains it:
    1. Integer or Float with 'min::max' (or 'min::max;extra'): a numeric range. The extra
       values go to note_suffix. An Integer range whose every value Notes labels is a coded
       scale instead: those labelled values are the choices. When Notes labels only some of
       the values, the range stays and those labels go to range_labels.
    2. Integer or String with 'code=label' pairs in ValueRange: those are the choices.
    3. Integer or String with a ';' list in ValueRange: those codes are the choices, labelled
       from Notes when every code Notes names is in the list.
    4. Anything else: no constraint.

    free_text_notes carries Notes verbatim whenever it wasn't used to label choices: scoring
    formulas, missing-value codes such as '-9=Not answered', examples, caveats. The caller
    appends it to the label as-is; this module never paraphrases or invents description text,
    only combines verbatim source columns.
    """
    out = {
        "type": "string",
        "choices": "",
        "minimum": "",
        "maximum": "",
        "range_labels": "",
        "missing_values": "",
        "note_suffix": "",
        "free_text_notes": "",
    }
    dt = (data_type or "").strip()
    vr = _clean(value_range)
    nt = _clean(notes)
    notes_used = False

    if vr in NDAR_VALUE_OVERRIDES or nt in NDAR_VALUE_OVERRIDES:
        kv = NDAR_VALUE_OVERRIDES.get(vr) or NDAR_VALUE_OVERRIDES.get(nt)
        out["choices"] = _choices_str(kv)
        notes_used = nt in NDAR_VALUE_OVERRIDES
    elif dt == "Date":
        out["type"] = "date"
    elif dt in ("Integer", "Float"):
        out["type"] = "integer" if dt == "Integer" else "number"
        rng = _RANGE_RE.match(vr) or _RANGE_WITH_EXTRA_RE.match(vr)
        if rng:
            low, high = rng.group(1), rng.group(2)
            extra = rng.group(3) if rng.re is _RANGE_WITH_EXTRA_RE else ""
            labelled = (
                _choices_from_labelled_range(low, high, extra, nt) if dt == "Integer" else None
            )
            if labelled:
                out["type"] = "string"  # vlmd_convert.py upgrades it to "integer"
                out["choices"] = _choices_str(labelled[0])
                notes_used = labelled[1]
            else:
                out["minimum"], out["maximum"] = low, high
                if dt == "Integer":
                    labels, notes_used = _labels_within_range(low, high, extra, nt)
                    out["range_labels"] = _choices_str(labels)
                if extra:
                    out["note_suffix"] = f" (additional allowed value(s): {extra})"
        elif dt == "Integer":
            kv, notes_used = _choices_from_value_range(vr, nt)
            if kv:
                # Type left as "string": vlmd_convert.py upgrades it to "integer" once it sees
                # that every enum value parses as an int.
                out["type"] = "string"
                out["choices"] = _choices_str(kv)
    elif dt != "GUID":  # String, or an unrecognized DataType
        kv, notes_used = _choices_from_value_range(vr, nt)
        out["choices"] = _choices_str(kv)

    if nt and not notes_used and not (vr in NDAR_VALUE_OVERRIDES or dt in ("Date", "GUID")):
        extras = (
            {x.strip() for x in (_RANGE_WITH_EXTRA_RE.match(vr).group(3).split(";"))}
            if _RANGE_WITH_EXTRA_RE.match(vr)
            else set()
        )
        allowed_codes = {
            c.split(",", 1)[0]
            for field in ("choices", "range_labels")
            for c in out[field].split("|")
            if c
        }

        def is_allowed(code: str) -> bool:
            if code in allowed_codes or code in extras:
                return True
            if out["minimum"] != "" and re.fullmatch(r"-?\d+(?:\.\d+)?", code):
                return float(out["minimum"]) <= float(code) <= float(out["maximum"])
            return False

        missing, covered = _missing_codes(nt, is_allowed)
        if missing:
            out["missing_values"] = _choices_str(missing)
            notes_used = covered
    if nt and not notes_used:
        out["free_text_notes"] = nt
    return out


def _clean_label(element_description: str) -> str:
    # NDA exports often turn an apostrophe into "??" ("child??s"). Repair it only between
    # letters, so a real "??" ending a question ("Did you feel ok??") is left as written.
    desc = re.sub(r"(?<=\w)\?\?(?=\w)", "'", _clean(element_description))
    return desc.strip('"').strip()


def _row_to_record(row: dict) -> dict:
    name = _clean_name(_clean(row.get("ElementName", "")))
    derived = derive_field(row.get("DataType"), row.get("ValueRange"), row.get("Notes"))
    label = _clean_label(row.get("ElementDescription", ""))
    # Verbatim concatenation only — no paraphrasing. Notes is real source content
    # (scoring formulas, examples, caveats) that's otherwise lost entirely.
    # Joined with a plain " - ": every published NDA dictionary (HDP00104/00201/01069/01489)
    # uses it and none contains an em dash.
    if derived["free_text_notes"]:
        label = f"{label} - {derived['free_text_notes']}" if label else derived["free_text_notes"]
    label += derived["note_suffix"]
    return {
        "name": name,
        "label": label,
        "type": derived["type"],
        "choices": derived["choices"],
        "minimum": derived["minimum"],
        "maximum": derived["maximum"],
        "range_labels": derived["range_labels"],
        "missing_values": derived["missing_values"],
        "required": _clean(row.get("Required", "")),
        "aliases": _clean(row.get("Aliases", "")),
    }


def _select_nda_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Keep only the known NDA columns (by name), tolerating extra blank
    columns some exports insert (pandas renames blank headers to "Unnamed: N")."""
    cols = {c: df[c] for c in NDA_COLUMNS if c in df.columns}
    missing = [c for c in NDA_COLUMNS if c not in df.columns]
    if missing:
        print(f"    NOTE: missing expected column(s) {missing} — treated as blank", flush=True)
    return pd.DataFrame(cols)


def _read_definitions_file(f: Path) -> pd.DataFrame:
    """Read one single-structure definitions file — .xlsx or the NDA API's .csv export."""
    if f.suffix.lower() == ".csv":
        return pd.read_csv(f, dtype=str, keep_default_na=False)
    return pd.read_excel(f, sheet_name=0, dtype=str)


def iter_forms(input_path: str):
    """Yield (form_name, DataFrame) pairs for every NDA structure found at input_path.

    input_path can be a directory of `*_definitions.xlsx`/`.csv` files (the
    latter matching the NDA API's own `.../datastructure/{short_name}/csv`
    export shape), or a single multi-sheet workbook.
    """
    path = Path(input_path)
    if path.is_dir():
        files = sorted(path.glob("*_definitions.xlsx")) + sorted(path.glob("*_definitions.csv"))
        if not files:
            files = sorted(path.glob("*.xlsx")) + sorted(path.glob("*.csv"))
        if not files:
            print(f"ERROR: no .xlsx/.csv files found in {path}", file=sys.stderr)
            return
        for f in files:
            form_name = f.stem.removesuffix("_definitions")
            df = _read_definitions_file(f)
            yield form_name, _select_nda_columns(df)
    elif path.suffix.lower() == ".csv":
        form_name = path.stem.removesuffix("_definitions")
        df = _read_definitions_file(path)
        yield form_name, _select_nda_columns(df)
    else:
        sheets = pd.read_excel(path, sheet_name=None, dtype=str)
        for sheet_name, df in sheets.items():
            form_name = sheet_name.removesuffix("_definitions")
            yield form_name, _select_nda_columns(df)


def extract_form(form_name: str, df: pd.DataFrame, output_csv: str) -> int:
    if "ElementName" not in df.columns:
        print(f"  ERROR: '{form_name}' has no ElementName column — skipping", file=sys.stderr)
        return 1

    records = []
    for _, row in df.iterrows():
        row_dict = row.to_dict()
        if _is_blank(row_dict.get("ElementName")):
            continue
        rec = _row_to_record(row_dict)
        # NDA structures sometimes list one element twice with only Size differing
        # (A2CPS heal_other_paintx01: "sex"). An exact repeat adds nothing and would
        # trip the converter's duplicate-name check; a repeat that differs is kept.
        if rec in records:
            print(
                f"    NOTE: '{rec['name']}' is listed twice with identical content; keeping one",
                flush=True,
            )
            continue
        records.append(rec)

    if not records:
        print(f"  ERROR: '{form_name}' produced no rows", file=sys.stderr)
        return 1

    out_path = Path(output_csv)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for rec in records:
            rec["section"] = form_name
            writer.writerow(rec)

    n_enum = sum(1 for r in records if r["choices"])
    n_range = sum(1 for r in records if r["minimum"] or r["maximum"])
    print(
        f"  {form_name}: {len(records)} field(s)  ({n_enum} enum, {n_range} range)  -> {out_path}",
        flush=True,
    )
    return 0


def extract_workbook(input_path: str, output_dir: str) -> list[tuple[str, str]]:
    """Extract every form found at input_path to {output_dir}/{form_name}.ndar_extracted.csv.

    Returns a list of (form_name, csv_path) for every form successfully extracted.
    """
    results = []
    for form_name, df in iter_forms(input_path):
        clean_form = _clean_name(form_name)
        out_csv = str(Path(output_dir) / f"{clean_form}.ndar_extracted.csv")
        rc = extract_form(form_name, df, out_csv)
        if rc == 0:
            results.append((clean_form, out_csv))
    return results


def convert_workbook(
    input_path: str,
    hdp_id: str,
    appl_id: str,
    title: str,
    output_dir: str,
    skip_llm: bool,
    model: str,
    dest_dir: str | None = None,
    description_review_decisions: str | None = None,
) -> int:
    """Extract every form at input_path, then run each through the normal
    convert -> validate -> fixup -> merge pipeline (formats/ndar_intermediate.yaml,
    detection skipped since the extractor already declares the format)."""
    from run_pipeline import run as run_pipeline

    # hdp_id becomes part of the output paths, so refuse anything that could leave output_dir.
    if hdp_id and not re.fullmatch(r"[A-Za-z0-9_-]+", hdp_id):
        print(f"ERROR: HDP ID must be letters, digits, - or _, got {hdp_id!r}", file=sys.stderr)
        return 1
    extract_dir = str(Path(output_dir) / "ndar_extracted" / (hdp_id or "scratch"))
    forms = extract_workbook(input_path, extract_dir)
    if not forms:
        print("ERROR: no forms extracted", file=sys.stderr)
        return 1

    format_yaml = str(Path(__file__).parent / "formats" / "ndar_intermediate.yaml")
    failures = []
    for form_name, csv_path in forms:
        print(f"\n--- Converting form: {form_name} ---", flush=True)
        rc = run_pipeline(
            input_file=csv_path,
            format_yaml=format_yaml,
            appl_id=appl_id,
            hdp_id=hdp_id,
            # Per-form, not just `title` verbatim: every form in a batch
            # would otherwise share one title, and scripts/submit_vlmds.py
            # in heal-data-dictionaries keys its study<->dictionary lookup
            # on this exact field — identical titles silently overwrite
            # each other there, leaving only the last form linked to the
            # study. Confirmed live on HDP01069/A2CPS (PR #754 review).
            title=f"{title} - {form_name}",
            # metadata.yaml's ProjectTitle stays the plain shared title —
            # only the VLMD doc's own `title` (above) needs to be distinct.
            project_title=title,
            study_label="DataDictionary",
            name=form_name,
            model=model,
            skip_llm=skip_llm,
            no_detect=True,
            output_dir=Path(output_dir),
            no_confirm=True,
            dest_dir=Path(dest_dir) if dest_dir else None,
            description_review_decisions=description_review_decisions,
        )
        if rc != 0:
            failures.append(form_name)

    print(f"\n{'=' * 44}", flush=True)
    print(
        f" NDAR conversion: {len(forms) - len(failures)}/{len(forms)} form(s) succeeded", flush=True
    )
    if failures:
        print(f" Failed: {failures}", flush=True)
    print(f"{'=' * 44}", flush=True)
    return 1 if failures else 0


def main():
    ap = argparse.ArgumentParser(
        description="Extract NDA data structure definitions to VLMD-shaped intermediate CSV(s), "
        "optionally running the full convert/validate/fixup/merge pipeline on each."
    )
    ap.add_argument(
        "--input",
        required=True,
        help="Path to a workbook (.xlsx) or a directory of *_definitions.xlsx files",
    )
    ap.add_argument(
        "--output-dir",
        required=True,
        help="Extraction-only: directory to write one {form}.ndar_extracted.csv per "
        "structure. Full-pipeline: base output dir (see run_pipeline.py).",
    )
    ap.add_argument(
        "--run-pipeline",
        action="store_true",
        help="Also run each extracted form through convert/validate/fixup/merge, "
        "producing real VLMD output under --output-dir/vlmd/.",
    )
    ap.add_argument("--hdp-id", default="", help="HEAL Data Platform project ID (e.g. HDP00201)")
    ap.add_argument("--appl-id", default="unknown")
    ap.add_argument("--title", default="HEAL Study Data Dictionary")
    ap.add_argument("--skip-llm", action="store_true")
    ap.add_argument("--model", default="azure-gpt-4.1-mini")
    ap.add_argument(
        "--dest-dir",
        default=None,
        help="Root of destination repository to copy validated output into",
    )
    ap.add_argument(
        "--description-review-decisions",
        default=None,
        help="Same meaning as run_pipeline.py's own flag: a reviewed "
        "vlmd_description_review.json to apply, for short/placeholder "
        "descriptions flagged during conversion. Without it, a form with any "
        "such field pauses (ACTION REQUIRED) rather than failing silently — "
        "the pipeline does not skip human review on its own.",
    )
    args = ap.parse_args()

    if args.run_pipeline:
        sys.exit(
            convert_workbook(
                args.input,
                args.hdp_id,
                args.appl_id,
                args.title,
                args.output_dir,
                args.skip_llm,
                args.model,
                args.dest_dir,
                args.description_review_decisions,
            )
        )

    print(f"Extracting NDAR definitions: {args.input}", flush=True)
    results = extract_workbook(args.input, args.output_dir)
    print(f"\nExtracted {len(results)} form(s) to {args.output_dir}", flush=True)
    sys.exit(0 if results else 1)


if __name__ == "__main__":
    main()

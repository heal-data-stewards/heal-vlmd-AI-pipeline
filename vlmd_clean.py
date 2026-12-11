"""Deterministic cleanup of a data dictionary's rows, before conversion. No LLM.

Reads a CSV and writes a copy with the same columns, in which three things are
fixed, each recorded as a change (row, column, before, after):

  html      markup removed and HTML entities decoded
  encoding  mojibake and smart quotes repaired with ftfy
  enum      the punctuation of a choices cell made parseable (separators, repeats)

None of them changes a word. HTML stripping only removes things that are
unmistakably tags, because dictionaries are full of "<" that isn't one
("age < 18", "<name>", REDCap branching logic). The variable name column is
never touched, since names have to keep matching the study's data; a file whose
name column can't be found is refused rather than cleaned whole. Whether a garbled
name should instead be repaired is #178.
"""

import argparse
import csv
import html
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

import ftfy
import yaml

from vlmd_convert import (
    _detect_encoding,
    _parse_pipe_separated,
    apply_column_overrides,
    resolve_all_columns,
)
from vlmd_detect import load_all_formats, qualifying_formats

# A rich-text consent page in one cell can pass the csv module's 128 KB default.
csv.field_size_limit(10_000_000)

KINDS = ("html", "encoding", "enum")

NOT_CSV = {".xlsx", ".xls", ".xlsm", ".pdf", ".dta", ".sav", ".docx", ".json", ".tsv", ".tab"}


# ── HTML ─────────────────────────────────────────────────────────────────────

_BLOCK_TAGS = (  # noqa: SIM905 - a word list reads better
    "address article aside blockquote body br caption center dd details dir div dl dt "
    "fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 head header hr html li "
    "main nav ol p pre section summary table tbody tfoot thead tr ul"
).split()
_CELL_TAGS = ("td", "th")
_INLINE_TAGS = (  # noqa: SIM905 - a word list reads better
    "a abbr acronym audio b bdi bdo big button cite code col colgroup del dfn em embed "
    "font i iframe img input ins kbd label legend link mark meta nobr optgroup option "
    "q s samp select small source span strike strong style script sub sup textarea title "
    "tt u var video wbr"
).split()
# Stripped even when alone: tags that rich-text editors leave unpaired and that nobody
# writes as a word. Any other tag name needs attributes or its partner in the same cell,
# so a placeholder such as "<code>", "item <i>", "<address>" or "<section>" is left as
# written; "<summary>" in a description is as likely to be a placeholder as markup.
_STRIP_WHEN_ALONE = {"br", "hr", "p", "div", "li", *_CELL_TAGS, "font", "o:p", "span", "wbr"}

_NAMES = "|".join(sorted(_BLOCK_TAGS + list(_CELL_TAGS) + _INLINE_TAGS, key=len, reverse=True))
# One attribute. It must follow whitespace, "/" or a closing quote: letting one start in the
# middle of an unquoted value makes the search exponential on a malformed tag.
# An unquoted value may end in a stray quote: REDCap's own eConsent text has target=_blank".
_ATTRIBUTE = (
    r"""(?:\s+|(?<=["'/]))"""
    r"""(?:[A-Za-z_:][-\w:.]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+["']?)"""
    r"|(?:checked|disabled|hidden|nowrap|noshade|readonly|required|selected)(?![-\w=]))"
)
_TAG = re.compile(
    rf"<(?P<close>/)?(?P<name>(?:{_NAMES})|(?:o|w|v|st1):[A-Za-z]+)(?=[\s/>])"
    rf"(?P<attrs>(?:{_ATTRIBUTE})*)\s*(?P<selfclose>/)?>",
    re.IGNORECASE,
)
_COMMENT = re.compile(r"<!--.*?-->|<!DOCTYPE[^>]*>", re.IGNORECASE | re.DOTALL)
_CODE_BLOCK = re.compile(r"<(style|script)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
# "10<sup>6</sup>" must not become "106".
_POWER = re.compile(r"(?<=\d)<sup>\s*(-?\d+)\s*</sup>", re.IGNORECASE)
# Only entities written in full: html.unescape alone also rewrites "&lt" in "?a=1&lt=2".
_ENTITY = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);")


def _remove_tags(text: str) -> str:
    # Without a closer these patterns can't match, and trying takes quadratic time.
    if "-->" in text or "<!d" in text.lower():
        text = _COMMENT.sub("", text)
    if "</" in text:
        text = _CODE_BLOCK.sub("", text)
    text = _POWER.sub(r"^\1", text)

    matches = list(_TAG.finditer(text))
    opened = {m["name"].lower() for m in matches if not m["close"]}
    closed = {m["name"].lower() for m in matches if m["close"]}

    def replace(m: re.Match) -> str:
        name = m["name"].lower()
        is_markup = (
            name in _STRIP_WHEN_ALONE
            or bool(m["attrs"] or m["selfclose"])
            or (name in opened and name in closed)
        )
        if not is_markup:
            return m[0]
        if name in _BLOCK_TAGS:
            return "\n"
        return " " if name in _CELL_TAGS else ""

    return _TAG.sub(replace, text)


def _decode_entity(m: re.Match) -> str:
    decoded = html.unescape(m[0])
    # A decoded "|" would split one choice into two.
    if decoded == "|":
        return m[0]
    return " " if decoded == "\xa0" else decoded


def strip_html(text: str) -> str:
    """Remove HTML markup and decode entities, keeping every word.

    A tag that ends a line or block becomes a line break, so words on either side
    of it don't run together.
    """
    if "<" not in text and "&" not in text:
        return text
    stripped = _remove_tags(text)
    if stripped != text:
        stripped = re.sub(r"[^\S\n]+", " ", stripped)
        stripped = re.sub(r"\s*\n\s*", "\n", stripped).strip()
    return _ENTITY.sub(_decode_entity, stripped)


# ── Encoding ─────────────────────────────────────────────────────────────────


def fix_encoding(text: str) -> str:
    """Repair mojibake and smart quotes. Entities are strip_html's job, so they're counted there."""
    return ftfy.fix_text(text, unescape_html=False, fix_line_breaks=False)


# ── Choices ──────────────────────────────────────────────────────────────────

# "1, Yes", "1=Yes" or "1: Yes". A colon needs a space after it ("1:00" is a time), and a
# comma may not run straight into a digit ("1,000" is a number).
_CHOICE = re.compile(r"^(?P<code>-?\d+)\s*(?P<sep>=|:(?=\s)|,(?!\d))\s*(?P<label>\S.*)$", re.DOTALL)


def fix_choices(raw: str, pair_sep: str = ",", choice_sep: str = "|") -> str:
    """Rewrite a choices cell so the converter reads each code and label.

    pair_sep and choice_sep are the ones the file's format parses. Two repairs:
    a list written with other punctuation ("1: Male | 2: Female", or one choice
    per line) is rewritten with these, and an exactly repeated choice is dropped.
    Anything else is returned untouched, as is a cell whose parsed result wouldn't
    change.
    """
    text = raw.strip()
    if not text or text[0] in "[{":
        return raw
    for splitter in (choice_sep, "|", "\n", ";"):
        if splitter in text:
            break
    else:
        return raw
    entries = [e.strip() for e in text.split(splitter) if e.strip()]
    if len(entries) < 2:
        return raw
    joiner = "; " if choice_sep == ";" else f" {choice_sep} "

    matches = [_CHOICE.match(e) for e in entries]
    if all(matches) and len({m["sep"] for m in matches}) == 1:
        pairs = list(dict.fromkeys((m["code"], m["label"].strip()) for m in matches))
        codes = [code for code, _ in pairs]
        # One code with two labels is for a person to sort out, and a label holding a
        # separator would be split apart again.
        if len(set(codes)) != len(codes) or any(
            choice_sep in label or "|" in label or "\n" in label for _, label in pairs
        ):
            return raw
        pair = f"{pair_sep} " if pair_sep == "," else pair_sep
        fixed = joiner.join(f"{code}{pair}{label}" for code, label in pairs)
    elif splitter == choice_sep and len(set(entries)) < len(entries):
        fixed = joiner.join(dict.fromkeys(entries))
    else:
        return raw

    if _parse_pipe_separated(fixed, pair_sep, choice_sep) == _parse_pipe_separated(
        raw, pair_sep, choice_sep
    ):
        return raw
    return fixed


# ── Which columns are which ──────────────────────────────────────────────────

# Field types whose choices column holds a formula, a query or slider labels, not choices.
_NOT_CHOICE_TYPES = {"calc", "slider", "sql", "descriptive"}


def _column_roles(
    header: list[str], format_yaml: str | None = None, column_overrides: dict | None = None
) -> dict:
    """Find the name, choices and type columns.

    From format_yaml and column_overrides when given, which are what the conversion will
    read. Otherwise from the format rule-based detection would pick (never the LLM),
    falling back to generic-csv's candidate names for the name column. Separators are
    None when the format's choices aren't delimited text (JSON, value labels), so they
    are left alone.

    Raises ValueError when no name column can be found: cleaning every column would
    rewrite the variable names, which have to keep matching the study's data.
    """
    specs = load_all_formats()
    columns = set(header)
    if format_yaml:
        spec = yaml.safe_load(Path(format_yaml).read_text(encoding="utf-8"))
    else:
        qualifying = qualifying_formats(columns, specs)
        spec = specs[qualifying[0][0]] if qualifying else specs["generic-csv"]
    if column_overrides:
        spec = apply_column_overrides(spec, column_overrides, header)
    resolved = resolve_all_columns(spec, columns)
    if not resolved.get("name_column"):
        resolved["name_column"] = resolve_all_columns(specs["generic-csv"], columns)["name_column"]
    if not resolved["name_column"]:
        raise ValueError(
            "Couldn't tell which column holds the variable names, so cleaning every column "
            "could change them. Give the name column (column_overrides={'name': ...}, or "
            "--name-column), or the format YAML the file will be converted with."
        )

    levels = spec.get("levels") or {}
    separators = None
    if levels.get("format") == "pipe_separated":
        separators = (levels.get("pair_separator", ","), levels.get("choice_separator", "|"))
    elif levels.get("format", "auto_detect") == "auto_detect":
        separators = (",", "|")

    def column(key: str) -> str | None:
        value = resolved.get(key)
        return value if isinstance(value, str) else None

    return {
        "name": column("name_column"),
        "choices": column("levels_column") if separators else None,
        "type": column("type_mapping_column"),
        "separators": separators,
    }


# ── Rows ─────────────────────────────────────────────────────────────────────


def _clean_json(value, clean: Callable[[str], str]):
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        return [_clean_json(v, clean) for v in value]
    if isinstance(value, dict):
        return {k: _clean_json(v, clean) for k, v in value.items()}
    return value


def _clean_cell(text: str, clean: Callable[[str], str]) -> str:
    """Apply a text cleaner to a cell. In a JSON cell, apply it to the strings inside:
    straightening a curly quote in the raw text would end a JSON string early."""
    if text.lstrip()[:1] in ("[", "{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
        else:
            cleaned = _clean_json(parsed, clean)
            return text if cleaned == parsed else json.dumps(cleaned, ensure_ascii=False)
    return clean(text)


def clean_rows(
    input_path: str,
    output_path: str,
    changes_path: str | None = None,
    format_yaml: str | None = None,
    column_overrides: dict | None = None,
) -> dict:
    """Write a cleaned copy of a CSV data dictionary and report every change.

    format_yaml and column_overrides, as they will be passed to convert(), say which
    column holds the names (left alone) and which the choices; without them the format
    is chosen as rule-based detection would.

    Returns {"counts": {kind: n}, "changes": [{row, field_name, column, kind,
    before, after}]}. `row` is the 1-based data row (the header and blank lines
    don't count). A cell fixed two ways gets two records, the second starting
    where the first ended. changes_path, if given, gets the same list as JSON.

    Raises ValueError for a file that isn't a CSV with a header row, or whose name
    column can't be found.
    """
    source = Path(input_path)
    if source.suffix.lower() in NOT_CSV:
        raise ValueError(
            f"Cleanup reads comma-separated files, not {source.suffix}. "
            "Extract a PDF or Excel file to CSV first."
        )
    if any(p and Path(p).resolve() == source.resolve() for p in (output_path, changes_path)):
        raise ValueError("The output must be a different file, so the original is kept.")

    encoding = _detect_encoding(input_path)
    with open(
        input_path, encoding="utf-8-sig" if encoding == "utf-8" else encoding, newline=""
    ) as fh:
        rows = list(csv.reader(fh))
    if not rows:
        raise ValueError(f"{source.name} is empty.")
    header, data = rows[0], rows[1:]
    roles = _column_roles(header, format_yaml, column_overrides)
    name_at = header.index(roles["name"]) if roles["name"] else None
    choices_at = header.index(roles["choices"]) if roles["choices"] else None
    type_at = header.index(roles["type"]) if roles["type"] else None

    changes = []
    row_number = 0
    for row in data:
        # pandas, which the converter reads with, skips blank lines.
        if not row or (len(row) == 1 and not row[0].strip()):
            continue
        row_number += 1
        field_name = row[name_at].strip() if name_at is not None and name_at < len(row) else ""
        field_type = (
            row[type_at].strip().lower() if type_at is not None and type_at < len(row) else ""
        )

        for i, original in enumerate(row):
            if i == name_at or not original:
                continue
            column = header[i] if i < len(header) else f"column {i + 1}"
            steps = [
                ("html", lambda v: _clean_cell(v, strip_html)),
                ("encoding", lambda v: _clean_cell(v, fix_encoding)),
            ]
            if i == choices_at and field_type not in _NOT_CHOICE_TYPES:
                steps.append(("enum", lambda v: fix_choices(v, *roles["separators"])))
            value = original
            for kind, step in steps:
                after = step(value)
                if after != value:
                    changes.append(
                        {
                            "row": row_number,
                            "field_name": field_name,
                            "column": column,
                            "kind": kind,
                            "before": value,
                            "after": after,
                        }
                    )
                    value = after
            row[i] = value

    with open(output_path, "w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows([header, *data])
    if changes_path:
        Path(changes_path).write_text(
            json.dumps(changes, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    counts = {kind: sum(c["kind"] == kind for c in changes) for kind in KINDS}
    print(
        f"Cleaned {row_number:,} rows: "
        + ", ".join(f"{n} {kind} change(s)" for kind, n in counts.items()),
        flush=True,
    )
    return {"counts": counts, "changes": changes}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", required=True, help="CSV data dictionary")
    ap.add_argument("--output", required=True, help="Where to write the cleaned CSV")
    ap.add_argument("--changes", default=None, help="Where to write every change as JSON")
    ap.add_argument("--format", default=None, help="Format YAML the file will be converted with")
    ap.add_argument(
        "--name-column", default=None, help="Column holding the variable names, if not the format's"
    )
    args = ap.parse_args()
    overrides = {"name": args.name_column} if args.name_column else None
    try:
        clean_rows(args.input, args.output, args.changes, args.format, overrides)
    except (OSError, ValueError, csv.Error, yaml.YAMLError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

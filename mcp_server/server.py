"""MCP server exposing the VLMD conversion pipeline as tools for an LLM agent.

Thin wrappers only — every tool here calls directly into the existing
vlmd_*.py step functions at the repo root (detect/excel/pdf/clean/convert/
lint/fixup/review/merge/interview). No pipeline logic is duplicated, only exposed, same
principle chat_pipeline.py's own docstring states for itself.

This server is stateless: every tool takes file paths in and/or out, exactly
like the functions it wraps. Conversation/session state belongs entirely in
whatever agent calls this server (see vlmd-app/services/ai-pipeline), not
here — keeps this a reusable toolbox for any future MCP client, not just one
specific chat product.

Every file-path argument is resolved on THIS server's filesystem, not the
caller's, and must lie under the data root, MCP_DATA_ROOT (default
work/mcp in the repo; /data in the Docker image, the volume this container
shares with the ai-pipeline chat agent). A relative path is taken relative to
the data root, and only merge_vlmd's output_dir may be the data root itself.
format_yaml arguments are the exception: they must be under
the repo's formats/ directory, and a relative one is taken relative to the
repo root (so "formats/generic-csv.yaml" works). Anything else is refused
with success=False, before any stage function runs, so a caller can't read
or write files outside those directories (issue #54). The server won't start
if the data root is the repo or one of its parents, since tools could then
read .env, or inside the repo anywhere but work/, since tools could then
rewrite the code, formats or prompts.

Standalone, networked service (streamable-http), not a stdio subprocess —
independently addressable (e.g. for local debugging via an MCP client or
MCP Inspector), not just from one caller. Run with:

    python -m mcp_server.server

Reads MCP_SERVER_HOST / MCP_SERVER_PORT from the environment (defaults
127.0.0.1:8090), so a server started on a laptop or shared host can't be
reached from other machines, and the MCP SDK's DNS-rebinding protection is on
(it only turns that on for a loopback host). The Docker image sets 0.0.0.0,
because the ai-pipeline container has to reach it across the compose or
cluster network; what keeps it private there is not publishing the port.
MCP_ALLOWED_HOSTS turns the Host-header checks on for other addresses; see
_transport_security below.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# Repo root (parent of this package) must be importable for `import
# vlmd_detect` etc. to work — true automatically when run as `python -m
# mcp_server.server` from the repo root, but set explicitly too so the
# server also works if started some other way (e.g. a container ENTRYPOINT
# that doesn't cd first).
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ConfigDict, with_config

# typing.TypedDict can't carry pydantic config before Python 3.12; CI runs 3.11.
from typing_extensions import TypedDict

mcp = MCPServer(
    name="vlmd-pipeline",
    instructions=(
        "Tools for converting a study data dictionary (CSV/Excel/PDF/Stata) "
        "into the HEAL VLMD schema: detect its format, convert it, validate "
        "the result, fix flagged fields with an LLM, and merge/write the "
        "final output. See the 'vlmd-conversion-skill' resource for the "
        "full conversational workflow this toolbox is meant to support."
    ),
)


def _ok(**fields: Any) -> dict:
    """Every tool returns a plain dict, never a bare 0/1/2 exit code —
    that's literally the bug this server exists to not repeat (see
    validate_vlmd/merge_vlmd below for the two places it mattered most)."""
    return {"success": True, **fields}


def _fail(error: str, **fields: Any) -> dict:
    return {"success": False, "error": error, **fields}


# ---------------------------------------------------------------------------
# Path confinement. Every path a caller passes goes through _data_file,
# _data_dir or _format_path before it reaches a stage function, so a caller
# (or a chat agent talked into it by text inside an uploaded file) can't read
# .env or write outside the data root. Pick by what the argument names, not by
# whether it is read or written: a file (in or out) takes _data_file, a
# directory takes _data_dir, and a format YAML takes _format_path.
# ---------------------------------------------------------------------------

# Read at import; tests monkeypatch it. work/ is the pipeline's gitignored
# scratch space, and unlike the repo root it holds no secrets.
DATA_ROOT = Path(os.environ.get("MCP_DATA_ROOT") or REPO_ROOT / "work" / "mcp").resolve()
FORMATS_DIR = (REPO_ROOT / "formats").resolve()


class PathNotAllowed(ValueError):
    """A tool argument named a path outside the directory it is confined to, or no path at all."""


def _confine(path: str, arg: str, root: Path, base: Path, *, may_be_root: bool = False) -> str:
    """Resolve `path` (relative to `base`) and return it if it lies under `root`.

    `root` is the directory the resolved path must end up inside; `base` is the
    directory a relative `path` is resolved from. They are the same directory for
    data paths. For a format YAML, `root` is formats/ but `base` is the repo root,
    because callers pass "formats/generic-csv.yaml" (what extract_pdf_table returns),
    which resolved from formats/ would become formats/formats/generic-csv.yaml.

    resolve() follows symlinks and collapses `..`, so neither can lead out of
    `root`. The stage function gets the resolved path, not the caller's string.
    A path that can't be resolved at all is refused the same way, so the tool
    still returns success=False rather than raising.

    Only a directory argument (`may_be_root`) may be `root` itself. A file argument
    must be strictly inside it, because some stages write a sibling of the file they
    are given (fixup's `{stem}.lint_filtered.json`, convert's
    `vlmd_encoding_fixes.json` beside output_lint), and a sibling of `root` is
    outside it.
    """
    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = base / p
        resolved = p.resolve()
    # ValueError: an embedded NUL; RuntimeError: "~nosuchuser"; OSError: e.g. a symlink loop.
    except (ValueError, RuntimeError, OSError) as e:
        raise PathNotAllowed(f"{arg}={path!r} isn't a usable path: {e}.") from e
    if not resolved.is_relative_to(root) or (resolved == root and not may_be_root):
        raise PathNotAllowed(
            f"{arg}={path!r} is not inside {root}. This server only reads and writes "
            f"files under that directory; pass a path to a file inside it."
        )
    return str(resolved)


def _data_file(path: str, arg: str) -> str:
    """A file the tool reads or writes: must be inside DATA_ROOT, never DATA_ROOT itself.

    Relative paths are relative to DATA_ROOT.
    """
    return _confine(path, arg, DATA_ROOT, DATA_ROOT)


def _data_dir(path: str, arg: str) -> str:
    """A directory: DATA_ROOT itself or a directory under it.

    Unlike _data_file, this accepts DATA_ROOT, since a tool writes files into a
    directory rather than beside it. Relative paths are relative to DATA_ROOT.
    """
    return _confine(path, arg, DATA_ROOT, DATA_ROOT, may_be_root=True)


def _format_path(path: str, arg: str) -> str:
    """A format YAML: must be under formats/; relative paths are relative to the repo root."""
    return _confine(path, arg, FORMATS_DIR, REPO_ROOT)


# ---------------------------------------------------------------------------
# File info — the one piece of introspection that genuinely doesn't exist
# anywhere else in the codebase (confirmed: no os.path.getsize/Path.stat()
# call anywhere in the vlmd_*.py modules).
# ---------------------------------------------------------------------------


@mcp.tool()
def get_file_info(file_path: str) -> dict:
    """Get basic facts about an uploaded file: size in bytes and extension.

    Call this for simple questions like "how big is this file?" or "what
    kind of file is this?" before running any other tool. For row/column
    counts, column names, or a sample of the data, use detect_format
    instead — it already computes all of that as part of format detection.
    """
    try:
        file_path = _data_file(file_path, "file_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    p = Path(file_path)
    if not p.exists():
        return _fail(f"No file at {file_path}")
    stat = p.stat()
    return _ok(
        path=str(p),
        size_bytes=stat.st_size,
        extension=p.suffix.lower(),
        name=p.name,
    )


# ---------------------------------------------------------------------------
# Detect
# ---------------------------------------------------------------------------


@mcp.tool()
def detect_format(file_path: str, llm_fallback: bool = True) -> dict:
    """Detect what format a data dictionary file is in (e.g. REDCap, Stata,
    a known HEAL study format, or something unrecognized).

    This is normally the FIRST tool to call on a newly uploaded file. Its
    result already includes row_count, column_count, columns (the full list
    of column names), and sample_rows (the first 5 rows as dicts) — so it
    also answers side questions like "how many rows/columns does this file
    have?" or "what columns are in it?" without any other tool call. Re-use
    the result you already have from an earlier call in this conversation
    instead of calling this again for the same file.

    If llm_fallback is True (default) and no rule-based format matches
    confidently, an LLM proposes a column mapping (returned as
    proposed_mapping/column_explanations) — present this to the user for
    confirmation before calling save_format_mapping or convert_to_vlmd with
    it.

    Returns: format_name (str|None — None means unrecognized), confidence
    (0-1), method ("extension"|"rule_based"|"llm"|"unknown"), reasoning,
    format_yaml_path (str|None — pass this straight to convert_to_vlmd when
    set), row_count, column_count, columns, sample_rows, scores, ambiguous,
    mapping, and when method=="llm": proposed_mapping, column_explanations.

    mapping is {name, description, title, type, section}, each the source
    column a conversion would read, or null: from the matched format, else
    from the proposed mapping, else from what generic-csv recognizes. All
    null for a Stata file.

    column_roles says where each other column goes: "choices", "minimum",
    "maximum", "type_detail", "ordering", "link", "kept" (under custom),
    "not_carried" (left out of the output) or "also:<key>".
    """
    from vlmd_detect import detect

    try:
        file_path = _data_file(file_path, "file_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    result = detect(file_path, llm_fallback=llm_fallback)
    return _ok(**result)


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------


@mcp.tool()
def list_excel_sheets(xlsx_path: str) -> dict:
    """List every sheet in an Excel workbook with its row/column count.

    Call this before extract_excel_sheet when a workbook has more than one
    sheet, so the user can confirm which one to use (or answer "how many
    sheets does this have?"). Read-only — doesn't modify or extract anything.
    """
    from vlmd_excel import list_sheets

    try:
        xlsx_path = _data_file(xlsx_path, "xlsx_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    sheets = list_sheets(xlsx_path)
    return _ok(
        sheets=[
            {"name": name, "row_count": rows, "column_count": cols} for name, rows, cols in sheets
        ]
    )


@mcp.tool()
def extract_excel_sheet(xlsx_path: str, output_csv: str, sheet_name: str | None = None) -> dict:
    """Extract one sheet of an Excel workbook to a CSV file, so it can flow
    through detect_format/convert_to_vlmd like any other CSV.

    If sheet_name is omitted and the workbook has multiple sheets, the
    largest sheet (by row x column count) is picked automatically — call
    list_excel_sheets first and ask the user to confirm if that default
    might be wrong for this file.
    """
    from vlmd_excel import extract

    try:
        xlsx_path = _data_file(xlsx_path, "xlsx_path")
        output_csv = _data_file(output_csv, "output_csv")
    except PathNotAllowed as e:
        return _fail(str(e))
    rc = extract(xlsx_path, output_csv, sheet_name=sheet_name)
    if rc != 0:
        return _fail(
            "Could not extract a sheet — check the file has at least one "
            "non-empty sheet with a header row, and that sheet_name (if "
            "given) actually exists in this workbook."
        )
    return _ok(output_csv=output_csv)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


@mcp.tool()
def extract_pdf_table(pdf_path: str, output_csv: str) -> dict:
    """Extract a data dictionary's variable table out of a PDF into a CSV,
    using an LLM to parse each page's table structure. Can take a while for
    multi-page PDFs.

    USER APPROVAL REQUIRED: this sends the PDF's pages to an AI model. Tell
    the user that, ask whether it's OK, and wait for their answer before
    calling it.

    The resulting CSV always uses the generic-csv column shape (name, label,
    choices, section) — pass format_yaml="formats/generic-csv.yaml" to
    convert_to_vlmd afterward rather than running detect_format on it (format
    detection on an already-known-shape file is redundant).
    """
    from vlmd_pdf import extract

    try:
        pdf_path = _data_file(pdf_path, "pdf_path")
        output_csv = _data_file(output_csv, "output_csv")
    except PathNotAllowed as e:
        return _fail(str(e))
    rc = extract(pdf_path, output_csv)
    if rc != 0:
        return _fail(
            "Could not extract a usable table from this PDF — it may not "
            "contain a recognizable variable table, or pdfplumber couldn't "
            "read it."
        )
    return _ok(output_csv=output_csv, format_yaml="formats/generic-csv.yaml")


# ---------------------------------------------------------------------------
# Clean
# ---------------------------------------------------------------------------

# A tool result goes into the calling agent's context, and one rich-text cell can run to
# thousands of characters, so the reply shows a sample; changes_path has everything.
CHANGES_SHOWN = 50
CHARS_SHOWN = 300


def _clip(text: str) -> str:
    return text if len(text) <= CHARS_SHOWN else text[:CHARS_SHOWN] + "..."


@mcp.tool()
def clean_rows(input_path: str, output_path: str) -> dict:
    """Clean a CSV data dictionary's rows without an LLM: remove HTML markup,
    repair mojibake and smart quotes, and fix the punctuation of choice lists.
    No word of a description is changed, and variable names are left alone.

    Writes a copy to output_path with the same columns; the input is not
    modified. Show the user what changed and ask before converting the cleaned
    copy instead of their original. For an Excel or PDF file, extract it to CSV
    first.

    Returns: output_path, counts ({encoding, html, enum}: changes of each
    kind), changes (up to 50 of {row, field_name, column, kind, before, after},
    row being the 1-based data row and long text cut off), truncated (bool),
    changes_path (JSON file with every change in full).
    """
    from csv import Error as CsvError

    from vlmd_clean import clean_rows as clean

    try:
        input_path = _data_file(input_path, "input_path")
        output_path = _data_file(output_path, "output_path")
        out = Path(output_path)
        changes_path = _data_file(str(out.with_name(f"{out.stem}.changes.json")), "output_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    try:
        result = clean(input_path, output_path, changes_path)
    except (OSError, ValueError, CsvError) as e:
        return _fail(f"Could not clean this file: {e}")
    changes = result["changes"]
    return _ok(
        output_path=output_path,
        counts=result["counts"],
        changes=[
            {**c, "before": _clip(c["before"]), "after": _clip(c["after"])}
            for c in changes[:CHANGES_SHOWN]
        ],
        truncated=len(changes) > CHANGES_SHOWN,
        changes_path=changes_path,
    )


# ---------------------------------------------------------------------------
# Convert
# ---------------------------------------------------------------------------


@mcp.tool()
def convert_to_vlmd(
    input_path: str,
    format_yaml: str,
    output_fields: str,
    output_lint: str,
    column_overrides: dict | None = None,
) -> dict:
    """Convert a data dictionary file to VLMD fields using a confirmed format
    mapping (a format_yaml path — from detect_format's format_yaml_path, or
    from save_format_mapping if the format was unrecognized and a mapping
    was just confirmed with the user).

    Writes output_fields (the VLMD field records) and output_lint (fields
    flagged for LLM review — missing/too-short descriptions, unrecognized
    types, encoding corruption). ALWAYS call validate_vlmd on output_fields
    right after this, even if output_lint is empty — convert_to_vlmd's own
    success only means "a name column was found for every row," not that
    the output is schema-valid.

    column_overrides changes which source columns are read, for this conversion
    only: an object with any of the keys name, description, title, type and
    section (as in detect_format's mapping), each a column name of the file or
    null for none. Pass only columns the user chose. For a file with no
    recognized format, use format_yaml="formats/generic-csv.yaml" with the
    overrides. An unknown key or column fails the call.
    """
    from vlmd_convert import ColumnOverrideError, convert

    try:
        input_path = _data_file(input_path, "input_path")
        format_yaml = _format_path(format_yaml, "format_yaml")
        output_fields = _data_file(output_fields, "output_fields")
        output_lint = _data_file(output_lint, "output_lint")
    except PathNotAllowed as e:
        return _fail(str(e))
    try:
        rc = convert(input_path, format_yaml, output_fields, output_lint, column_overrides)
    except ColumnOverrideError as e:
        return _fail(str(e))
    if rc != 0:
        return _fail(
            "Conversion failed — the format mapping doesn't identify a "
            "name column for this file's rows, so there's nothing to build "
            "a field from. Check the mapping's name_column against this "
            "file's actual columns."
        )
    import json

    lint_records = json.loads(Path(output_lint).read_text(encoding="utf-8"))
    return _ok(
        output_fields=output_fields,
        output_lint=output_lint,
        flagged_field_count=len(lint_records),
    )


# ---------------------------------------------------------------------------
# Validate — THE fix for "solidify the linting": a structured, impossible-
# to-silently-discard result, where the old code path computed this and
# then never read it.
# ---------------------------------------------------------------------------


@mcp.tool()
def validate_vlmd(
    fields_path: str, report_path: str, title: str = "HEAL Study Data Dictionary"
) -> dict:
    """Validate a VLMD fields JSON file against the HEAL VLMD schema.

    fields_path must be a bare list of fields, such as convert_to_vlmd's
    output_fields. Don't pass merge_vlmd's .vlmd.json here: that is a whole
    document, not a field list, and would be reported invalid. merge_vlmd
    validates the final document itself and returns valid/errors.

    YOU MUST CALL THIS before telling the user a conversion succeeded, and
    read merge_vlmd's valid/errors after the final write — never say "done"
    without having looked at a real valid=True/False result from this tool
    or from merge_vlmd.

    Returns: valid (bool), error_count (int), errors (list of error strings,
    truncated to 10), truncated (bool — True if there were more than 10),
    report_path (where the full untruncated report was written).
    """
    from vlmd_lint import lint
    from vlmd_merge import format_validation_error

    try:
        fields_path = _data_file(fields_path, "fields_path")
        report_path = _data_file(report_path, "report_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    rc = lint(fields_path, report_path, title)
    if rc == 1:
        # lint() returns 1 without writing report_path when the validator itself
        # can't run, so any report there is stale. Never read it as a result.
        return _fail(
            "The schema validator could not run (see the server log), so this "
            "file has NOT been validated. Don't treat it as valid or invalid.",
            valid=False,
        )
    import json

    report = json.loads(Path(report_path).read_text(encoding="utf-8"))
    errors = [format_validation_error(e) for e in report.get("errors", [])]
    return _ok(
        valid=(rc == 0),
        error_count=len(errors),
        errors=errors[:10],
        truncated=len(errors) > 10,
        report_path=report_path,
    )


# ---------------------------------------------------------------------------
# Fixup
# ---------------------------------------------------------------------------


@mcp.tool()
def fixup_flagged_fields(
    lint_path: str,
    output_path: str,
    checkpoint_path: str,
    format_yaml: str | None = None,
    excluded_columns: list[str] | None = None,
    column_overrides: dict | None = None,
) -> dict:
    """Send fields flagged by convert_to_vlmd (missing/short descriptions,
    unrecognized types, encoding issues) to an LLM to fix, using nearby
    source-row context.

    USER APPROVAL REQUIRED: this sends the user's data to an LLM. If your
    client already asks the user to approve tool calls, don't also ask in
    text; otherwise ask first and wait for the answer. Either way, tell the
    user which source columns will be sent as LLM context (derive this from
    the lint records' source_row keys, filtered to what the format mapping
    actually uses) and which you are leaving out through excluded_columns
    (e.g. for PII), so they can correct the choice.

    Pass the format_yaml and column_overrides you gave convert_to_vlmd: only
    the columns they read (and the format's custom columns) are sent as
    context, so without the overrides the columns the user chose are left out.

    Resumable: safe to retry after a failure, re-run with the same
    checkpoint_path to pick up where it left off rather than starting over.

    Returns: output_path (fixed field records, ready for merge_vlmd's
    fixes_path argument), fixed_count.
    """
    # Checked before importing vlmd_fixup, which loads tiktoken (a download on a cold cache).
    try:
        lint_path = _data_file(lint_path, "lint_path")
        output_path = _data_file(output_path, "output_path")
        checkpoint_path = _data_file(checkpoint_path, "checkpoint_path")
        if format_yaml:
            format_yaml = _format_path(format_yaml, "format_yaml")
    except PathNotAllowed as e:
        return _fail(str(e))

    # Agents sometimes retype a path with "_" where a "/" belongs. Accept that slip when
    # exactly one file matches; otherwise say what's wrong so the agent can retry.
    if not Path(lint_path).is_file():
        flat = lint_path.replace("/", "_")
        matches = [
            p
            for p in DATA_ROOT.rglob("*.json")
            if str(p).replace("/", "_") == flat and p.resolve().is_relative_to(DATA_ROOT)
        ]
        if len(matches) != 1:
            return _fail(
                f"lint_path does not exist: {lint_path}. Pass the output_lint path exactly "
                "as you gave it to convert_to_vlmd."
            )
        lint_path = str(matches[0])

    from llm_client import DEFAULT_MODEL
    from vlmd_fixup import fixup

    fixup_input = lint_path
    if excluded_columns:
        import json

        # Filter into a copy next to output_path; the caller's lint file stays
        # intact so a later call can exclude a different set of columns.
        records = json.loads(Path(lint_path).read_text(encoding="utf-8"))
        for rec in records:
            sr = rec.get("source_row") or {}
            rec["source_row"] = {k: v for k, v in sr.items() if k not in excluded_columns}
        out = Path(output_path)
        filtered = out.with_name(f"{out.stem}.lint_filtered.json")
        filtered.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        fixup_input = str(filtered)

    rc = fixup(
        fixup_input,
        output_path,
        checkpoint_path,
        format_yaml,
        DEFAULT_MODEL,
        column_overrides=column_overrides,
    )
    if rc != 0:
        return _fail(
            "Fixup hit an unrecoverable error on one chunk — check the checkpoint file and retry."
        )
    import json

    fixed = json.loads(Path(output_path).read_text(encoding="utf-8"))
    return _ok(output_path=output_path, fixed_count=len(fixed))


# ---------------------------------------------------------------------------
# Review — a person's decisions on the flagged fields
# ---------------------------------------------------------------------------


@mcp.tool()
def list_flagged_fields(
    lint_path: str, fixes_path: str | None = None, offset: int = 0, limit: int | None = None
) -> dict:
    """List the fields convert_to_vlmd flagged, with what the LLM proposes for each.

    lint_path is convert_to_vlmd's output_lint; fixes_path, if the AI fix has
    run, is fixup_flagged_fields' output_path. Use it to show the user what the
    AI would change before anything is written.

    If you are a chat agent, pass limit=50: a large dictionary can flag
    thousands of fields, and all of them would fill your context. Summarize
    from total, issue_counts and the first page rather than reading every
    page. Without limit, every field from offset is returned, which is what a
    client application's review screen needs.

    Returns: fields, a list of {name, issues, current (the converted field),
    proposed ({property: {before, after}}, empty when the AI changed nothing)};
    total (how many fields are flagged); issue_counts ({issue: fields with it},
    over every field, not only this page); next_offset (pass it as offset for the
    next page, or null after the last one, and always null without limit).
    """
    from vlmd_review import list_flagged_fields as list_fields

    try:
        lint_path = _data_file(lint_path, "lint_path")
        if fixes_path:
            fixes_path = _data_file(fixes_path, "fixes_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    if not isinstance(offset, int) or offset < 0:
        return _fail("offset must be a whole number, 0 or more.")
    if limit is not None and (not isinstance(limit, int) or limit < 1):
        return _fail("limit must be a whole number, 1 or more, or left out for every field.")
    try:
        fields = list_fields(lint_path, fixes_path or None)
    except (OSError, ValueError) as e:
        return _fail(str(e))
    # Every field whole, with its description and enumLabels, could fill an agent's context
    # on a large dictionary, so an agent asks for a page. The default is every field, since
    # vlmd-app builds its review screen from one call and, through apply_corrections, would
    # silently drop the AI fixes for any field the reply left out. That leaves the agent's
    # protection to the model following skill.md (#177). limit caps only this reply: every
    # stage reads and writes whole files, and total and issue_counts count every field.
    end = len(fields) if limit is None else offset + limit
    from collections import Counter

    return _ok(
        fields=fields[offset:end],
        total=len(fields),
        issue_counts=dict(Counter(i for f in fields for i in f["issues"])),
        next_offset=end if end < len(fields) else None,
    )


@mcp.tool()
def apply_corrections(
    converted_path: str,
    output_path: str,
    corrections: list[dict],
    fixes_path: str | None = None,
) -> dict:
    """FOR THE CLIENT APPLICATION, NOT THE CHAT MODEL. Do not call this tool.

    It records what a person submitted on a review screen, and it is the one
    way a description or title can change, so its arguments must come from the
    person and never from a model. An application offering these tools to a
    model should leave this one out.

    converted_path is convert_to_vlmd's output_fields and fixes_path is
    fixup_flagged_fields' output_path. corrections is a list of {name, action:
    "accept"|"reject"|"edit", values: {property: value}}, values only for edit;
    an empty value removes the property (description is kept, as ""). Writes at
    output_path a fixes file for merge_vlmd's fixes_path holding only the
    accepted AI fixes and the person's edits, which win. Send every correction
    each time: the file is replaced. If you read list_flagged_fields a page at
    a time (limit), collect the person's decisions from every page first.

    Returns: output_path, applied ([{name, key, before, after, stage}], stage
    "ai-fix" or "user-correction"), rejected ([{name, reason}]: corrections that
    couldn't be used, such as an unknown name; the rest still apply), valid,
    error_count, errors (up to 10, for the fields with these fixes applied),
    truncated, log_path (what was applied and declined).
    """
    from vlmd_review import apply_corrections as apply

    try:
        converted_path = _data_file(converted_path, "converted_path")
        output_path = _data_file(output_path, "output_path")
        if fixes_path:
            fixes_path = _data_file(fixes_path, "fixes_path")
        out = Path(output_path)
        log_path = _data_file(str(out.with_name(f"{out.stem}.log.json")), "output_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    try:
        result = apply(converted_path, output_path, corrections, fixes_path or None, log_path)
    except (OSError, ValueError, KeyError) as e:
        return _fail(f"Could not apply the corrections: {e}")
    errors = result["errors"]
    return _ok(
        output_path=output_path,
        applied=result["applied"],
        rejected=result["rejected"],
        valid=result["valid"],
        error_count=len(errors),
        errors=errors[:10],
        truncated=len(errors) > 10,
        log_path=log_path,
    )


# ---------------------------------------------------------------------------
# Merge — final write, and the SECOND place a real validation result used
# to be silently discarded (chat_pipeline.py called merge(..., validate=True)
# but never looked at the return code).
# ---------------------------------------------------------------------------


@mcp.tool()
def merge_vlmd(
    converted_path: str,
    output_dir: str,
    hdp_id: str,
    appl_id: str,
    title: str,
    format_name: str,
    fixes_path: str | None = None,
    study_label: str = "DataDictionary",
    file_stem: str | None = None,
    input_filename: str | None = None,
) -> dict:
    """Merge any LLM fixes onto the converted fields and write the final
    VLMD output (.vlmd.json, .vlmd.csv, metadata.yaml) to output_dir.

    USER APPROVAL REQUIRED: this is the final write. Same rule as
    fixup_flagged_fields: if your client already asks the user to approve tool
    calls, don't also ask in text; otherwise ask first and wait.

    Always re-validates the final merged document. valid=False in the
    return means the final document is NOT schema-valid even though files
    were written (for inspection) — you MUST tell the user this plainly and
    explain what to fix; never describe this as a successful conversion.
    This is the other half of "solidify the linting," alongside
    validate_vlmd — this tool's own internal validation used to be computed
    and then thrown away by the caller.

    Returns: valid (bool), error_count (int), errors (list of error strings,
    truncated to 10), truncated (bool), output_dir, json_path, csv_path.
    """
    from vlmd_merge import merge, output_stem

    try:
        converted_path = _data_file(converted_path, "converted_path")
        output_dir = _data_dir(output_dir, "output_dir")
        if fixes_path:
            fixes_path = _data_file(fixes_path, "fixes_path")
    except PathNotAllowed as e:
        return _fail(str(e))
    # merge() names its files {stem}.vlmd.json/.csv in output_dir, and the stem
    # comes from caller-supplied strings, so a "/" or ".." in them would escape it.
    stem = output_stem(appl_id, study_label, file_stem)
    if Path(stem).name != stem or stem in ("", ".", "..") or "\x00" in stem:
        return _fail(
            f"The output file name {stem!r} (from appl_id, study_label or file_stem) "
            "must be a plain file name, without '/', '..' or a NUL character."
        )

    errors: list[str] = []
    rc = merge(
        converted_path,
        fixes_path,
        output_dir,
        hdp_id,
        appl_id,
        title,
        study_label,
        format_name,
        validate=True,
        file_stem=file_stem,
        input_filename=input_filename,
        errors_out=errors,
    )
    out = Path(output_dir)
    return _ok(
        valid=(rc == 0),
        error_count=len(errors),
        errors=errors[:10],
        truncated=len(errors) > 10,
        output_dir=output_dir,
        json_path=str(out / f"{stem}.vlmd.json"),
        csv_path=str(out / f"{stem}.vlmd.csv"),
    )


# ---------------------------------------------------------------------------
# Save a confirmed format mapping
# ---------------------------------------------------------------------------


# The shape of save_format_mapping's `mapping`: detection's proposed_mapping,
# as vlmd_interview.check_mapping accepts it. Typed so that the tool's input
# schema shows the model the shape instead of an untyped object. extra="forbid"
# because pydantic would otherwise drop an unknown key before
# check_mapping could reject it, the silent loss #144 is about.
_FORBID = ConfigDict(extra="forbid")


@with_config(_FORBID)
class _TypeMapping(TypedDict, total=False):
    source_column: str | None
    lookup: dict[str, str]


@with_config(_FORBID)
class _EnumOrdered(TypedDict, total=False):
    source_column: str | None
    trigger_values: list[str]


@with_config(_FORBID)
class _Section(TypedDict, total=False):
    primary_column: str | None
    fallback_column: str | None


@with_config(_FORBID)
class _Levels(TypedDict, total=False):
    source_column: str | None
    format: str
    pair_separator: str
    choice_separator: str


@with_config(_FORBID)
class FormatMapping(TypedDict, total=False):
    """Which source column feeds each VLMD property: detect_format's proposed_mapping."""

    name_column: str
    description_column: str | None
    title_column: str | None
    type_mapping: _TypeMapping | None
    enum_ordered: _EnumOrdered | None
    section: _Section | None
    levels: _Levels | None
    minimum_column: str | None
    maximum_column: str | None
    value_labels_column: str | None
    related_concepts: list[Any]
    custom_columns: list[str]
    capture_unmapped_as_custom: bool
    input_reader: str


@mcp.tool()
def save_format_mapping(
    applid: str,
    mapping: FormatMapping,
    hdp_id: str = "",
    source_file: str = "",
    columns: list[str] | None = None,
) -> dict:
    """Save a confirmed column mapping (from detect_format's proposed_mapping,
    after the user has reviewed and approved it) as a reusable format YAML,
    so this study's format is recognized automatically next time.

    Only call this after the user has explicitly confirmed the proposed
    mapping is correct — never save an unconfirmed guess. Refuses an applid
    that already has a format YAML, built-in or saved: this tool never
    replaces one.

    Pass the mapping in exactly proposed_mapping's shape: nested settings
    (type_mapping, section, levels, enum_ordered) are objects, not column
    names, and every key the user confirmed must be in it. Pass `columns` (the
    file's column names, from detect_format) so a misspelled column is caught.
    A mapping with a problem is not saved: the error lists every problem, so
    correct the mapping and call again rather than falling back to another
    format.

    Returns: format_yaml (the saved path — pass this to convert_to_vlmd).
    """
    from vlmd_interview import save_format

    try:
        path = save_format(
            applid,
            dict(mapping),
            hdp_id=hdp_id,
            source_file=source_file,
            columns=columns,
            replace_saved=False,
        )
    except ValueError as e:  # an unsafe applid, a mapping with problems, or an existing YAML
        return _fail(str(e))
    return _ok(format_yaml=path)


# ---------------------------------------------------------------------------
# Skill — the conversational-workflow instructions, delivered as an MCP
# resource (not a bare file path the agent has to separately know about).
# Content drafted alongside the chat agent that consumes it (Phase 2).
# ---------------------------------------------------------------------------


@mcp.resource("skill://vlmd-conversion")
def vlmd_conversion_skill() -> str:
    """The system-prompt-style instructions for conversationally driving
    this toolbox end to end."""
    return (Path(__file__).parent / "skill.md").read_text(encoding="utf-8")


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _transport_security(host: str) -> TransportSecuritySettings | None:
    """Host-header checks (DNS-rebinding protection) from MCP_ALLOWED_HOSTS, if it is set.

    MCP_ALLOWED_HOSTS is a comma-separated list of Host header values, "name:*" meaning
    any port, e.g. "mcp-server:*,localhost:*". Unset, this returns None and the SDK
    decides: it checks for localhost on a loopback host and checks nothing otherwise.
    The Docker image doesn't set it, because the name callers use depends on the
    deployment (vlmd-app's Helm Service is named after the release).
    """
    allowed = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if allowed:
        # Browser pages served from a listed name may call the tools (MCP Inspector at
        # http://localhost:6274 for "localhost:*"), as the SDK's loopback defaults allow;
        # pages on any other site get 403. Server-to-server clients send no Origin.
        origins = [f"{scheme}://{h}" for h in allowed for scheme in ("http", "https")]
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=allowed, allowed_origins=origins
        )
    if host not in LOOPBACK_HOSTS:
        print(
            f"WARNING: listening on {host} without Host-header checks; set MCP_ALLOWED_HOSTS "
            "to the host names callers use to turn them on.",
            file=sys.stderr,
            flush=True,
        )
    return None


def _check_data_root() -> None:
    """Refuse a data root that holds the repo or lies in its code, such as "/", "." or "prompts".

    Confinement keeps tools inside DATA_ROOT, so a root at or above the repo would let
    them read .env (the LLM credentials), and a root inside it would let them rewrite
    what the server runs: the code, the format YAMLs or the LLM prompts. Inside the
    repo, only work/ is allowed, the pipeline's gitignored scratch space.
    """
    if REPO_ROOT.is_relative_to(DATA_ROOT):
        raise SystemExit(
            f"ERROR: MCP_DATA_ROOT={DATA_ROOT} contains this repository ({REPO_ROOT}), "
            "including its .env, so tools could read the credentials. Point it at a "
            "directory for uploaded files only, such as the default work/mcp."
        )
    if DATA_ROOT.is_relative_to(REPO_ROOT) and not DATA_ROOT.is_relative_to(REPO_ROOT / "work"):
        raise SystemExit(
            f"ERROR: MCP_DATA_ROOT={DATA_ROOT} is inside this repository ({REPO_ROOT}) "
            "but not under its work/ directory, so tools could overwrite the code, "
            "formats or prompts the server uses. Point it at a directory under work/, "
            "such as the default work/mcp, or outside the repository."
        )


def main() -> None:
    host = os.environ.get("MCP_SERVER_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_SERVER_PORT", "8090"))
    _check_data_root()
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    print(f"Serving files under {DATA_ROOT} on http://{host}:{port}/mcp", flush=True)
    mcp.run(
        transport="streamable-http",
        host=host,
        port=port,
        streamable_http_path="/mcp",
        transport_security=_transport_security(host),
    )


if __name__ == "__main__":
    main()

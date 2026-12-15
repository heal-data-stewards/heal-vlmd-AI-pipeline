"""Cut a small, targeted excerpt out of a local data dictionary for use as a fixture.

Whole dictionaries are never committed. An excerpt keeps the rows that show the problem
(for example every slider row, plus a few ordinary ones) and the header. Where each
fixture came from is recorded in sources.local.yaml, which is gitignored: it holds your
local paths, the source hash, the sheet and the row selection.

    python tests/suite/build_fixtures.py extract --case redcap-slider-minimal \\
        --source ~/dds/Project_DataDictionary.csv --first 3 \\
        --match 'Field Type=^slider$'
    python tests/suite/build_fixtures.py extract --case multi-sheet-ndar \\
        --source ~/dds/ndar.xlsx --sheet ndar_subject01_def --sheet phq01_definitions --first 12
    python tests/suite/build_fixtures.py extract --case pdf-qualtrics \\
        --source ~/dds/codebook.pdf --pages 3-5
    python tests/suite/build_fixtures.py list
    python tests/suite/build_fixtures.py rebuild [--case ID]

Redaction: emails, phone numbers and URLs in any CSV or xlsx cell or sheet name are always
replaced with placeholders, and `--redact 'REGEX=>REPLACEMENT'` (repeatable) adds more, e.g.
for people's names. The patterns are recorded in sources.local.yaml, so `rebuild` applies them
again. PDF pages are copied unchanged, with no redaction, so `--redact` is refused for a PDF:
pick pages without names or contact details. Check every new excerpt for names and contact
details by eye as well.

Row selection (all optional, combined, kept in source order; `--first 0` selects nothing):
    --first N         the first N data rows (default 10)
    --rows 3,7,10-12  1-based data-row numbers (the row after the header is 1)
    --match COL=RE    rows where column COL (or `*` for any) matches regex RE;
                      at most --max-match (default 10) rows per --match
    --header-row N    1-based header row, for sheets with title rows above it (default 1);
                      the rows above the header are copied as-is
"""

import argparse
import csv
import datetime
import hashlib
import io
import re
import sys
from pathlib import Path

import suite_lib
import yaml


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_rows(spec: str) -> set[int]:
    out: set[int] = set()
    for part in filter(None, (p.strip() for p in spec.split(","))):
        lo, _, hi = part.partition("-")
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


DEFAULT_REDACTIONS = [
    (r"[\w.+-]+@[\w-]+\.[\w.-]+", "redacted@example.org"),
    (r"\(?\b\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b", "000-000-0000"),
    (r"https?://[^\s\"'<>)]+", "https://example.org/redacted"),
]


def redact(rows: list[list[str]], extra: list[str]) -> list[list[str]]:
    rules = list(DEFAULT_REDACTIONS)
    for spec in extra:
        pattern, sep, repl = spec.partition("=>")
        if not sep:
            sys.exit(f"--redact needs REGEX=>REPLACEMENT, got {spec!r}")
        rules.append((pattern, repl))
    compiled = [(re.compile(p), r) for p, r in rules]

    def clean(cell: str) -> str:
        for rx, repl in compiled:
            cell = rx.sub(repl, cell)
        return cell

    return [[clean(c) for c in r] for r in rows]


def select_rows(rows: list[list[str]], args: dict, sheet: str | None = None) -> list[list[str]]:
    """Return preamble + header + the selected data rows of one table (list of string rows).

    `sheet` is the workbook sheet the table came from, named in error messages."""
    hdr_i = args.get("header_row", 1) - 1
    if hdr_i >= len(rows):
        return redact(rows, args.get("redact", []))
    header, body = rows[hdr_i], rows[hdr_i + 1 :]
    keep: set[int] = set(range(1, args.get("first", 10) + 1))
    keep |= _parse_rows(args.get("rows", ""))
    for m in args.get("match", []):
        col, _, pattern = m.partition("=")
        rx = re.compile(pattern)
        if col != "*" and col not in header:
            # --header-row and --match apply to every copied sheet; pass --sheet to pick
            # the sheets that have this column.
            of_sheet = f" of sheet {sheet!r}" if sheet is not None else ""
            sys.exit(
                f"--match column {col!r} is not in the header{of_sheet}"
                f" (row {hdr_i + 1}); its columns are: {header}"
            )
        idx = None if col == "*" else header.index(col)
        hits = [
            n
            for n, r in enumerate(body, 1)
            if (any(rx.search(c) for c in r) if idx is None else idx < len(r) and rx.search(r[idx]))
        ]
        keep |= set(hits[: args.get("max_match", 10)])
    picked = rows[: hdr_i + 1] + [r for n, r in enumerate(body, 1) if n in keep]
    return redact(picked, args.get("redact", []))


def _read_text(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
        return text, "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def extract_delimited(src: Path, dest: Path, args: dict) -> None:
    text, enc = _read_text(src)
    text = text.lstrip("﻿")
    delim = "\t" if src.suffix.lower() == ".tab" else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    buf = io.StringIO()
    csv.writer(buf, delimiter=delim, lineterminator="\n").writerows(select_rows(rows, args))
    dest.write_bytes(buf.getvalue().encode(enc))


def extract_xlsx(src: Path, dest: Path, args: dict) -> None:
    import openpyxl

    wb = openpyxl.load_workbook(src, data_only=True)
    out = openpyxl.Workbook()
    out.remove(out.active)
    wanted = args.get("sheets") or wb.sheetnames
    for name in wanted:
        if name not in wb.sheetnames:
            sys.exit(f"no sheet {name!r} in {src.name}; sheets are: {wb.sheetnames}")
        ws = wb[name]
        rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
        new = out.create_sheet(_sheet_title(name, args.get("redact", [])))
        if new.title != name:
            print(f"sheet {name!r} is {new.title!r} in the excerpt; use that name for `sheet:`")
        new.sheet_state = ws.sheet_state
        for r in select_rows(rows, args, sheet=name):
            new.append(r)
    if all(ws.sheet_state != "visible" for ws in out.worksheets):
        # A workbook needs a visible sheet: openpyxl won't save one whose only sheet is
        # hidden, and Excel won't open one with none showing.
        out.worksheets[0].sheet_state = "visible"
        print(f"every copied sheet was hidden; sheet {out.worksheets[0].title!r} is now visible")
    out.save(dest)


def _sheet_title(name: str, extra: list[str]) -> str:
    """A sheet name with the same redaction as the cells, cut down to what Excel allows
    (at most 31 characters, none of []:*?/\\)."""
    return re.sub(r"[\[\]:*?/\\]", "_", redact([[name]], extra)[0][0])[:31]


def extract_pdf(src: Path, dest: Path, args: dict) -> None:
    from pypdf import PdfReader, PdfWriter

    if args.get("redact"):
        # pypdf copies a page's content stream as-is; rewriting text inside it isn't reliable,
        # so a pattern would be recorded but nothing on the page replaced.
        sys.exit(
            "--redact can't be applied to a PDF: its pages are copied unchanged. "
            "Choose pages without names or contact details."
        )
    pages = sorted(_parse_rows(args.get("pages", "")))
    if not pages:
        sys.exit("a PDF excerpt needs --pages, e.g. --pages 3-5")
    reader, writer = PdfReader(str(src)), PdfWriter()
    bad = [n for n in pages if not 1 <= n <= len(reader.pages)]
    if bad:
        sys.exit(f"--pages {bad} out of range: {src.name} has {len(reader.pages)} pages")
    for n in pages:
        writer.add_page(reader.pages[n - 1])
    with dest.open("wb") as f:
        writer.write(f)


def build(case_id: str, source: Path, args: dict) -> Path:
    suffix = source.suffix.lower()
    dest_dir = suite_lib.SUITE_DIR / "fixtures" / case_id
    dest = dest_dir / ("input" + suffix)
    if suffix not in (".csv", ".tab", ".xlsx", ".pdf"):
        sys.exit(f"don't know how to excerpt a {suffix} file")
    dest_dir.mkdir(parents=True, exist_ok=True)
    if suffix in (".csv", ".tab"):
        extract_delimited(source, dest, args)
    elif suffix == ".xlsx":
        extract_xlsx(source, dest, args)
    elif suffix == ".pdf":
        extract_pdf(source, dest, args)
    return dest


def _load_sources() -> dict:
    if suite_lib.SOURCES_LOCAL.exists():
        return yaml.safe_load(suite_lib.SOURCES_LOCAL.read_text(encoding="utf-8")) or {}
    return {}


def _save_sources(sources: dict) -> None:
    suite_lib.SOURCES_LOCAL.write_text(
        "# Local only (gitignored): where each fixture was extracted from.\n"
        + yaml.safe_dump(sources, sort_keys=True, allow_unicode=True),
        encoding="utf-8",
    )


def _record(case_id: str, source: Path, args: dict, dest: Path) -> None:
    sources = _load_sources()
    sources[case_id] = {
        "source": str(source),
        "sha256": _sha256(source),
        "args": args,
        "fixture": str(dest.relative_to(suite_lib.SUITE_DIR)),
        "built": datetime.date.today().isoformat(),
    }
    _save_sources(sources)


def cmd_extract(ns) -> int:
    source = Path(ns.source).expanduser().resolve()
    if not source.is_file():
        sys.exit(f"no such file: {source}")
    args = {"first": ns.first, "max_match": ns.max_match, "header_row": ns.header_row}
    for key in ("rows", "pages"):
        if getattr(ns, key):
            args[key] = getattr(ns, key)
    if ns.match:
        args["match"] = ns.match
    if ns.sheet:
        args["sheets"] = ns.sheet
    if ns.redact:
        args["redact"] = ns.redact
    dest = build(ns.case, source, args)
    _record(ns.case, source, args, dest)
    print(f"wrote {dest.relative_to(suite_lib.SUITE_DIR.parent.parent)}")
    if dest.suffix == ".pdf":
        print("PDF pages are copied unchanged, without redaction: read them before committing")
    print("recorded the source in tests/suite/sources.local.yaml (gitignored)")
    return 0


def cmd_list(_ns) -> int:
    for case_id, rec in _load_sources().items():
        exists = Path(rec["source"]).is_file()
        print(f"{case_id}\t{rec['fixture']}\t{rec['source']}{'' if exists else '  (MISSING)'}")
    return 0


def cmd_rebuild(ns) -> int:
    rc = 0
    for case_id, rec in _load_sources().items():
        if ns.case and ns.case != case_id:
            continue
        source = Path(rec["source"])
        if not source.is_file():
            print(f"{case_id}: source missing: {source}", file=sys.stderr)
            rc = 1
            continue
        if _sha256(source) != rec["sha256"]:
            print(f"{case_id}: WARNING source changed since it was extracted", file=sys.stderr)
        dest = build(case_id, source, rec["args"])
        _record(case_id, source, rec["args"], dest)
        print(f"rebuilt {rec['fixture']}")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("extract", help="cut an excerpt and record its source locally")
    ex.add_argument("--case", required=True, help="fixture id (directory under fixtures/)")
    ex.add_argument("--source", required=True)
    ex.add_argument("--sheet", action="append", help="xlsx: sheet to keep (repeatable)")
    ex.add_argument("--first", type=int, default=10)
    ex.add_argument("--rows", default="")
    ex.add_argument("--match", action="append", metavar="COL=REGEX")
    ex.add_argument("--max-match", type=int, default=10)
    ex.add_argument("--redact", action="append", metavar="REGEX=>REPL")
    ex.add_argument("--header-row", type=int, default=1)
    ex.add_argument("--pages", default="", help="pdf: pages to keep, e.g. 3-5")
    ex.set_defaults(fn=cmd_extract)
    sub.add_parser("list", help="show recorded sources").set_defaults(fn=cmd_list)
    rb = sub.add_parser("rebuild", help="re-cut fixtures from the recorded sources")
    rb.add_argument("--case")
    rb.set_defaults(fn=cmd_rebuild)
    ns = ap.parse_args()
    return ns.fn(ns)


if __name__ == "__main__":
    sys.exit(main())

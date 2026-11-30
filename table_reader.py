"""Read a delimited text file (CSV, TSV, ...) the same way in every stage.

Import-only helper shared by `vlmd_detect` and `vlmd_convert`, so both see the same
encoding, delimiter, header and record count for a file. Everything here is
deterministic and offline: the encoding and the delimiter are decided from the bytes
and the file extension, never by a model.

Encoding: BOM, then UTF-8, then a choice between Windows-1252 (cp1252) and Mac Roman
by a conservative heuristic (`_looks_like_mac_roman`), then Latin-1 as the last resort
(it decodes every byte).

Delimiter: comma, tab, semicolon or pipe, chosen from the first records (`sniff_delimiter`).
"""

import csv
import io
import re
from pathlib import Path

import pandas as pd

DELIMITERS = [",", "\t", ";", "|"]
EXTENSION_DELIMITER = {".csv": ",", ".tab": "\t", ".tsv": "\t"}
SNIFF_BYTES = 256 * 1024
SNIFF_RECORDS = 30
CONSISTENT_SHARE = 0.8  # share of sampled records that must have the modal width

# --- Encoding ---

# Mac Roman bytes that are typographic punctuation (curly quotes, dashes, non-breaking space)
# but decode as capital letters in cp1252/Latin-1 (Ò Ó Ô Õ Ð Ñ Ê). Only patterns where a capital
# letter would be implausible count as evidence; a lone Ñ or Ó can be a real letter ("NIÑO").
_MAC_ROMAN_EVIDENCE = [
    re.compile(rb"\xd2[^\xd2\xd3]{1,400}\xd3"),  # “quoted text”
    re.compile(rb"\xd4[^\xd4\xd5]{1,400}\xd5"),  # ‘quoted text’
    re.compile(rb"[a-z]\xd5(?:[a-z]|\s)"),  # don’t, students’
    re.compile(rb"[\s\d]\xd0[\s\d]"),  # en dash in a range: 5 – 6
    re.compile(rb"\s\xd1\s"),  # spaced em dash
    re.compile(rb"(?<=[\s\d.,:;)])\xca|\xca(?=[\s\d(])"),  # non-breaking space
]
# The same punctuation in cp1252 is 0x93/0x94 quotes, 0x96/0x97 dashes and 0xA0, which are
# lowercase accented letters or a dagger in Mac Roman. Any of these vetoes Mac Roman.
_CP1252_EVIDENCE = [
    re.compile(rb"\x93[^\x93\x94]{1,400}\x94"),
    re.compile(rb"\s[\x96\x97]\s"),
    re.compile(rb"\xa0"),
]


def _looks_like_mac_roman(data: bytes) -> bool:
    """True when high bytes look like Mac Roman punctuation and not like cp1252 punctuation."""
    if any(p.search(data) for p in _CP1252_EVIDENCE):
        return False
    return any(p.search(data) for p in _MAC_ROMAN_EVIDENCE)


def detect_encoding_bytes(data: bytes) -> str:
    """Name of the encoding to decode `data` with (a Python codec name)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    try:
        data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    if _looks_like_mac_roman(data):
        return "mac_roman"
    try:
        data.decode("cp1252")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"  # cp1252 leaves five bytes undefined; Latin-1 decodes anything


def detect_encoding(file_path: str) -> str:
    """Encoding of a whole file; checks every byte, as a bad byte late in the file would
    otherwise crash the real read."""
    return detect_encoding_bytes(Path(file_path).read_bytes())


# --- Delimiter ---


def _modal_width(sample: str, delimiter: str, truncated: bool) -> tuple[int, float]:
    """(most common record width, share of records with it) of the first records of `sample`."""
    try:
        records = [r for r in csv.reader(io.StringIO(sample), delimiter=delimiter) if r]
    except csv.Error:
        return 1, 0.0
    if truncated and len(records) > 1:
        records = records[:-1]  # the sample ends mid-record
    records = records[:SNIFF_RECORDS]
    if not records:
        return 1, 0.0
    widths = [len(r) for r in records]
    modal = max(set(widths), key=lambda w: (widths.count(w), w))
    return modal, widths.count(modal) / len(widths)


def sniff_delimiter(file_path: str, encoding: str) -> str:
    """Delimiter of a text table: comma, tab, semicolon or pipe.

    A delimiter qualifies when most of the first records split into the same number of
    cells (at least two). The extension is a tie-break: `.csv` prefers comma and `.tab` /
    `.tsv` prefer tab, as long as that delimiter qualifies. Otherwise the qualifying
    delimiter giving the most columns wins, and comma is the default.
    """
    with open(file_path, "rb") as fh:
        raw = fh.read(SNIFF_BYTES)
    truncated = len(raw) >= SNIFF_BYTES
    sample = raw.decode(encoding, errors="replace")
    qualifying = {}
    for delim in DELIMITERS:
        width, share = _modal_width(sample, delim, truncated)
        if width >= 2 and share >= CONSISTENT_SHARE:
            qualifying[delim] = width
    preferred = EXTENSION_DELIMITER.get(Path(file_path).suffix.lower())
    if preferred in qualifying:
        return preferred
    if not qualifying:
        return preferred or ","
    return max(qualifying, key=lambda d: (qualifying[d], -DELIMITERS.index(d)))


# --- Reading ---


def read_options(file_path: str) -> dict:
    """pandas.read_csv keyword arguments (encoding, sep) for this file."""
    encoding = detect_encoding(file_path)
    return {"encoding": encoding, "sep": sniff_delimiter(file_path, encoding)}


def read_table(file_path: str) -> pd.DataFrame:
    """Whole file as strings; empty cells, and cells missing from a short row, are ''."""
    return pd.read_csv(
        file_path, dtype=str, keep_default_na=False, low_memory=False, **read_options(file_path)
    )


def preview_table(file_path: str, sample_rows: int) -> tuple[list[str], list[dict], int]:
    """(columns, first `sample_rows` rows as dicts, number of records after the header).

    Records are counted by the CSV parser, so a cell with a line break is one record, and
    the count is the number of rows `read_table` returns.
    """
    chunks = pd.read_csv(
        file_path,
        dtype=str,
        keep_default_na=False,
        chunksize=5000,
        **read_options(file_path),
    )
    columns: list[str] | None = None
    rows: list[dict] = []
    total = 0
    for chunk in chunks:
        if columns is None:
            columns = list(chunk.columns)
            rows = chunk.head(sample_rows).to_dict(orient="records")
        total += len(chunk)
    if columns is None:  # header only: pandas yields no chunk
        columns = list(pd.read_csv(file_path, nrows=0, **read_options(file_path)).columns)
    return columns, rows, total


def short_row_mask(file_path: str, n_records: int) -> list[bool]:
    """For each record after the header, True if it has fewer cells than the header (as when
    a file is cut off in the middle of a row).

    pandas can't tell: it fills the missing trailing cells with '' just like empty ones. So
    the records are counted again with the csv module, whose records line up with pandas'
    rows (both skip blank lines). If the two disagree on the number of records, nothing is
    flagged, because the rows can't be matched up.
    """
    options = read_options(file_path)
    with open(file_path, newline="", encoding=options["encoding"]) as fh:
        records = [r for r in csv.reader(fh, delimiter=options["sep"]) if r]
    if not records or len(records) - 1 != n_records:
        return [False] * n_records
    width = len(records[0])
    return [len(r) < width for r in records[1:]]

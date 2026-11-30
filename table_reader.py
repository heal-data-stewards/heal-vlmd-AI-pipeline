"""Read a delimited text file (CSV, TSV, ...) the same way in every stage.

Import-only helper shared by `vlmd_detect` and `vlmd_convert`, so both see the same
encoding, delimiter, header and record count for a file. Everything here is
deterministic and offline, never decided by a model.

Delimiter: comma, tab, semicolon or pipe, chosen from the first records (`sniff_delimiter`).
"""

import csv
import io
from pathlib import Path

import pandas as pd

DELIMITERS = [",", "\t", ";", "|"]
EXTENSION_DELIMITER = {".csv": ",", ".tab": "\t", ".tsv": "\t"}
SNIFF_BYTES = 256 * 1024
SNIFF_RECORDS = 30
CONSISTENT_SHARE = 0.8  # share of sampled records that must have the modal width

# --- Encoding ---


def detect_encoding(file_path: str) -> str:
    """UTF-8 if the whole file decodes as UTF-8, else Latin-1 (it decodes every byte)."""
    try:
        Path(file_path).read_bytes().decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "latin-1"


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

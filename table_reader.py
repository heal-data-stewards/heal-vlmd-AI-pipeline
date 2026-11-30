"""Read a delimited text file (CSV, TSV, ...) the same way in every stage.

Import-only helper shared by `vlmd_detect` and `vlmd_convert`, so both see the same
encoding, delimiter, header and record count for a file. Everything here is
deterministic and offline, never decided by a model.
"""

from pathlib import Path

import pandas as pd

# --- Encoding ---


def detect_encoding(file_path: str) -> str:
    """UTF-8 if the whole file decodes as UTF-8, else Latin-1 (it decodes every byte)."""
    try:
        Path(file_path).read_bytes().decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "latin-1"


# --- Reading ---


def read_options(file_path: str) -> dict:
    """pandas.read_csv keyword arguments (encoding, sep) for this file."""
    return {"encoding": detect_encoding(file_path), "sep": ","}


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

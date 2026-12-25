"""Reuse catalog of reviewed NDA data structure conversions.

A catalog entry is a VLMD conversion of one NDA data structure that a person has checked field by
field. The batch conversion (vlmd_ndar_lookup.fetch_and_convert) looks each fetched structure up
here before converting it, so a structure that was already reviewed is not converted again, and
the same mistakes are not made again.

Layout (default data/ndar-catalog, or the directory in $NDAR_CATALOG_DIR):

    {short_name}/{short_name}.vlmd.json   the reviewed fields, as a VLMD document
    {short_name}/{short_name}.vlmd.csv    the same, as the VLMD CSV
    {short_name}/entry.json               provenance: reviewed flag, which study the version came
                                          from, and the stamp of the NDA definition it was made from

The stamp is a hash of the NDA definition's rows (definition_hash). NDA changes structures over
time, so a fetched definition whose hash differs from the entry's is "stale": it is converted
afresh and needs a person's approval, and the entry is never used silently.

Status of one structure, as check() reports it:
    catalog_reviewed    entry is reviewed and matches NDA's current definition: use it as it is
    catalog_unreviewed  entry matches NDA's definition but nobody has signed it off: use it, and a
                        person must approve it
    catalog_stale       entry exists but NDA's definition has changed since: convert again
    new                 no entry: convert
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

DEFAULT_CATALOG_DIR = Path(__file__).parent / "data" / "ndar-catalog"
CATALOG_ENV = "NDAR_CATALOG_DIR"

REVIEWED = "catalog_reviewed"
UNREVIEWED = "catalog_unreviewed"
STALE = "catalog_stale"
NEW = "new"

# healdata_utils' copy of the VLMD schema only allows integer constraints.minimum/maximum, while the
# HEAL platform's allows decimals (heal-vlmd-AI-pipeline#136). An entry whose only validation
# errors are that mismatch is kept, and says so.
_DECIMAL_LIMIT_ERROR = re.compile(
    r"\$\.fields\[\d+\]\.constraints\.(minimum|maximum): -?\d+\.\d+ is not of type 'integer'"
)

# The NDA columns that decide what the conversion writes. Size and Condition do not appear in
# the output, so a change to them alone does not make an entry stale.
STAMPED_COLUMNS = (
    "ElementName",
    "DataType",
    "Required",
    "ElementDescription",
    "ValueRange",
    "Notes",
    "Aliases",
)


def catalog_dir(path: str | Path | None = None) -> Path:
    """The catalog directory: the argument, else $NDAR_CATALOG_DIR, else data/ndar-catalog."""
    if path:
        return Path(path)
    return Path(os.environ.get(CATALOG_ENV) or DEFAULT_CATALOG_DIR)


def _check_name(short_name: str) -> str:
    # short_name becomes a directory name.
    if not (short_name.isascii() and short_name.replace("_", "").isalnum()):
        raise ValueError(f"not an NDA short_name: {short_name!r}")
    return short_name


def definition_hash(df) -> str:
    """Stamp of an NDA definition: a hash of its rows, in the order NDA lists them.

    df is the definition as vlmd_ndar reads it (one row per element, NDA's column names).
    """
    rows = []
    for _, row in df.iterrows():
        rows.append([str(row.get(c, "") or "").strip() for c in STAMPED_COLUMNS])
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def entry_path(short_name: str, catalog: str | Path | None = None) -> Path:
    return catalog_dir(catalog) / _check_name(short_name)


def load_entry(short_name: str, catalog: str | Path | None = None) -> dict | None:
    """The entry's provenance (entry.json), or None when the catalog has no such structure."""
    path = entry_path(short_name, catalog) / "entry.json"
    if not path.is_file():
        return None
    entry = json.loads(path.read_text(encoding="utf-8"))
    return entry


def load_fields(short_name: str, catalog: str | Path | None = None) -> list[dict]:
    doc = json.loads(
        (entry_path(short_name, catalog) / f"{short_name}.vlmd.json").read_text(encoding="utf-8")
    )
    return doc["fields"]


def check(short_name: str, df, catalog: str | Path | None = None) -> dict:
    """Look one fetched structure up. Returns {"status", "entry", "reason"}; df is its definition."""
    entry = load_entry(short_name, catalog)
    if entry is None:
        return {"status": NEW, "entry": None, "reason": "not in the catalog"}
    if entry.get("nda_definition_hash") != definition_hash(df):
        return {
            "status": STALE,
            "entry": entry,
            "reason": "NDA's definition has changed since this entry was made",
        }
    if entry.get("reviewed"):
        return {"status": REVIEWED, "entry": entry, "reason": "reviewed entry"}
    return {"status": UNREVIEWED, "entry": entry, "reason": "entry has not been reviewed"}


def needs_approval(status: str) -> bool:
    """Everything but a reviewed catalog hit needs a person to look before it is published."""
    return status != REVIEWED


def write_from_catalog(
    short_name: str,
    hdp_id: str,
    appl_id: str,
    title: str,
    project_title: str,
    output_dir: str | Path,
    dest_dir: str | Path | None = None,
    definition_file: str | Path | None = None,
    catalog: str | Path | None = None,
) -> int:
    """Write one structure's VLMD files from its catalog entry, laid out as run_pipeline.run()
    lays them out: {output_dir}/vlmd/{hdp_id}_{name}/{stem}.vlmd.{json,csv} and metadata.yaml,
    the NDA definition copied to {output_dir}/input/, and a copy under dest_dir when given.

    The fields are validated again as the batch's other forms are. Returns merge()'s exit code.
    """
    from vlmd_merge import merge
    from vlmd_ndar import _clean_name

    name = _clean_name(short_name)
    file_stem = f"{hdp_id}_{name}" if hdp_id else name
    out = Path(output_dir)
    vlmd_out = out / "vlmd" / file_stem
    vlmd_out.mkdir(parents=True, exist_ok=True)

    fields_path = vlmd_out / "_catalog_fields.json"
    fields_path.write_text(
        json.dumps(load_fields(short_name, catalog), ensure_ascii=False), encoding="utf-8"
    )
    try:
        rc = merge(
            str(fields_path),
            None,
            str(vlmd_out),
            hdp_id,
            appl_id,
            title,
            "DataDictionary",
            "NDA catalog",
            validate=True,
            file_stem=file_stem,
            input_filename=Path(definition_file).name if definition_file else None,
            project_title=project_title,
        )
    finally:
        fields_path.unlink(missing_ok=True)

    src_input = Path(definition_file) if definition_file else None
    if src_input and src_input.exists():
        (out / "input").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_input, out / "input" / src_input.name)
    if rc != 0:
        return rc

    if dest_dir and hdp_id:
        dest_vlmd = Path(dest_dir) / hdp_id / "vlmd" / file_stem
        dest_vlmd.mkdir(parents=True, exist_ok=True)
        for pattern in ("*.vlmd.json", "*.vlmd.csv", "metadata.yaml"):
            for src in vlmd_out.glob(pattern):
                shutil.copy2(src, dest_vlmd / src.name)
        if src_input and src_input.exists():
            (Path(dest_dir) / hdp_id / "input").mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_input, Path(dest_dir) / hdp_id / "input" / src_input.name)
    return 0


def write_entry(
    short_name: str,
    fields: list[dict],
    df,
    provenance: dict[str, Any],
    reviewed: bool,
    catalog: str | Path | None = None,
) -> int:
    """Add or replace one catalog entry: the VLMD files for fields, and entry.json.

    df is the NDA definition the fields were made from (its hash is the entry's stamp).
    provenance is stored as it is, next to the reviewed flag and the stamp. Returns 0, or 2 when
    the fields fail schema validation (nothing is kept then).
    """
    from vlmd_merge import merge

    dest = entry_path(short_name, catalog)
    tmp = dest.with_name(dest.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    fields_path = tmp / "_fields.json"
    fields_path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
    errors: list[str] = []
    rc = merge(
        str(fields_path),
        None,
        str(tmp),
        "",
        "",
        f"NDA data structure {short_name}",
        "DataDictionary",
        "NDA catalog",
        validate=True,
        file_stem=short_name,
        errors_out=errors,
    )
    fields_path.unlink()
    (tmp / "metadata.yaml").unlink(missing_ok=True)  # study metadata: meaningless for an entry
    mismatch = bool(errors) and all(_DECIMAL_LIMIT_ERROR.fullmatch(e) for e in errors)
    if rc != 0 and not mismatch:
        shutil.rmtree(tmp)
        return rc
    if mismatch:
        provenance = {
            **provenance,
            "validator_mismatch": "decimal min/max (heal-vlmd-AI-pipeline#136)",
        }
    entry = {
        "short_name": short_name,
        "reviewed": reviewed,
        "nda_definition_hash": definition_hash(df),
        "nda_element_count": len(df),
        **provenance,
    }
    (tmp / "entry.json").write_text(
        json.dumps(entry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    return 0

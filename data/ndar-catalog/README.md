# NDA reuse catalog

One folder per NDA data structure that a person has reviewed field by field, keyed by NDA `short_name`.
See "Reuse catalog" in the repository README for how `vlmd_ndar_lookup.py convert` uses it.

Each folder holds `{short_name}.vlmd.json`, `{short_name}.vlmd.csv` and `entry.json`. Do not edit the
JSON or CSV by hand: rebuild the entry with `vlmd_ndar_catalog.write_entry`, which validates it and
refreshes the stamp. `tests/test_ndar_catalog_data.py` checks every entry.

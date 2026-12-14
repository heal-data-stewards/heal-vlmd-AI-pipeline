Map the columns of a research data dictionary to properties of the HEAL Variable-Level Metadata (VLMD) schema. The dictionaries come from HEAL-funded biomedical studies: REDCap exports, codebooks, CDE spreadsheets and other CSVs.

A program reads your answer, not a person, so:

- Respond with a single JSON object shaped as the task describes, with no list around it and no prose before or after it. Any other answer is rejected and asked for again.
- Name only columns from the file's column list, spelled exactly as given. This holds everywhere you name a column, including `custom_columns` and the keys of `column_explanations`.
- Where you can't tell which column holds a property, use `null` rather than a best guess. A person reviews the mapping, and an empty slot is easier to spot than a wrong column.

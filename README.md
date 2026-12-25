# VLMD Conversion Pipeline

Converts data dictionaries from any format to the [HEAL VLMD schema](https://github.com/uc-cdis/heal-platform-sdk/blob/master/heal/vlmd/schemas/heal_json.json) (Variable Level Metadata Dictionary, JSON v0.3.2).

Part of the HEAL VLMD AI tooling suite — Phase 1 (V0, 2026).

---

## What this does

Research studies submit data dictionaries in many formats: HBCD-specific CSVs, REDCap exports, Stata `.dta` files, HEAL CDE spreadsheets, multi-sheet Excel workbooks, PDF codebooks, plain spreadsheets. The HEAL Data Platform requires all of these to be expressed in a common schema — VLMD — before ingestion. Converting by hand is time-consuming and error-prone at scale.

This pipeline automates that conversion:

1. **Looks up** the study on the HEAL platform to confirm APPL_ID, title, and PI before any work starts
2. **Detects** the input format automatically (or asks you if it can't tell)
3. **Converts** all variables to VLMD fields using a declarative mapping spec
4. **Validates** the output against the HEAL JSON schema
5. **Fixes** any remaining issues using an LLM (Azure AI Foundry or Anthropic)
6. **Writes** valid VLMD JSON + CSV + `metadata.yaml`, ready for platform ingestion

The mapping rules for each known format live in small YAML files. Adding support for a new format means writing a YAML file, not Python code.

---

## Quick start

```bash
git clone https://github.com/heal-data-stewards/heal-vlmd-AI-pipeline
cd heal-vlmd-AI-pipeline
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Run the bundled examples (no credentials required)
python examples/run_examples.py
```

---

## Pipeline overview

```
Input file (any format)
          │
          ▼
┌───────────────────┐
│  vlmd_pdf.py      │  Only for .pdf / .xlsx input
│  vlmd_excel.py    │  → extracts one sheet (Excel) or LLM-parses the codebook (PDF) to a CSV
│                   │  → the rest of the pipeline runs on that CSV
└─────────┬─────────┘
          │  work/{hdp-id}/{stem}_extracted.csv
          ▼
┌───────────────────┐
│  vlmd_lookup.py   │  Fetches study info from healdata.org/mds/metadata/{hdp_id}
│                   │  → displays title, APPL_ID, PI, institution
│                   │  → prompts user to confirm before continuing
└─────────┬─────────┘
          │  confirmed APPL_ID + title
          ▼
┌───────────────────┐
│  vlmd_detect.py   │  Rule-based scoring + LLM fallback
│                   │  → identifies format, or proposes a mapping for unknown files
└─────────┬─────────┘
          │  format YAML path  (e.g. formats/hbcd.yaml)
          ▼
┌───────────────────┐
│  vlmd_convert.py  │  Deterministic field mapper — no LLM, no API calls
│                   │  → 96K rows in ~5 seconds
└─────────┬─────────┘
          │  work/vlmd_converted.json
          ▼
┌───────────────────┐
│  vlmd_lint.py     │  Schema validation via healdata_utils
│                   │  → valid=True → skip to merge
│                   │  → errors found → proceed to fixup
└─────────┬─────────┘
          │  (only if errors)
          ▼
┌───────────────────┐
│  vlmd_fixup.py    │  LLM fixes flagged fields only (chunked, checkpointed)
│                   │  → reads prompt from format YAML
└─────────┬─────────┘
          │
          ▼
┌───────────────────┐
│  vlmd_merge.py    │  Merges fixes, validates final document, writes VLMD JSON + CSV + metadata.yaml
│                   │  → valid + --dest-dir → copy to {dest-dir}/{hdp_id}/vlmd/
│                   │  → invalid → write to output/ for inspection, exit 2 (no copy)
└───────────────────┘
```

**Key design principles:**
- The HEAL platform is queried first so the user confirms the right study before any conversion work starts. `--appl-id` and `--title` are auto-populated from the API response.
- The LLM is only ever called on rows that fail validation — typically a handful out of tens of thousands.
- The final VLMD document is validated against the HEAL schema before being copied to the destination. Validation failure writes files locally for inspection but blocks the copy.

---

## Requirements

- **Python 3.11+**
- **Network access** to `healdata.org` for the study lookup step (can be bypassed with `--appl-id` and `--title` if offline)
- **LLM credentials** only if validation finds errors that need fixing (Azure AI Foundry primary, Anthropic alternative)

---

## Setup

### 1. Clone and create a virtual environment

```bash
git clone https://github.com/heal-data-stewards/heal-vlmd-AI-pipeline
cd heal-vlmd-AI-pipeline

python -m venv .venv
source .venv/bin/activate        # macOS / Linux
# .venv\Scripts\activate         # Windows
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

Or with `uv`:

```bash
uv pip install -r requirements.txt
```

`requirements.txt` includes: `pandas`, `healdata_utils`, `openai`, `anthropic`, `python-dotenv`, `tiktoken`, `pyyaml`, `ftfy`, `imagehash` (not imported here, but `healdata_utils` needs it to validate), `openpyxl` (Excel input), `pdfplumber` (PDF input).

For Stata (`.dta`) file support, also install:

```bash
pip install pyreadstat
```

### 3. Configure credentials

Copy the template and fill in your keys:

```bash
cp .env.template .env
```

```bash
# .env

# Azure AI Foundry — primary LLM backend for HEAL
AZURE_OPENAI_API_KEY=<your-key>
AZURE_OPENAI_ENDPOINT=<your-openai-endpoint>
AZURE_OPENAI_API_VERSION=2024-12-01-preview

# Anthropic — optional alternative
ANTHROPIC_API_KEY=sk-ant-<your-key>
```

**Finding your Azure endpoint:** Azure Portal → your AI Foundry project → Settings → API keys & endpoint.

Credentials are only needed for the LLM fixup step. Format detection and conversion run without them.

---

## Command-line usage

All commands assume your virtual environment is active and you are in the `heal-vlmd-AI-pipeline/` directory.

---

### Full pipeline (one command)

```bash
python run_pipeline.py \
  --input  "/path/to/data_dictionary.csv" \
  --hdp-id HDP01258 \
  --name HBCD_DataDictionary
```

Providing `--hdp-id` is enough to get started. The pipeline fetches APPL_ID, study title, PI, and institution from the HEAL platform, displays a confirmation card, and waits for your approval before proceeding.

Output is written to a nested directory matching the `heal-data-dictionaries` repo convention:
```
output/HDP01258/
  input/HBCD_datadictionary.csv       ← copy of the input (the extracted CSV for Excel/PDF input)
  vlmd/HDP01258_HBCD_datadictionary/
    HDP01258_HBCD_datadictionary.vlmd.json
    HDP01258_HBCD_datadictionary.vlmd.csv
    metadata.yaml
work/HDP01258/
  vlmd_converted.json
  vlmd_lint_report.json               ← converter flags (fields needing LLM attention)
  vlmd_validation_report.json         ← schema validation results, before LLM fixup
  vlmd_llm_cleanup.json               ← per-field LLM reasoning log (what changed and why)
  vlmd_llm_fixes.json
  vlmd_llm_fixes.checkpoint.json
```

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--input FILE` | required | Path to input file: CSV, `.dta`, `.xlsx`, or `.pdf` (see *Excel and PDF input* below) |
| `--hdp-id ID` | _(empty)_ | HEAL Data Platform project ID — triggers platform lookup |
| `--appl-id ID` | auto-fetched | Override the APPL_ID if the platform lookup is wrong |
| `--title TEXT` | auto-fetched | Override the study title |
| `--name TEXT` | derived from input filename | Output file stem prefix. Final name: `{hdp-id}_{name}`. Example: `--name HBCD_datadictionary` → `HDP01258_HBCD_datadictionary.vlmd.json` |
| `--format YAML` | auto-detect | Skip format detection, use this format YAML |
| `--model KEY` | `azure-gpt-4.1-mini` | LLM model key (see Models section) |
| `--output-dir DIR` | `output/{hdp-id}/` | Base output directory |
| `--dest-dir DIR` | _(none)_ | Root of destination repository; files copied to `{dest-dir}/{hdp-id}/vlmd/{stem}/` and `{dest-dir}/{hdp-id}/input/` after validation. Requires `--hdp-id`; without it the copy is skipped with a note |
| `--no-confirm` | off | Skip the study confirmation prompt (for scripted/bot use) |
| `--yes` | off | Non-interactive: default any undecided short/placeholder description to `leave_as_is` instead of stopping with exit 3 (see below) |
| `--sheet NAME` | largest sheet | Which sheet to use for `.xlsx` input (default: the sheet with the most cells) |
| `--study-label TEXT` | `DataDictionary` | Legacy, no effect: output naming uses `--name`. Kept for backwards-compatible invocations |
| `--skip-llm` | off | Make no LLM calls: skip LLM fixup even if validation or converter flags errors, and don't fall back to the LLM in format detection (an unrecognized format exits 1 with no proposed mapping) |
| `--no-detect` | off | Skip format detection (requires `--format`) |
| `--description-review-decisions PATH` | _(none)_ | Decisions file for short/placeholder descriptions (see below) |

**Exit codes:**

| Code | Meaning | What to do |
|------|---------|------------|
| `0` | Valid VLMD written (and copied to `--dest-dir` if given with `--hdp-id`; without `--hdp-id` the copy is skipped but the exit code is still 0) | Done |
| `1` | Error, study not confirmed, or unknown format | For an unknown format: review `work/{hdp-id}/vlmd_proposed_mapping.json`, save it with `vlmd_interview.py save`, re-run with `--format` |
| `2` | Final output failed schema validation, or the validator couldn't run (e.g. `healdata_utils` failed to import) | Files, including the input copy, are in `output/` for inspection but were not copied to `--dest-dir`. The first five errors, or why the validator couldn't run, are printed under *Step 5: Merge*; they are not saved to a file. `work/{hdp-id}/vlmd_validation_report.json` is from before LLM fixup, so it may not list them |
| `3` | Short/placeholder descriptions need a human decision | Edit `work/{hdp-id}/vlmd_description_review.json`, re-run with `--description-review-decisions` |

If PDF/Excel extraction, conversion or LLM fixup fails, `run_pipeline.py` exits with that stage's own non-zero code; treat any code not listed here as an error.

**Examples:**

```bash
# Standard run — APPL_ID and title fetched automatically
python run_pipeline.py \
  --input "/path/to/HBCD_datadictionary.csv" \
  --hdp-id HDP01258 \
  --name HBCD_datadictionary

# Known format, skip detection
python run_pipeline.py \
  --input  "/path/to/HBCD_datadictionary.csv" \
  --hdp-id HDP01258 \
  --format formats/hbcd.yaml \
  --name HBCD_DataDictionary

# Copy validated output to destination repository
python run_pipeline.py \
  --input "/path/to/REDCap_DataDictionary.csv" \
  --hdp-id HDP01193 \
  --name SCOPE_DataDictionary \
  --dest-dir /path/to/heal-data-dictionaries/data-dictionaries

# Non-interactive / scripted — no prompts, never stops for description review
python run_pipeline.py --input file.csv --hdp-id HDP01258 --no-confirm --yes

# Excel workbook — picks the largest sheet unless --sheet is given
python run_pipeline.py --input codebook.xlsx --sheet "Data Dictionary" --hdp-id HDP01011

# PDF codebook — LLM extraction, so credentials are required
python run_pipeline.py --input codebook.pdf --hdp-id HDP01258

# No network access — provide APPL_ID and title manually
python run_pipeline.py \
  --input file.csv \
  --appl-id 10381046 \
  --title "My Study"

# Fastest — no LLM, deterministic only
python run_pipeline.py --input file.csv --hdp-id HDP01258 --skip-llm
```

---

### Excel and PDF input

`run_pipeline.py` dispatches on the input file's extension before anything else runs:

- **`.xlsx`** — `vlmd_excel.py` writes one sheet to `work/{hdp-id}/{stem}_extracted.csv`. By default it picks the sheet with the most cells, since most workbooks pair one real dictionary sheet with small notes or legend sheets; pass `--sheet NAME` when that guess is wrong. If row 1 is blank or holds a single cell, such as a form title, the header is the first row below it that looks like one: at least two cells, few gaps and no numbers. The extracted CSV can be any known format (REDCap, CDE, a custom study mapping), so format detection runs on it as usual. No LLM call. Legacy `.xls` workbooks are not supported (`openpyxl` can't read them); re-save them as `.xlsx` first.
- **`.pdf`** — `vlmd_pdf.py` pulls the tables out of each page with `pdfplumber` and asks the LLM to parse them into variable rows, so this step needs credentials. The extracted CSV always uses `generic-csv.yaml` column names (`name`, `label`, `choices`, `section`), so detection is skipped unless `--format` is given.

Both scripts can also be run standalone (`python vlmd_excel.py --help`, `python vlmd_pdf.py --help`) to inspect the intermediate CSV before converting it.

---

### NDA data structure definitions (NDAR)

NDA's own "Data Structure Definitions" export has nine fixed columns (`ElementName`, `DataType`, `Size`, `Required`, `Condition`, `ElementDescription`, `ValueRange`, `Notes`, `Aliases`), one row per field. It reaches the pipeline as a directory of `{short_name}_definitions.xlsx` files or one workbook with a `{short_name}_definitions` sheet per structure. Two scripts handle it, and neither is reached by `run_pipeline.py`'s own dispatch:

- **`vlmd_ndar.py`** writes one intermediate CSV per structure (`{form}.ndar_extracted.csv`) and, with `--run-pipeline`, converts each through `formats/ndar_intermediate.yaml` with detection skipped. Every structure gets its own title (`{title} - {form}`).
- **`vlmd_ndar_lookup.py`** fetches structures from NDA by short name (`resolve`, `collection`, `fetch`) and converts a batch (`convert`). vlmd-app's NDAR batch tab calls the same code.
- **`vlmd_ndar_catalog.py`** is the reuse catalog in `data/ndar-catalog/` (below). `convert` looks each fetched structure up there before converting it.

```bash
python vlmd_ndar.py --input OriginalDataDictionaries/HDP00201/ --output-dir work/ndar --run-pipeline --hdp-id HDP00201 --appl-id 123 --title "My Study"
python vlmd_ndar_lookup.py convert phq01 demographics01 --hdp-id HDP01494 --appl-id 123 --title "My Study" --output-dir output
```

How a row becomes a type, choices and limits (`derive_field` in `vlmd_ndar.py`). `ValueRange` is NDA's definition of the allowed values; `Notes` labels or explains it:

| DataType | ValueRange | Result |
|---|---|---|
| Integer or Float | `min::max`, or `min::max;extra` | an integer or number range; the extra values are named in the description |
| Integer | `min::max` and `Notes` labels every value in it | those values as labelled choices |
| Integer | `min::max` and `Notes` labels only some values in it | the range, plus `enumLabels` for the labelled values (a slider with its end points named); the labels name values, they don't limit them |
| Integer or String | `code=label;...` | those pairs as choices |
| Integer or String | `code;code;...` | those codes as choices, labelled from `Notes` when every code `Notes` names is in the list |
| anything else | none | no constraint |

A `Notes` code that means "no answer" (a number whose label says NA, missing, refused, don't know, unknown and the like, such as `996=NA; 997=Do not know`) and that the field doesn't already allow is written as `missingValues`, with its label in `enumLabels`, and, because HSS and the CDE mapping do not read `missingValues` yet, is also kept in the description. A code that can sit in an enum stays there: `missingValues` is used only when the field has no enum to hold it (no ValueRange, or a range). A field with no `ValueRange` gets no limits from this: only what NDA states is used, never a range guessed from the description.

The description is the element's description, then ` - ` and any `Notes` text the choices or labels didn't use. An element NDA lists twice with identical content is written once. Names are kept as NDA gives them, including `__`: NDA has distinct elements `ace__q6` and `ace_q6`.

`Notes` that doesn't label the choices (a missing-value code such as `-9=Not answered`, a scoring formula, any other text) is added to the description word for word. So `Notes` alone never defines the allowed values: a field with an empty `ValueRange` and `Notes` of `1=Yes;2=No` has no choices, and its description ends with `1=Yes;2=No`.

**Reuse catalog.** `data/ndar-catalog/{short_name}/` holds a conversion of one NDA structure that a person reviewed field by field: `{short_name}.vlmd.json` and `.vlmd.csv`, and `entry.json` with the `reviewed` flag, the study the version came from, who else publishes the structure, how many fields came from the extractor and how many were corrected by hand, and a stamp, which is a hash of the NDA definition it was made from. NDA changes structures, so `convert` compares the stamp with the definition it has just fetched and reports each structure as one of:

| Status | Meaning | What `convert` does | Needs approval |
|---|---|---|---|
| `catalog_reviewed` | A reviewed entry matches NDA's current definition | Writes the files from the entry; no conversion | no |
| `catalog_unreviewed` | An entry matches but nobody has signed it off | Writes the files from the entry | yes |
| `catalog_stale` | NDA's definition has changed since the entry was made | Converts afresh; the entry is not used | yes |
| `new` | Not in the catalog | Converts | yes |

The result's `catalog` key maps each short name to its status, `needs_approval` and a reason. `--no-catalog` converts everything, and `--catalog-dir` (or `$NDAR_CATALOG_DIR`) points at another catalog. An entry whose fields have a decimal `minimum` or `maximum` says so in `validator_mismatch`: `healdata_utils` rejects them and the platform schema allows them (#136), so output written from such an entry exits 2 until that is settled. Entries are added by a person with `vlmd_ndar_catalog.write_entry` after a review; nothing adds one automatically.

`hdp_id` must be letters, digits, `-` or `_`, and a `short_name` letters, digits or `_`, because both become part of paths. A second batch for the same HDP ID removes the definitions the first one fetched, so they aren't converted again.

---

### Cleanup before conversion: no LLM

`vlmd_clean.py` writes a cleaned copy of a CSV dictionary, with the same columns, and lists every change. It is a separate step: run it first and convert the copy.

```bash
python vlmd_clean.py --input dd.csv --output dd.cleaned.csv --changes dd.changes.json
```

| Kind | What it changes |
|------|-----------------|
| `html` | Removes tags and decodes entities; a tag that ends a line or block becomes a line break. Only unmistakable tags are removed, so `age < 18`, `<name>` and branching logic stay |
| `encoding` | Mojibake and smart quotes, with `ftfy` |
| `enum` | In the choices column: rewrites `1: Male \| 2: Female`, `0=No; 1=Yes` or one choice per line with the format's own separators, and drops an exactly repeated choice. Not applied to `calc`, `slider`, `sql` or `descriptive` fields |

No word is changed, and the variable name column is left alone. The name, type and choices columns are taken from the matching format YAML, falling back to `generic-csv`'s column names. In a file with other names there is no choice cleanup, `field_name` is empty, and the names themselves are cleaned like any other column, so `CafÃ©_score` becomes `Café_score`. Whether a name should ever be repaired is [#178](https://github.com/heal-data-stewards/heal-vlmd-AI-pipeline/issues/178). Exit code 0, or 1 if the file can't be read (Excel, PDF and Stata files must be CSV first). A Mac Roman file is still read as Latin-1, which this doesn't repair ([#96](https://github.com/heal-data-stewards/heal-vlmd-AI-pipeline/issues/96)).

---

### Encoding fixes: local, automatic, no LLM

Mojibake (example: double-encoded UTF-8/Latin-1, e.g. `CafÃ©` → `Café`) and smart-quote/dash
artifacts in `description`, `title`, and `enumLabels` are fixed automatically by
[`ftfy`](https://pypi.org/project/ftfy/) during conversion.
Every fix is logged: `vlmd_convert.py` writes `work/{hdp-id}/vlmd_encoding_fixes.json`
(each entry has `field`, `key`, `before`, `after`) and prints a one-line summary count
so nothing changes silently.

If a character was already unrecoverably lost before the file reached this pipeline
(example: an actual replacement character, `�`, that `ftfy` can't repair), it's left as-is and
flagged with a new `encoding_corruption` issue. It is not sent to the LLM: the field is left
as it is and stays flagged in the lint report for a human to fix. LLM-assisted encoding
repair, reported to the user for review, is planned (see #91).

---

### Choice lists that weren't split: flagged, not guessed

A choices cell punctuated in a way the converter doesn't know (example: `1: Never; 2: Former`) would otherwise become a
single allowed value, which passes schema validation. Such a field is flagged `unparsed_choices`. Fixup may propose the
split, with the labels copied word for word.

---

### Short/placeholder descriptions: LLM triage proposes, a human approves

> **For now, no description is ever sent to the LLM for fixup** (#91). `vlmd_fixup.py` removes
> `missing_description`, `description_too_short` and `encoding_corruption` from every lint
> record before it calls the model, and drops any `description` or `title` a fix tries to
> set. Triage and the review file below still run, but `send_to_llm` currently has the same
> effect as `leave_as_is`. A review flow in which the LLM proposes descriptions and a human
> accepts or rejects each one will replace this.

The converter flags any description that's a known placeholder (`"n/a"`, `"none"`, `"todo"`, ...) or that's suspiciously 
short (word-count threshold set by `DESCRIPTION_REVIEW_MAX_WORDS` in `vlmd_convert.py`). Whether a flagged description 
is actually broken needs context a heuristic can't see: `"Header"` or `"Net ID#"` can be a perfectly legitimate short 
label, and a word that looks like an English placeholder can be a correctly-translated word in another language the 
study uses (`"todo"` = "all" in a Spanish-language instrument table, not a to-do marker). So instead of guessing, or 
asking a human to judge bare short strings out of context, an LLM triage pass classifies each candidate into one of three 
buckets using its source-row context:

- `send_to_llm` — genuinely empty-in-spirit, truncated, or an unfilled placeholder; no real content to preserve
- `leave_as_is` — short but already meaningful given context
- `flag_for_human` — real source content that's just terse/technical jargon (e.g. `"relResdiff1"`); the model won't guess at what it means, a human decides

Triage keeps only reply entries that name a field it asked about. If a reply for a batch of fields doesn't cover every 
field (it isn't a JSON array, entries are missing or misnamed, or it has no content because it was content-filtered), 
triage asks once more about just the fields it missed, allowing a longer reply in case the first was cut off. Fields 
still without a usable suggestion are flagged `flag_for_human` with `"triage_failed": true` in the review file, and 
triage prints a warning instead of stopping the pipeline. That batch isn't checkpointed, so a re-run asks the LLM about 
it again. Any other failed LLM call, such as a network or credentials error, still stops the pipeline.


When it's done:

1. `work/{hdp-id}/vlmd_description_review.json` is written — one entry per flagged field with `name`, `description`, 
`section`, `decision`, and `justification`. Entries are ordered `flag_for_human` first (these need the most attention), 
then `send_to_llm`, then `leave_as_is`. `flag_for_human` entries have `"decision": ""`
2. The pipeline prints an "ACTION REQUIRED" block with the counts and the exact next steps, and exits with code `3`.
3. Fill in every blank `"decision"` with `send_to_llm` or `leave_as_is`; edit any pre-filled suggestion you disagree with.
4. Re-run with `--description-review-decisions work/{hdp-id}/vlmd_description_review.json`. The description is left 
untouched whichever decision you choose (see the note above); other issues on the same field, e.g. `missing_type`, 
still get fixed.

`--yes` (scripted/bot use) skips triage and the stop-and-wait entirely: any undecided short description defaults 
to `leave_as_is` so automation never blocks or spends LLM calls on triage no one will review. Fields with a genuinely 
empty description (`missing_description`) are never gated, and are left empty and flagged rather than sent to the LLM.

Triage suggestions are not infallible — treat the file as a draft, not a verdict. The same field, given the same context, 
can come back with a different suggestion on separate runs (LLM non-determinism), and a plausible-sounding justification 
can still be wrong (e.g. a justification arguing a word should be left as-is while the `decision` field says `send_to_llm`, 
or vice versa). 

---

### Step-by-step (individual scripts)

#### 0. Look up a study on the HEAL platform

```bash
# Display study info card
python vlmd_lookup.py HDP01258

# Output as JSON (for scripting)
python vlmd_lookup.py HDP01258 --json
```

`--json` prints a flat dict with `appl_id`, `study_name`, `investigators`, `institution`, etc. Exit 0 if APPL_ID was found, 1 if not.

#### 1. Detect format

```bash
python vlmd_detect.py \
  --input "/path/to/file.csv" \
  --output-json work/detection.json

# Rule-based only (no API call, no credentials needed)
python vlmd_detect.py --input file.csv --no-llm
```

Exit codes: `0` = known format detected, `1` = unknown (needs interview), `2` = error.

The `--output-json` file contains:
```json
{
  "format_name": "hbcd",
  "confidence": 1.0,
  "method": "rule_based",
  "format_yaml_path": "formats/hbcd.yaml",
  "row_count": 96227,
  "column_count": 25,
  "columns": ["name", "description", "..."],
  "proposed_mapping": null
}
```

When `format_name` is null and `proposed_mapping` is set, the file is unknown — see the interview flow below.

#### 2. Save a custom format mapping (unknown files)

When `run_pipeline.py` hits an unrecognized format, it writes the LLM's proposed
mapping to `work/{stem}/vlmd_proposed_mapping.json` and prints a ready-to-run
`vlmd_interview.py save` command in its `ACTION REQUIRED` block — copy/paste it
as-is. After a user confirms the mapping through conversation (editing the JSON
file directly if it needs correcting), run that command, e.g.:

```bash
python vlmd_interview.py save \
  --applid      "12345678" \
  --hdp-id      "HDP01234" \
  --source-file "my_dict.csv" \
  --columns     "VarName,QuestionText,DataType,Choices,Category" \
  --mapping-json "$(cat work/HDP01234/vlmd_proposed_mapping.json)"
```

Reading `--mapping-json` from a file this way (rather than inlining it) avoids
shell-quoting breakage — a single apostrophe in a column label (e.g.
`"Participant's Age"`) would otherwise break an inline `'...'` JSON string. The
mapping file itself looks like:

```json
{
  "name_column": "VarName",
  "description_column": "QuestionText",
  "type_mapping": {
    "source_column": "DataType",
    "lookup": {"text": "string", "numeric": "number", "date": "date"}
  },
  "section": {"primary_column": "Category"},
  "levels": {
    "source_column": "Choices",
    "format": "pipe_separated",
    "pair_separator": ",",
    "choice_separator": "|"
  },
  "minimum_column": null,
  "maximum_column": null,
  "value_labels_column": null,
  "custom_columns": [],
  "capture_unmapped_as_custom": true
}
```

This writes `formats/12345678.yaml`. Future files from this study are auto-detected.

#### 3. Convert

```bash
python vlmd_convert.py \
  --input  "/path/to/file.csv" \
  --format formats/hbcd.yaml \
  --output-fields work/vlmd_converted.json \
  --output-lint   work/vlmd_lint_report.json
```

#### 4. Validate

```bash
python vlmd_lint.py \
  --fields work/vlmd_converted.json \
  --report work/vlmd_validation_report.json \
  --title  "My Study"
# Exit 0 = valid, 2 = schema errors found
```

#### 5. LLM fixup (if validation fails)

```bash
python vlmd_fixup.py \
  --lint       work/vlmd_lint_report.json \
  --output     work/vlmd_llm_fixes.json \
  --checkpoint work/vlmd_llm_fixes.checkpoint.json \
  --format     formats/hbcd.yaml \
  --model      azure-gpt-4.1-mini
```

Re-running after a partial failure resumes from the last checkpoint automatically.

#### 6. Merge and write output

```bash
python vlmd_merge.py \
  --converted   work/vlmd_converted.json \
  --fixes       work/vlmd_llm_fixes.json \
  --output-dir  output/ \
  --appl-id     10381046 \
  --hdp-id      HDP01258 \
  --title       "HBCD Study Data Dictionary" \
  --study-label HBCD_DataDictionary \
  --format-name hbcd \
  --validate
```

---

## Format system

### How formats are defined

Each format is a YAML file in `formats/`. The file describes which columns map to which VLMD properties, how to parse categorical levels, and which columns the detector should look for.

```
formats/
  hbcd.yaml         HBCD study data dictionary (25-column CSV)
  redcap.yaml       REDCap data dictionary export
  stata.yaml        Stata .dta files (via pyreadstat)
  cde.yaml          HEAL Common Data Element spreadsheets ("CDE Name" / "Variable Name" / "Permissible Values")
  heal-csv.yaml     A CSV already in the HEAL VLMD layout (constraints.enum, enumLabels, ...); read by healdata_utils, no column mapping
  generic-csv.yaml  Fallback: auto-detects common column names
  {applid}.yaml     Study-specific: saved by the interview flow for unknown formats
  HDP*.yaml, ...    Study-specific mappings saved under other names (same mechanism)
```

The study-specific YAMLs are committed on purpose: each one records a mapping a person confirmed, and its `detection.signature_columns` makes the next file from that study auto-detect.

### Files already in the HEAL CSV layout

`heal-csv.yaml` is the one format with no column mapping. A file whose header has the HEAL CSV columns (`constraints.enum`, `constraints.maxLength`, `enumLabels`, ...) is read by `healdata_utils`' own reader for that layout (`input_reader: heal_csv`), which also brings a file written to an earlier version of the layout (`module`, `encodings`, `ordered`) up to the current one. Empty cells are dropped, so a field carries only what the file filled in. Conversion then runs the same lint, validation and merge as every other format.

Each row is one field, and its `custom` and `standardsMappings` stay on that field, even when every row has the same value (which `healdata_utils` on its own would move up to the document and lose). `custom` can be a `key=value|key=value` string, dotted `custom.*` columns (`custom.unit` becomes `"custom": {"unit": ...}`, `custom.a.b` nests), or both, merged. What does not carry over: the pipeline writes its own document header, so a `schemaVersion` column is dropped. A `constraints.maxLength`, `constraints.minimum` or `constraints.maximum` that isn't a whole number (`1.5`, a date) is kept as written with a `WARNING`, instead of being cut down to an integer or stopping the conversion. The pipeline validates with `healdata_utils`' copy of the v0.3.2 schema, which types all three as integers, so each such value fails validation (exit 2). The HEAL platform's copy, in heal-platform-sdk, allows a decimal `minimum` or `maximum`, so that failure can be a false one ([#136](https://github.com/heal-data-stewards/heal-vlmd-AI-pipeline/issues/136)). If `healdata_utils` cannot read the file, conversion stops with `ERROR: healdata_utils could not read ... as a HEAL CSV` and exit 1.

### Format YAML anatomy

```yaml
format_name: myformat
description: Human-readable description

input_reader: csv          # csv (default), stata, or heal_csv (see "Files already in the HEAL CSV layout" above)

# Column mapping — string for exact name, list to try candidates in order,
# or {combine: [...], separator: ...} to join multiple columns into one value
name_column: "Variable Name"
description_column: "Description"
# description_column:
#   combine: [Description, Header]
#   separator: " | "        # default: " | "
title_column: null         # omit if no source column

type_mapping:
  source_column: "Data Type"
  lookup:
    text:    string
    numeric: number
    date:    date

enum_ordered:
  source_column: "Scale Type"
  trigger_values: [ordinal]   # set enumOrdered=true when column = one of these

section:
  primary_column: "Instrument"
  fallback_column: "Domain"   # used if primary is empty

levels:
  source_column: "Response Options"
  format: pipe_separated       # json_array | pipe_separated | auto_detect
  pair_separator: ","
  choice_separator: "|"
  skip_for_types: [calc]       # source types (type_mapping.source_column, lowercased) whose cell isn't a list of choices: kept in custom, not parsed

related_concepts:
  - url_column:   "Documentation URL"
    source_name:  "MyStudy"
    title_column: "Instrument"
    require_http: true

custom_columns: [Notes, Source, InstrumentID]
capture_unmapped_as_custom: false   # true → everything not mapped goes to custom{}

fixup_prompt: prompts/generic_fixup_prompt.md
system_invariants_prompt: prompts/system_invariants_vlmd.md

detection:
  signature_columns:
    strong:     [unique_col_1, unique_col_2]   # weighted 2x; if any are listed, one must be in the header
    supporting: [common_col_1, common_col_2]   # weighted 1x
  confidence_threshold: 0.6   # the default when left out
  file_extensions: []   # [.dta] for Stata — extension alone is definitive
```

Detection scores each format as (2 × strong columns found + supporting columns found) / (2 × strong listed + supporting listed). A format can win only if it *qualifies*: its score reaches its own `confidence_threshold`, and, if it lists any strong columns, at least one of them is in the header. Supporting columns alone never identify a format, however many match. Among the formats that qualify, the highest score wins.

### Adding a new format

1. Create `formats/{format_name}.yaml` following the anatomy above.
2. Add a format-specific fixup prompt in `prompts/` if needed (or reuse `generic_fixup_prompt.md`).
3. Verify detection scoring: `python vlmd_detect.py --input sample.csv --no-llm`
4. Run `pytest`: `tests/test_detect.py` checks that every format YAML loads and has a unique `format_name`.

No Python changes required for standard column patterns.

### Supported `levels.format` values

| Value | Input looks like | Notes |
|-------|-----------------|-------|
| `json_array` | `[{"value":"1","label":"Yes"}]` | Used by HBCD |
| `pipe_separated` | `1, Yes \| 2, No \| 3, Maybe` | Used by REDCap |
| `comma_separated` | `Yes,No,Maybe` | Values only, no labels |
| `stata_value_labels` | _(from pyreadstat metadata)_ | Handled automatically |
| `auto_detect` | _(unknown)_ | Tries json_array → pipe_separated → comma |

### Available LLM models

| Key | Provider | Model ID | Notes |
|-----|----------|----------|-------|
| `azure-gpt-4.1-mini` | Azure AI Foundry | `gpt-4.1-mini` | Default — fast, high quota |
| `azure-gpt-5.4-mini` | Azure AI Foundry | `gpt-5.4-mini` | |
| `azure-gpt-5.4` | Azure AI Foundry | `gpt-5.4` | |
| `azure-gpt-5.5` | Azure AI Foundry | `gpt-5.5` | Most capable Azure option |
| `azure-gpt-chat-latest` | Azure AI Foundry | `gpt-chat-latest` | |
| `azure-deepseek-v4-pro` | Azure AI Foundry | `DeepSeek-V4-Pro` | |
| `claude-haiku` | Anthropic | `claude-haiku-4-5-20251001` | |
| `claude-sonnet` | Anthropic | `claude-sonnet-4-6` | |

Azure AI Foundry is the primary backend for HEAL. Pass `--model <key>` to override.

---

## Unknown format: the interview flow

When detection fails (no known format matches and LLM can't confidently identify one), the pipeline:

1. Calls the LLM with column names and 5 sample rows
2. Proposes a column-to-VLMD mapping
3. Exits with code `1` and writes `work/{hdp-id}/vlmd_detection.json` with `proposed_mapping`, plus the mapping alone in `work/{hdp-id}/vlmd_proposed_mapping.json` for editing

A bot or developer then:
- Presents the proposed mapping to the user
- Collects corrections through conversation
- Runs `vlmd_interview.py save` with the confirmed mapping

The result is `formats/{applid}.yaml`. Next time a file from this study arrives, it scores at the top of detection automatically — the YAML's `detection.signature_columns` is set to the study's known column names.

---

## Examples

Four synthetic sample dictionaries are included in `examples/` to demonstrate each supported format without real study data or API credentials.

| File | Format | Columns | What it covers |
|------|--------|---------|----------------|
| `examples/hbcd_sample.csv` | HBCD | 25 (full spec) | Continuous, categorical, ordinal, date types; JSON-array levels; branching logic; `url_table` → `relatedConcepts` |
| `examples/redcap_sample.csv` | REDCap | 18 (standard export) | text, radio, checkbox, yesno, slider, dropdown, date field types; pipe-separated choices |
| `examples/generic_sample.csv` | generic-csv | 5 | Common column names (`variable_name`, `label`, `data_type`, `options`, `domain`) auto-matched by candidate lists |
| `examples/heal_sample.csv` | heal-csv | 17 (HEAL layout) | A file already in the HEAL CSV layout: `constraints.*`, `enumLabels`, `missingValues`, `trueValues`/`falseValues`, field-level `custom` |

**Run all of them:**

```bash
python examples/run_examples.py
```

Each example runs `--skip-llm --no-detect` (format explicitly specified, no API calls) and validates the output. Exit 0 = all pass.

**Run one manually:**

```bash
python run_pipeline.py \
  --input  examples/hbcd_sample.csv \
  --format formats/hbcd.yaml \
  --appl-id example_hbcd \
  --title  "HBCD Sample" \
  --skip-llm --no-detect
```

---

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for setting up a development environment, running the tests, linting and formatting with Ruff, and what a pull request needs before review. GitHub Actions (`.github/workflows/ci.yml`) runs `ruff check`, `ruff format --check` and `pytest` on every pull request.

See [DEVELOPMENT.md](DEVELOPMENT.md) for the development workflow: issues and the project board, branch naming, linked issues, and review and merge.

---

## Bot / API integration

The pipeline is designed from the start to be driven by a conversational interface. All interaction points produce structured JSON, and all state lives in files — making it straightforward to wrap in an MCP server, Streamlit app, or REST API.

### Integration points

| Script | What a bot calls it for | Structured output |
|--------|------------------------|-------------------|
| `vlmd_lookup.py --json` | Fetch study info and APPL_ID before asking the user anything | stdout JSON |
| `vlmd_detect.py --input FILE --output-json PATH` | Identify the file format | JSON at `PATH` (`run_pipeline.py` uses `work/{hdp-id}/vlmd_detection.json`) |
| `vlmd_interview.py save` | Save a user-confirmed mapping after conversation | `formats/{applid}.yaml` |
| `run_pipeline.py` | Run the full conversion once study and format are confirmed | Files in `output/`, exit code (table above) |
| `chat_pipeline.py` | The earlier conversational prototype: the same stages as a Python generator that pauses at checkpoints and resumes via `.send()`. vlmd-app's frontend no longer uses it (see [MCP server](#mcp-server)) | `Prompt` objects |

### Conversation state machine

```
User provides HDP_ID + file
        │
        ▼
vlmd_lookup.py
        │  "Study: HBCD / APPL_ID: 10381046 / PI: Smyser. Proceed?"
        │  user confirms ──────────────────────────────────────────────┐
        │                                                              │
        ▼                                                              │
vlmd_detect.py                                                         │
        │                                                              │
        ├── HIGH CONFIDENCE ──→ "This looks like HBCD format."        │
        │                              │ yes → run_pipeline.py ────────┘
        │
        ├── AMBIGUOUS ────────→ "Could be HBCD or REDCap. Which?"
        │                              │ user picks → run_pipeline.py
        │
        └── UNKNOWN ──────────→ "Here's what I found: [proposed mapping]
                                 Does this look right?"
                                       │ user corrects
                                       ▼
                               vlmd_interview.py save
                                       │
                                       ▼
                               run_pipeline.py --format formats/{applid}.yaml
```

### Conversational prototype

`chat_pipeline.py` reorders the same stage functions into a generator with pause points (`ingest -> mapping* -> convert -> confirm_llm_columns* -> fixup -> validate -> merge`). It is not a replacement for `run_pipeline.py`, which stays the batch entry point.

It is no longer what vlmd-app's chat talks to. The frontend calls vlmd-app's `/chat/v2` endpoints, where a tool-calling agent drives the [MCP server](#mcp-server) below. vlmd-app's older `/chat/sessions` endpoints still run this generator, but nothing in the frontend calls them. It still works, and it is a quick way to walk the stages in a terminal:

```bash
python chat_pipeline.py --input demo/demo_dd.csv --hdp-id DEMO001
```

### MCP server

`mcp_server/` exposes the pipeline stages as tools for any MCP client (a chat agent, Claude Desktop, MCP Inspector). The tools are thin wrappers around the `vlmd_*.py` functions and hold no state: every tool takes file paths in and out.

| Tool | Wraps | Notes |
|------|-------|-------|
| `get_file_info` | — | Size and extension of a file |
| `detect_format` | `vlmd_detect.detect` | Also returns row/column counts, column names, sample rows and `mapping` |
| `list_excel_sheets` / `extract_excel_sheet` | `vlmd_excel` | |
| `extract_pdf_table` | `vlmd_pdf.extract` | Uses the LLM |
| `clean_rows` | `vlmd_clean.clean_rows` | HTML, encoding and choice-list cleanup of a CSV; no LLM |
| `convert_to_vlmd` | `vlmd_convert.convert` | Optional `column_overrides` |
| `validate_vlmd` | `vlmd_lint.lint` | Takes a bare field list (`convert_to_vlmd`'s output), not a merged `.vlmd.json` |
| `fixup_flagged_fields` | `vlmd_fixup.fixup` | Uses the LLM; `excluded_columns` keeps source columns out of the prompt; `column_overrides`, as given to `convert_to_vlmd`, adds the chosen columns to the context |
| `list_flagged_fields` | `vlmd_review.list_flagged_fields` | Flagged fields with what fixup proposes |
| `apply_corrections` | `vlmd_review.apply_corrections` | For the client application, not the model |
| `merge_vlmd` | `vlmd_merge.merge` | Final write; returns `valid`, `error_count` and `errors` |
| `save_format_mapping` | `vlmd_interview.save_format` | |

`validate_vlmd` and `merge_vlmd` return `{valid, error_count, errors, truncated}`. Errors are strings, at most 10, with `truncated` set when there were more. The resource `skill://vlmd-conversion` (`mcp_server/skill.md`) holds the instructions for driving the tools conversationally, including which calls need the user's confirmation first.

#### Reviewing a conversion

These support a client that shows the user a mapping screen and a field screen.

- `detect_format` returns `mapping`, `{name, description, title, type, section}`, each the source column a conversion would read or `null`. It comes from the matched format YAML; without one, from the LLM's proposed mapping; without that, from what `generic-csv` recognizes. It is all `null` for Stata files.
- `convert_to_vlmd` takes `column_overrides`, any of those five keys with a column name or `null`, applied on top of the format YAML for that call only. No YAML is written. A value equal to what `mapping` reported changes nothing, so a whole reviewed mapping can be sent back. A column that loses its job is kept in `custom`. An unknown key or column fails the call. For an unrecognized file, pass `formats/generic-csv.yaml` plus the overrides; choices, minimum, maximum and value-label columns can't be set this way, only by saving a format.
- `clean_rows(input_path, output_path)` returns `output_path`, `counts` (`encoding`, `html`, `enum`), `changes` (`{row, field_name, column, kind, before, after}`, `row` being the 1-based data row), `truncated` and `changes_path`. The reply holds at most 50 changes with long text cut off; `changes_path` (`{output stem}.changes.json`) holds them all. See [Cleanup before conversion](#cleanup-before-conversion-no-llm).
- `list_flagged_fields(lint_path, fixes_path=None, offset=0, limit=None)` returns `fields`, every flagged field from `offset`, or at most `limit` of them, each `{name, issues, current, proposed}`, `proposed` being `{property: {before, after}}`; `total`, the number of flagged fields; `issue_counts`, how many fields have each issue, over every page; and `next_offset`, the `offset` of the next page, or `null` after the last (and always without `limit`). `skill.md` tells a chat agent to pass `limit: 50`, so a large dictionary can't fill its context; a review screen leaves it out to get every field. `limit` caps only this reply: every stage still processes every field.
- `apply_corrections(converted_path, output_path, corrections, fixes_path=None)` takes `[{name, action: "accept"|"reject"|"edit", values}]` and writes a fixes file for `merge_vlmd`'s `fixes_path`: accepted AI fixes plus the person's edits, which win. A proposal with no `accept` or `edit` is left out, and each call replaces the file, so send every correction. An emptied value removes the property (`description` stays, as `""`). A client that reads `list_flagged_fields` with a `limit` must collect decisions from every page before calling it, or the AI fixes on the pages it skipped are left out. It returns `output_path`, `applied` (`{name, key, before, after, stage}`), `rejected` (`{name, reason}`: corrections it couldn't use, such as an unknown name or one shared by several rows), `valid`, `error_count`, `errors`, `truncated` and `log_path`.

`apply_corrections` is the one tool that can change a description or title, so only what a person typed may be passed to it. A client that hands this server's tools to a model must leave it out (#91).

Run it from the repo root (it serves streamable HTTP at `/mcp`; needs `mcp>=2.0`, in `requirements.txt`):

```bash
python -m mcp_server.server                      # MCP_SERVER_HOST / MCP_SERVER_PORT, default 127.0.0.1:8090
python mcp_server/verify.py                      # manual smoke test against a running server (MCP_URL)
docker build -f mcp_server/Dockerfile .          # build context is the repo root
```

File paths are resolved on the server's filesystem, and every one must be under the data root, `MCP_DATA_ROOT` (default `work/mcp`, created at startup; `/data` in the Docker image, the volume it shares with vlmd-app's `ai-pipeline`). A relative path is taken relative to the data root. A file argument must name something inside the data root rather than the data root itself; only `merge_vlmd`'s `output_dir` may be the data root. The server refuses to start if the data root is the repo or a directory above it, since tools could then read `.env`, or a directory inside the repo other than `work/` or one under it, since tools could then rewrite the code, formats or prompts. `format_yaml` arguments must instead be under the repo's `formats/`, and a relative one is taken relative to the repo root, so `formats/generic-csv.yaml` works. A tool given any other path returns `success: false` without reading or writing anything. `save_format_mapping` refuses an `applid` that isn't a plain file name or that already has a format YAML, whether a built-in one such as `generic-csv` or a saved study format such as `10154341` (`python vlmd_interview.py save` replaces a saved one, keeping the old one as `.bak`), and `merge_vlmd` refuses an `appl_id`, `study_label` or `file_stem` that would put its output outside `output_dir`. LLM tools read credentials from the server's `.env` or environment.

The server listens on `127.0.0.1` unless `MCP_SERVER_HOST` says otherwise, so other machines can't reach it, and the [MCP SDK's DNS-rebinding protection](https://py.sdk.modelcontextprotocol.io/run/deploy/#before-anything-else-the-host-allowlist) is on. The Docker image sets `0.0.0.0`, because the calling container has to reach it across the container network; keep it private there by not publishing the port beyond the host's loopback, and in Kubernetes by a ClusterIP Service with no ingress. On a non-loopback address the SDK checks no `Host` header unless `MCP_ALLOWED_HOSTS` lists the names callers use (comma-separated, `name:*` for any port, e.g. `mcp-server:*`); other requests then get 421. Browser pages served from one of those names, such as MCP Inspector on `localhost` when `localhost:*` is listed, may call the server; pages on any other site get 403. The image doesn't set it, since the name depends on the deployment, and the server warns at startup when it is missing.

> **Keep the server private.** It has no authentication, so anyone who can reach it can make the LLM-backed tools (`detect_format`'s fallback, `extract_pdf_table`, `fixup_flagged_fields`) run up LLM costs (#109). Run it only where untrusted clients can't reach it.

### Calling the pipeline from Python

Because the pipeline is pure Python, the cleanest integration is a direct import:

```python
import sys

sys.path.insert(0, "/path/to/heal-vlmd-AI-pipeline")

from vlmd_lookup import lookup, confirm_study
from vlmd_detect import detect
from run_pipeline import run
from pathlib import Path

# Look up study and get APPL_ID
appl_id, study_info = lookup("HDP01258")

# Detect format
detection = detect("/path/to/dict.csv", formats_dir="formats")

# Run full conversion
exit_code = run(
    input_file="/path/to/dict.csv",
    format_yaml=detection["format_yaml_path"],
    appl_id=appl_id,
    hdp_id="HDP01258",
    title=study_info["study_name"],
    study_label="MyStudy",
    model="azure-gpt-4.1-mini",
    skip_llm=False,
    no_detect=True,
    no_confirm=True,  # skip the study confirmation prompt
    yes=True,  # never stop for description review
    output_dir=Path("output"),
    dest_dir=Path("/path/to/CleanedDataDictionaries"),
)
```

---

## File structure

```
heal-vlmd-AI-pipeline/
│
├── README.md                    This file
├── AGENTS.md                    Orientation for AI coding agents: commands and architecture
├── CONTRIBUTING.md              Development setup and what a pull request needs before review
├── NDAR_CONVERSION_NOTES.md     Design notes for the NDAR converter, and what is still unbuilt
├── requirements.txt             Python dependencies
├── requirements-dev.txt         requirements.txt + pytest + pinned Ruff
├── ruff.toml                    Ruff lint and format config
├── pytest.ini                   pytest config (test paths, sys.path)
├── .env.template                Copy to .env and fill in API keys
├── .gitignore
├── .git-blame-ignore-revs       Bulk reformat commits for git blame to skip
├── .github/workflows/ci.yml     CI: Ruff + pytest on every PR
│
├── run_pipeline.py              One-command orchestrator (pure Python)
├── chat_pipeline.py             Earlier conversational prototype (same stages as a resumable generator); superseded by mcp_server/ for vlmd-app
├── mcp_server/                  MCP server exposing the stages as tools (server.py, skill.md, verify.py, Dockerfile)
│
├── vlmd_excel.py                Excel pre-processor — one sheet → CSV (no LLM)
├── vlmd_pdf.py                  PDF pre-processor — pdfplumber + LLM → generic-csv CSV
├── vlmd_ndar.py                 NDA data structure definitions → one intermediate CSV per structure (no LLM)
├── vlmd_ndar_lookup.py          Fetch NDA structures by short name and convert a batch
├── vlmd_ndar_catalog.py         Reuse catalog of reviewed NDA structure conversions (lookup, stamp, write)
├── data/ndar-catalog/           One folder per reviewed NDA structure: VLMD json and csv, and entry.json
├── vlmd_lookup.py               HEAL platform lookup — fetches APPL_ID, title, PI
├── vlmd_detect.py               Format detection (rule-based + LLM fallback)
├── vlmd_clean.py                HTML, encoding and choice-list cleanup of a CSV (no LLM)
├── vlmd_convert.py              YAML-driven field mapper (no LLM)
├── vlmd_interview.py            Save unknown format as formats/{applid}.yaml
├── vlmd_lint.py                 Schema validation via healdata_utils
├── vlmd_fixup.py                LLM fixup for flagged rows (chunked, checkpointed)
├── vlmd_description_triage.py   LLM triage for short/placeholder descriptions (proposes, doesn't decide)
├── vlmd_review.py               List flagged fields; apply a person's accept/reject/edit (no LLM)
├── vlmd_merge.py                Write VLMD JSON + CSV + metadata.yaml; gates copy on validation
├── llm_client.py                Azure / Anthropic model registry
├── cli_ui.py                    Shared terminal styling: progress bars, ACTION REQUIRED blocks
├── probe_azure.py               Diagnostic: tries endpoint shapes and deployment names from .env
├── scripts/                     Measurements over other data, run as python -m scripts.<name>
│   └── count_unparsed_choices.py  How many published dictionary fields would be flagged unparsed_choices
│
├── formats/                     Format mapping specs (one YAML per format)
│   ├── hbcd.yaml
│   ├── redcap.yaml
│   ├── stata.yaml
│   ├── cde.yaml
│   ├── heal-csv.yaml
│   ├── generic-csv.yaml
│   ├── ndar_intermediate.yaml   Maps vlmd_ndar.py's output (near-identity)
│   └── {applid}.yaml, HDP*.yaml Study-specific mappings saved by vlmd_interview.py
│
├── prompts/                     LLM prompt files (referenced from format YAMLs)
│   ├── system_invariants_vlmd.md
│   ├── system_detect.md
│   ├── detect_format_prompt.md
│   ├── hbcd_fixup_prompt.md
│   ├── redcap_fixup_prompt.md
│   ├── generic_fixup_prompt.md
│   ├── pdf_extract_prompt.md
│   └── description_triage_prompt.md
│
├── tests/                       pytest suite (offline; run by CI)
│
├── demo/                        Small CSVs for driving chat_pipeline.py by hand
│
├── examples/                    Sample inputs and end-to-end demo
│   ├── hbcd_sample.csv          Synthetic HBCD dictionary (8 rows, 25 columns)
│   ├── redcap_sample.csv        Synthetic REDCap export (8 rows, standard columns)
│   ├── generic_sample.csv       Generic CSV with common column names (8 rows)
│   ├── heal_sample.csv          A CSV already in the HEAL VLMD layout (4 rows)
│   ├── run_examples.py          Runs every example format, validates output, no credentials needed
│   └── output/                  Created by run_examples.py (gitignored)
│
├── work/{hdp-id}/               Intermediate files — gitignored
│   ├── {stem}_extracted.csv     Only for Excel/PDF input
│   ├── vlmd_detection.json
│   ├── vlmd_converted.json
│   ├── vlmd_lint_report.json
│   ├── vlmd_validation_report.json
│   ├── vlmd_description_review.json
│   ├── vlmd_llm_fixes.json
│   └── vlmd_llm_fixes.checkpoint.json
│
└── output/{hdp-id}/             Final VLMD files — gitignored
    ├── input/                   Copy of the input (the extracted CSV for Excel/PDF input)
    └── vlmd/{hdp-id}_{name}/
        ├── {hdp-id}_{name}.vlmd.json
        ├── {hdp-id}_{name}.vlmd.csv
        └── metadata.yaml
```

---

## VLMD schema reference

The target schema is [HEAL VLMD JSON v0.3.2](https://github.com/uc-cdis/heal-platform-sdk/blob/master/heal/vlmd/schemas/heal_json.json).

**Every field must have:**
- `name` — variable identifier as it appears in the data
- `description` — plain-English description of what the variable measures

**Commonly populated:**
- `type` — `number`, `integer`, `string`, `boolean`, `date`, `datetime`, `time`
- `section` — the instrument, form, or domain this variable belongs to
- `constraints.enum` + `enumLabels` — allowed values and their labels for categorical variables
- `enumOrdered` — `true` for ordinal scales
- `relatedConcepts` — links to instrument documentation
- `custom` — any format-specific metadata that doesn't fit the schema

Validation is performed by `healdata_utils.validate_vlmd_json()` (installed via `healdata-utils` in `requirements.txt`).

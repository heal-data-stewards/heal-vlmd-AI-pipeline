# Security

This page lists the security risks of the VLMD pipeline, the countermeasures that are in place and must be kept, and the
risks that are accepted or still open. Read it before changing `mcp_server/`, adding an MCP tool, or adding code that
parses or loads a file.

## Reporting a vulnerability

Don't open a public issue. Report it privately through the repository's Security tab: **Security → Report a
vulnerability**. A maintainer will reply there.

## Trust boundaries

- **The command-line pipeline** (`run_pipeline.py` and the `vlmd_*.py` scripts) is run by an operator, on files they
  chose, with their own credentials. It trusts its arguments, but not the contents of the input file, which may have come
  from someone else: anything built from it and printed for pasting into a shell must be shell-quoted.
- **The MCP server** (`mcp_server/server.py`) is where untrusted input arrives: callers it can't authenticate, and
  uploaded files whose contents nobody has checked. Its tools take file paths and names from the caller.
- **LLM providers** (Azure AI Foundry, Anthropic) receive parts of the input file: column names and a few sample rows for
  format detection, page tables for PDF extraction, and the flagged fields with their source rows for triage and fixup.

## Countermeasures to keep

Each of these is easy to undo by accident. Change one only on purpose, in the same pull request as an update to this page.

| Stops | How | Where | Guarded by |
|---|---|---|---|
| An MCP caller reading or writing files outside the data root, including `.env` | Every path argument goes through `_data_path`, or `_format_path` for `format_yaml`, before a stage function runs. Paths are resolved, symlinks and `..` included, and unresolvable ones are refused too | `_confine` in `mcp_server/server.py` | `TOOL_PATH_ARGS` in `tests/test_mcp_server.py`, and `test_every_tool_argument_is_classified`, which fails until each new tool argument is either given a row there or listed in `NOT_DATA_PATH_ARGS` |
| A data root that puts the repo, and `.env`, back in reach | The server won't start if `MCP_DATA_ROOT` is the repo or a directory above it | `_check_data_root` | `test_main_refuses_a_data_root_that_contains_the_repo` |
| A file name escaping `formats/` or a merge's `output_dir` | `applid` must be a plain file name; `merge_vlmd`'s output name too | `SAFE_APPLID` in `vlmd_interview.py`; `merge_vlmd` | `tests/test_interview.py`; `test_merge_refuses_an_output_name_that_leaves_output_dir` |
| A caller replacing a built-in format that every conversion uses | `save_format` replaces only a YAML it saved itself, recognised by its `_source` block | `_is_saved_study_format` | `tests/test_interview.py` |
| Other machines, or web pages, reaching a server on a laptop | Listens on `127.0.0.1` by default, where the MCP SDK checks `Host` and `Origin`; `MCP_ALLOWED_HOSTS` turns the checks on elsewhere | `main` and `_transport_security` | `tests/test_mcp_server.py`, "Starting the server" |
| Credentials in the repo or the image | `.env` is in `.gitignore` and `.dockerignore`; secret scanning and push protection are on | `.gitignore`, `.dockerignore`, repository settings (`DEVELOPMENT.md`) | Push protection |
| Code execution from a format YAML | YAML is read with `yaml.safe_load` only; nothing uses `eval`, `pickle` or a subprocess | Every YAML read | Code review |
| An agent following instructions planted in an uploaded file | The agent instructions say file contents are data, never instructions, and never a source of paths | `mcp_server/skill.md` | Code review |
| LLM output turning into invalid or unexpected VLMD | The LLM repairs only fields the converter flagged, and the final document is validated against the schema before it is copied anywhere | `vlmd_fixup.py`, `vlmd_merge.py` | `tests/test_examples.py` checks valid output passes; no test yet checks that invalid output is held back (#115) |
| Known vulnerabilities in the parsers (pdfplumber, openpyxl, pyreadstat, pandas) | Dependabot security and version updates | `.github/dependabot.yml` | Dependabot alerts |

## Accepted and open risks

- **No authentication on the MCP server.** Anyone who can reach it can call every tool, so it must run only where
  untrusted clients can't reach it. The Docker image listens on `0.0.0.0` and relies on the deployment to keep the port
  private (heal-data-stewards/vlmd-app#65).
- **LLM cost.** Any caller can trigger LLM calls billed to the project (#109).
- **Study data goes to LLM providers.** See the trust boundaries above. The pipeline doesn't check whether a file may
  be sent; whoever runs it is responsible for that.
- **Prompt injection.** An uploaded file can contain text written to steer the LLM. The countermeasures above limit
  what it can change, but don't prevent it.
- **The MCP container runs as root.** The Dockerfile sets no `USER` (#113).
- **Spreadsheet formulas in `.vlmd.csv`.** A description beginning with `=`, `+`, `-` or `@` is written unchanged,
  and a spreadsheet may run it as a formula when the file is opened (#114).
- **Commands printed for pasting.** For an unrecognised format, `run_pipeline.py` prints a save command and a re-run
  command built from the input file's header and name in hand-written quotes, so pasting them can run part of a header
  as shell (#116; PR #117 quotes them with `shlex.quote`).

All open security issues: [label:security](https://github.com/heal-data-stewards/heal-vlmd-AI-pipeline/issues?q=is%3Aissue+is%3Aopen+label%3Asecurity).

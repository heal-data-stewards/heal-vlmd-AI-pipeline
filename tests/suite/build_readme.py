"""Regenerate the fixture table in README.md from manifest.yaml and failure_modes.yaml.

python tests/suite/build_readme.py           # rewrite README.md
python tests/suite/build_readme.py --check   # exit 1 if README.md is out of date
"""

import sys

import suite_lib

README = suite_lib.SUITE_DIR / "README.md"
BEGIN, END = "<!-- BEGIN GENERATED -->", "<!-- END GENERATED -->"


def _status(case: dict) -> str:
    tier = case.get("tier", "offline")
    if case.get("status") == "xfail":
        return "whole case known to fail"
    n = len(case.get("xfail") or {})
    parts = [] if tier == "offline" else [f"tier: {tier}"]
    if n:
        parts.append(f"{n} of {len(suite_lib.check_ids(case))} checks known to fail")
    return "; ".join(parts) or "passing"


XFAIL_INTRO = """\
Some checks describe the *correct* behavior, which the pipeline does not have yet. Rather than
delete those checks or leave the suite red, each one is marked **xfail** ("expected to fail",
pytest's term) in `manifest.yaml`, with the reason it fails today. In a test run they show as
`xfailed`, not as failures.

- The list below is the pipeline's backlog: each row is a defect the suite found.
- xfail is *strict*: when someone fixes the defect, the check passes, pytest reports it as a
  failure ("XPASS(strict)"), and the fix is not done until the row is deleted from the manifest.
  The list can only shrink.
- A check name is either a property of the whole case (`format`, `rows_in`, `columns_include`,
  `fields_out`, `names_present`, `schema_valid`) or `field:<name>` / `flagged:<name>`, which is
  about one variable in the output. The properties are defined in `manifest.yaml`.
"""


def _cell(text: object) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def generate() -> str:
    cases = suite_lib.load_manifest()
    modes = suite_lib.load_failure_modes()

    out = ["## What failure modes are covered", "", "| Id | Meaning | Fixtures |", "|---|---|---|"]
    for mid, meaning in modes.items():
        used = [f"`{c['id']}`" for c in cases if mid in c["covers"]]
        out.append(
            f"| `{mid}` | {_cell(meaning)} | {', '.join(used) if used else '**not covered yet**'} |"
        )

    known = [
        f"| `{c['id']}` | `{cid}` | {_cell(reason)} |"
        for c in cases
        for cid, reason in (c.get("xfail") or {}).items()
    ] + [
        f"| `{c['id']}` | (whole case) | {_cell(c['xfail_reason'])} |"
        for c in cases
        if c.get("xfail_reason")
    ]
    out += ["", "## Known failures", "", XFAIL_INTRO]
    if known:
        out += ["| Fixture | Check | Why it fails today |", "|---|---|---|"] + known
    else:
        out.append("None.")

    out += [
        "",
        "## Fixtures",
        "",
        "| Fixture under `fixtures/` | Covers | What it checks | Status |",
        "|---|---|---|---|",
    ]
    fixtures_dir = suite_lib.SUITE_DIR / "fixtures"
    for c in cases:
        covers = ", ".join(f"`{m}`" for m in c["covers"])
        # fixture_path, not id/fixture: a case may share another case's file (fixture_dir).
        # Such a case's id isn't in its path, so it is added; the Known failures table
        # names cases by id.
        path = suite_lib.fixture_path(c).relative_to(fixtures_dir).as_posix()
        fixture = f"`{path}`"
        if c.get("fixture_dir", c["id"]) != c["id"]:
            fixture += f" (case `{c['id']}`)"
        out.append(f"| {fixture} | {covers} | {_cell(c['description'])} | {_status(c)} |")
    return "\n".join(out)


def render(readme_text: str) -> str:
    head, _, rest = readme_text.partition(BEGIN)
    _, _, tail = rest.partition(END)
    return f"{head}{BEGIN}\n{generate()}\n{END}{tail}"


def main() -> int:
    current = README.read_text(encoding="utf-8")
    new = render(current)
    if "--check" in sys.argv:
        if new != current:
            print("tests/suite/README.md is out of date; run: python tests/suite/build_readme.py")
            return 1
        return 0
    README.write_text(new, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

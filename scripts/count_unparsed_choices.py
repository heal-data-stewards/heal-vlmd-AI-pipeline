"""Count the fields in published VLMD dictionaries that the converter would flag unparsed_choices.

Runs vlmd_convert.has_unparsed_choices over every *.vlmd.json under a directory, usually a
checkout of https://github.com/uc-cdis/heal-data-dictionaries, to see how often a choice list
held in one value turns up in real dictionaries, and whether a change to the check flags more
or fewer of them. Run it from the repo root so vlmd_convert can be imported:

    python -m scripts.count_unparsed_choices ../heal-data-dictionaries
    python -m scripts.count_unparsed_choices ../heal-data-dictionaries --show 20

To compare two versions of the check, run it on each branch against the same checkout.
"""

import argparse
import json
import sys
from pathlib import Path

from vlmd_convert import has_unparsed_choices


def fields_with_an_enum(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    # Dictionaries written by older healdata_utils keep their fields under "data_dictionary".
    fields = data.get("fields") or data.get("data_dictionary") or []
    return [f for f in fields if (f.get("constraints") or {}).get("enum")]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path, help="searched recursively for *.vlmd.json")
    parser.add_argument(
        "--show", type=int, default=0, metavar="N", help="also print the first N flagged fields"
    )
    args = parser.parse_args(argv)

    files = sorted(args.directory.rglob("*.vlmd.json"))
    if not files:
        print(f"No *.vlmd.json files under {args.directory}", file=sys.stderr)
        return 1
    total = 0
    flagged = []
    for path in files:
        for field in fields_with_an_enum(path):
            total += 1
            if has_unparsed_choices(field):
                flagged.append((path.relative_to(args.directory), field))

    print(f"{len(files)} files, {total} fields with an enum, {len(flagged)} flagged")
    for path, field in flagged[: args.show]:
        enum = json.dumps(field["constraints"]["enum"], ensure_ascii=False)
        print(f"  {path}  {field.get('name')}: {enum[:100]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

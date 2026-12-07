"""A person's review of the flagged fields: list them, then apply what they decided. No LLM.

list_flagged_fields() joins the converter's lint report with what LLM fixup proposed.
apply_corrections() turns the person's accept / reject / edit choices into a fixes file
that vlmd_merge.merge() takes, and validates the result. A proposal reaches that file
only if the person accepted it, and only a person's edit can change a description or
title, so apply_corrections() must be given what a person submitted, never text a model
wrote.
"""

import copy
import json
from collections import Counter
from pathlib import Path

from vlmd_merge import (
    PROTECTED_KEYS,
    REMOVE_KEY,
    merge_fixes,
    normalize_fields,
    validation_errors,
)

ACTIONS = ("accept", "reject", "edit")

TEXT_KEYS = ("description", "title", "section", "type", "format")
OBJECT_KEYS = ("constraints", "enumLabels", "custom")
STRING_LIST_KEYS = ("missingValues", "trueValues", "falseValues")
OBJECT_LIST_KEYS = ("relatedConcepts", "standardsMappings")
EDITABLE_KEYS = TEXT_KEYS + OBJECT_KEYS + STRING_LIST_KEYS + OBJECT_LIST_KEYS + ("enumOrdered",)

# Emptying a property removes it (description stays, since every field must have one).
_EMPTY = (None, "", {}, [])


def _value_problem(key: str, value) -> str | None:
    """Why `value` can't be written to this property, or None.

    This only checks the shape, so the writer can't crash on it. Whether it is a
    legal VLMD value (a known type, say) is the schema validator's answer.
    """
    if key not in EDITABLE_KEYS:
        return f"{key!r} is not a property that can be edited"
    if value in _EMPTY:
        return None
    if key in TEXT_KEYS and not isinstance(value, str):
        return f"{key} must be text"
    if key in OBJECT_KEYS and not isinstance(value, dict):
        return f"{key} must be an object"
    strings = isinstance(value, list) and all(isinstance(v, str) for v in value)
    if key in STRING_LIST_KEYS and not strings:
        return f'{key} must be a list of text values, e.g. ["-99"]'
    if key in OBJECT_LIST_KEYS and not (
        isinstance(value, list) and all(isinstance(v, dict) for v in value)
    ):
        return f"{key} must be a list of objects"
    if key == "enumOrdered" and not isinstance(value, bool):
        return "enumOrdered must be true or false"
    if key == "constraints" and "enum" in value:
        enum = value["enum"]
        if not (isinstance(enum, list) and all(isinstance(v, str) for v in enum)):
            return 'constraints.enum must be a list of text values, e.g. ["1", "2"]'
    return None


def _load_list(path: str, what: str) -> list:
    if not Path(path).is_file():
        raise ValueError(f"There is no {what} at {path}.")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError(f"{path} is not a {what}: expected a list of objects.")
    return data


def _ai_fixes(fixes_path: str | None) -> dict[str, dict]:
    """Field name -> the properties the LLM may propose, from a fixup output file."""
    if not fixes_path:
        return {}
    fixes: dict[str, dict] = {}
    for fix in _load_list(fixes_path, "fixes file"):
        name = fix.get("name")
        if isinstance(name, str):
            fixes.setdefault(name, {}).update(
                {
                    k: v
                    for k, v in fix.items()
                    if k not in PROTECTED_KEYS and v not in _EMPTY and not _value_problem(k, v)
                }
            )
    return fixes


def _proposed(fix: dict, field: dict) -> dict:
    return {
        key: {"before": field.get(key), "after": value}
        for key, value in fix.items()
        if value != field.get(key)
    }


def list_flagged_fields(lint_path: str, fixes_path: str | None = None) -> list[dict]:
    """The flagged fields, each {name, issues, current, proposed}.

    current is the converted field before any fix; proposed is {key: {before, after}}
    for what LLM fixup would change, and empty when it changed nothing. A name used by
    several rows is listed once, with the extra issue "duplicate_name".
    """
    records = _load_list(lint_path, "lint report")
    fixes = _ai_fixes(fixes_path)
    flagged: dict[str, dict] = {}
    for record in records:
        name = record.get("name")
        field = record.get("vlmd_field_draft") or {}
        issues = list(record.get("issues") or [])
        earlier = flagged.get(name)
        if earlier:
            issues = list(dict.fromkeys(earlier["issues"] + issues + ["duplicate_name"]))
        flagged[name] = {
            "name": name,
            "issues": issues,
            # merge_fixes applies a fix to the last row with a name, so show that one.
            "current": field,
            "proposed": _proposed(fixes.get(name, {}), field),
        }
    return list(flagged.values())


def apply_corrections(
    converted_path: str,
    output_path: str,
    corrections: list[dict],
    fixes_path: str | None = None,
    log_path: str | None = None,
) -> dict:
    """Write the fixes file a person's review calls for, and validate the result.

    corrections is a list of {"name", "action": "accept" | "reject" | "edit",
    "values": {property: value}} with values only for "edit". The file at
    output_path holds the accepted LLM fixes plus the person's edits, which win;
    a field with no correction gets nothing. fixes_path is LLM fixup's own output,
    and every call must carry all the corrections wanted, since the file is
    rewritten rather than added to.

    Returns {"applied": [{name, key, before, after}], "rejected": [{name, reason}],
    "valid": bool, "errors": [str]}. rejected lists corrections that couldn't be
    used (not the person's own "reject" choices); the others are still applied.
    log_path, if given, records what was applied, by whom, and what was declined.
    Raises ValueError for unreadable inputs, without writing anything.
    """
    if not isinstance(corrections, list):
        # Reported like every other unusable input.
        raise ValueError("corrections must be a list.")  # noqa: TRY004
    inputs = {Path(p).resolve() for p in (converted_path, fixes_path) if p}
    if any(p and Path(p).resolve() in inputs for p in (output_path, log_path)):
        raise ValueError("output_path must not be one of the input files.")
    fields = _load_list(converted_path, "converted fields file")
    ai_fixes = _ai_fixes(fixes_path)
    by_name = {f.get("name"): f for f in fields}
    name_counts = Counter(f.get("name") for f in fields)

    def name_of(correction) -> str:
        name = correction.get("name") if isinstance(correction, dict) else None
        return name if isinstance(name, str) else ""

    listed = Counter(name_of(c) for c in corrections)

    fixes, applied, declined, rejected = [], [], [], []
    seen = set()
    for correction in corrections:
        name = name_of(correction)
        if name in seen:
            continue
        seen.add(name)
        reason = None
        action = correction.get("action") if isinstance(correction, dict) else None
        values = correction.get("values") if action == "edit" else None
        if name not in by_name:
            reason = "there is no field with this name"
        elif listed[name] > 1:
            reason = "it was listed more than once"
        elif name_counts[name] > 1:
            reason = (
                f"{name_counts[name]} rows share this name, so it can't be told which one "
                "to change; rename them in the source file"
            )
        elif action not in ACTIONS:
            reason = f"action must be one of {', '.join(ACTIONS)}"
        elif action == "edit":
            if not isinstance(values, dict) or not values:
                reason = "an edit needs the new values"
            else:
                problems = [p for k, v in values.items() if (p := _value_problem(k, v))]
                reason = "; ".join(problems) or None
        if reason:
            rejected.append({"name": name, "reason": reason})
            continue

        field = by_name[name]
        # Exactly what list_flagged_fields showed: fixup returns whole fields, mostly unchanged.
        shown = _proposed(ai_fixes.get(name, {}), field)
        if action == "reject":
            declined.extend({"name": name, "key": key, **change} for key, change in shown.items())
            continue
        proposal = {key: change["after"] for key, change in shown.items()}

        fix, removals = dict(proposal), []
        for key, value in (values or {}).items():
            if value in _EMPTY and key != "description":
                fix.pop(key, None)
                removals.append(key)
            else:
                fix[key] = "" if value is None else value
        for key in list(fix) + removals:
            before, after = field.get(key), fix.get(key)
            if before == after:
                continue
            from_ai = key in proposal and proposal[key] == after
            applied.append(
                {
                    "name": name,
                    "key": key,
                    "before": before,
                    "after": after,
                    "stage": "ai-fix" if from_ai else "user-correction",
                }
            )
        if removals:
            fix[REMOVE_KEY] = removals
        if fix:
            fixes.append({"name": name, **fix})

    merged = normalize_fields(merge_fixes(copy.deepcopy(fields), fixes))
    valid, errors = validation_errors(
        {"schemaVersion": "0.3.2", "title": "HEAL Study Data Dictionary", "fields": merged}
    )

    Path(output_path).write_text(json.dumps(fixes, indent=2, ensure_ascii=False), encoding="utf-8")
    if log_path:
        Path(log_path).write_text(
            json.dumps(
                {"applied": applied, "declined": declined, "rejected": rejected},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return {"applied": applied, "rejected": rejected, "valid": valid, "errors": errors}

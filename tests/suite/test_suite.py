"""Data-dictionary test suite: runs each manifest case through the offline stages and
checks the properties in its `expect` block. See README.md for what each fixture covers.

Every assertion in a case is its own test (`test_check[<case>::<check>]`), so a case can be
partly passing; a check the pipeline can't pass yet is listed under the case's `xfail` map.

    pytest tests/suite                 # offline cases
    pytest tests/suite --run-local     # also cases that read files from sources.local.yaml
    pytest tests/suite --run-llm       # also cases that call an LLM

Unlike the rest of tests/, this suite runs `run_pipeline.run()` end to end (the runner for
llm-tier cases) and has an opt-in tier that calls an LLM; see tests/AGENTS.md.
"""

import sys

import pytest
import suite_lib

# --- Manifest checks ---
# One test per assertion in a case's `expect` block, run against that case's fixture.


def _params():
    params = []
    for case in suite_lib.load_manifest():
        for check_id in suite_lib.check_ids(case):
            marks = []
            reason = (case.get("xfail") or {}).get(check_id)
            if case.get("status") == "xfail":
                reason = reason or case["xfail_reason"]
            if reason:
                # raises=AssertionError: only a failed check counts as the known failure; a
                # crash in a stage (convert raising, say) still fails the run.
                marks.append(pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason))
            params.append(pytest.param(case, check_id, id=f"{case['id']}::{check_id}", marks=marks))
    return params


@pytest.fixture(scope="session")
def runs(tmp_path_factory, request):
    """Each case is run once and shared by all of its checks: offline cases through the
    offline stages, llm cases through the whole pipeline with the LLM steps on."""
    cache: dict[str, dict] = {}

    def get(case):
        if case["id"] not in cache:
            work = tmp_path_factory.mktemp(case["id"])
            if case.get("tier", "offline") == "llm":
                cache[case["id"]] = suite_lib.run_pipeline_case(case, work, skip_llm=False)
            else:
                cache[case["id"]] = suite_lib.run_offline(case, work)
        return cache[case["id"]]

    return get


@pytest.mark.parametrize("case,check_id", _params())
def test_check(case, check_id, runs, request):
    tier = case.get("tier", "offline")
    if tier == "llm" and not request.config.getoption("--run-llm"):
        pytest.skip("needs LLM credentials; pass --run-llm")
    if tier == "local" and not request.config.getoption("--run-local"):
        pytest.skip("needs local source files; pass --run-local")
    if tier == "local":
        pytest.skip("tier 'local' has no runner yet")

    errors = suite_lib.check_one(case, runs(case), check_id)
    assert not errors, "; ".join(errors)


# --- Checks a run can't evaluate ---
# check_one on a run without a detection result or lint report (the llm-tier runner's
# output) reports an error rather than reading the missing data as empty.


@pytest.mark.parametrize(
    "check_id,expect",
    [
        ("format", {"format": None}),
        ("rows_in", {"rows_in": 3}),
        ("columns_include", {"columns_include": ["x"]}),
        ("flagged:x", {"flagged": ["x"]}),
        ("not_flagged:x", {"not_flagged": ["x"]}),
    ],
)
def test_check_needing_detect_or_lint_fails_on_a_final_output_only_run(check_id, expect):
    run = {"pipeline_rc": 0, "lint_rc": 0, "fields": [{"name": "x"}]}
    errors = suite_lib.check_one({"expect": expect}, run, check_id)
    assert errors and "doesn't produce" in errors[0]


@pytest.mark.parametrize("check_id", ["format", "rows_in", "columns_include", "fields_out"])
def test_check_fails_when_sheet_extraction_failed(check_id):
    """An offline run that stopped at sheet extraction has no detection result; `format: null`
    must not read that as "not a known format"."""
    case = {"expect": {"format": None, "rows_in": 0, "columns_include": [], "fields_out": 0}}
    run = {"input": "x.xlsx", "extract_rc": 1}
    errors = suite_lib.check_one(case, run, check_id)
    assert errors and "extract_rc=1" in errors[0]


# --- Command-line options ---


def test_suite_options_are_accepted_from_the_repo_root(tmp_path):
    """--run-llm must parse when pytest starts from the repo root, where tests/suite/conftest.py
    isn't loaded before the command line is."""
    import subprocess

    root = suite_lib.SUITE_DIR.parent.parent
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--run-llm", "--run-local", "--co", "-q",
         "-p", "no:cacheprovider", "tests/test_llm_client.py"],
        check=False, cwd=root, capture_output=True, text=True,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- The llm-tier runner ---
# run_pipeline_case is exercised with the LLM steps off, so CI checks it without credentials.


def test_pipeline_runner_without_llm(tmp_path):
    """The runner used for tier-llm cases works end to end; checked with the LLM steps off."""
    case = next(c for c in suite_lib.load_manifest() if c["id"] == "redcap-slider-minimal")
    run = suite_lib.run_pipeline_case(case, tmp_path, skip_llm=True)
    assert run["pipeline_rc"] in (0, 2), run
    assert len(run["fields"]) == 11
    assert not suite_lib.check_one(case, run, "fields_out")


# --- Consistency of the suite's own files ---
# Generated fixtures, the manifest and the generated README agree with their sources.


def test_synthetic_fixtures_match_generator():
    import make_synthetic

    stale = [
        case_id
        for case_id, gen in make_synthetic.GENERATORS.items()
        if (make_synthetic.FIXTURES / case_id / "input.csv").read_bytes() != gen()
    ]
    assert not stale, f"edit make_synthetic.py, not the fixtures; out of date: {stale}"


def test_manifest_is_consistent():
    modes = suite_lib.load_failure_modes()
    ids = set()
    for case in suite_lib.load_manifest():
        assert case["id"] not in ids, f"duplicate case id {case['id']}"
        ids.add(case["id"])
        # An unknown key is ignored by the runner, so a misspelt one would pass untested.
        unknown = set(case) - suite_lib.CASE_KEYS
        assert not unknown, f"{case['id']}: unknown case keys {unknown}"
        unknown = set(case.get("expect") or {}) - suite_lib.EXPECT_KEYS
        assert not unknown, f"{case['id']}: unknown expect keys {unknown}"
        for field, want in (case.get("expect", {}).get("fields") or {}).items():
            unknown = set(want) - suite_lib.FIELD_KEYS
            assert not unknown, f"{case['id']}: field {field}: unknown keys {unknown}"
        tier = case.get("tier", "offline")
        assert tier in suite_lib.TIERS, f"{case['id']}: unknown tier {tier!r}"
        assert case.get("status", "active") in ("active", "xfail"), f"{case['id']}: bad status"
        if tier == "llm":
            offline_only = set(case.get("expect") or {}) & set(suite_lib.OFFLINE_ONLY_CHECKS)
            assert not offline_only, (
                f"{case['id']}: tier llm sees only the final output, so it can't check "
                f"{offline_only}"
            )
        unknown = set(case.get("covers", [])) - set(modes)
        assert not unknown, f"{case['id']}: unknown failure-mode ids {unknown}"
        assert case.get("covers"), f"{case['id']}: covers is empty"
        assert case.get("expect"), f"{case['id']}: expect is empty"
        if case.get("status") == "xfail":
            assert case.get("xfail_reason"), f"{case['id']}: xfail needs xfail_reason"
        stale = set(case.get("xfail") or {}) - set(suite_lib.check_ids(case))
        assert not stale, f"{case['id']}: xfail entries match no check: {stale}"
        if case.get("tier", "offline") != "local":
            assert suite_lib.fixture_path(case).exists(), f"{case['id']}: fixture file missing"


def test_readme_is_up_to_date():
    import build_readme

    assert build_readme.render(build_readme.README.read_text(encoding="utf-8")) == (
        build_readme.README.read_text(encoding="utf-8")
    ), "tests/suite/README.md is out of date; run: python tests/suite/build_readme.py"

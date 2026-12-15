"""Fixtures shared by every test file.

Put a fixture here only when more than one test file needs it, or when it
must apply to every test (autouse), like keeping run_pipeline's scratch files
out of the repo. A fixture used by one file belongs in that file. Command-line
options go here too, whichever directory uses them, since pytest only reads
options from conftest files it loads before parsing the command line.
"""

import pytest

import run_pipeline


def pytest_addoption(parser):
    """Opt-in tiers of the data-dictionary suite (tests/suite/). Registered here rather than
    in tests/suite/conftest.py so `pytest --run-llm` works from the repo root, where pytest
    doesn't load that conftest before parsing the command line."""
    parser.addoption(
        "--run-llm",
        action="store_true",
        help="Also run suite cases that need LLM credentials (tier: llm)",
    )
    parser.addoption(
        "--run-local",
        action="store_true",
        help="Also run suite cases that need local source files (tier: local)",
    )


@pytest.fixture(autouse=True)
def isolated_work_dir(tmp_path, monkeypatch):
    """Keep run_pipeline's intermediate JSON out of the repo's work/ directory.

    run() always writes under the module-level WORK_DIR; output_dir is a
    parameter, so tests pass a tmp_path for that themselves.
    """
    work_dir = tmp_path / "work"
    monkeypatch.setattr(run_pipeline, "WORK_DIR", work_dir)
    return work_dir

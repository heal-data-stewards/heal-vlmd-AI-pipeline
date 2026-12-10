"""Setup for the data-dictionary suite in this directory.

Puts the repo root and tests/suite/ on sys.path, so test_suite.py and the suite's scripts
can `import suite_lib`. The suite's --run-llm and --run-local options are registered in
tests/conftest.py instead: pytest reads options only from conftest files it loads at
startup, which this one isn't when pytest runs from the repo root.
"""

import sys
from pathlib import Path

SUITE = Path(__file__).parent
ROOT = SUITE.parent.parent
for p in (str(ROOT), str(SUITE)):
    if p not in sys.path:
        sys.path.insert(0, p)

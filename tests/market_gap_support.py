"""Load the #78 research scripts, which are not a package, for their tests."""

import importlib
import sys
from pathlib import Path
from types import ModuleType

from mutation_copy import require_path

RESEARCH = require_path(Path(__file__).resolve().parents[1] / "scripts" / "research")


def _load(name: str) -> ModuleType:
    """Import one script by name. The scripts import each other by the same names."""
    if str(RESEARCH) not in sys.path:
        sys.path.append(str(RESEARCH))
    return importlib.import_module(name)


features = _load("market_gap_features")
data = _load("market_gap_data")
score = _load("market_gap_score")
round_script = _load("market_gap_round")
coverage = _load("market_gap_coverage")

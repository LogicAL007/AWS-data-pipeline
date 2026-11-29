"""Mirror Airflow's runtime import path: DAGs and tests import plugin modules by name."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))

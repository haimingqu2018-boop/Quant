"""B2 评审（第二轮）的复现用例。复用 tests/conftest.py 里的辅助函数，以 qhelpers 的名字导入。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[2] / "tests" / "conftest.py"
_spec = importlib.util.spec_from_file_location("qhelpers", _SOURCE)
qhelpers = importlib.util.module_from_spec(_spec)
sys.modules["qhelpers"] = qhelpers
_spec.loader.exec_module(qhelpers)

quant_home = qhelpers.quant_home

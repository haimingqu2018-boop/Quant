"""R2 评审（策略框架与调仓频率）的复现用例。复用 tests/conftest.py 里的辅助函数，以 qhelpers 的名字导入。

运行（在仓库根目录）：
    PYTHONPATH=src PYTHONUTF8=1 python -m pytest -q -p no:cacheprovider review/tests_r2

test_r2_equivalence.py（与升级前的差分）和 test_r2_checks.py（查过没问题的地方）应当通过；
其余每条用例断言「应当如此」的行为，在提交 98be4f6 上失败（41 条）。详见 review/R2_strategy_review.md。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

_SOURCE = Path(__file__).resolve().parents[2] / "tests" / "conftest.py"
_spec = importlib.util.spec_from_file_location("qhelpers", _SOURCE)
qhelpers = importlib.util.module_from_spec(_spec)
sys.modules["qhelpers"] = qhelpers
_spec.loader.exec_module(qhelpers)

quant_home = qhelpers.quant_home


@pytest.fixture
def write_calendar(tmp_path, monkeypatch):
    """返回一个函数：把给定的交易日写成交易日历（可以反复调用，模拟日历被更新）。"""
    from quant.data import calendar

    monkeypatch.setenv("QUANT_HOME", str(tmp_path))

    def write(days) -> pd.DatetimeIndex:
        days = pd.DatetimeIndex(days).sort_values()
        target = calendar.calendar_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"date": days}).to_parquet(target, index=False)
        calendar._load.cache_clear()
        return days

    yield write
    calendar._load.cache_clear()

"""R3a 评审（组合风控的计算逻辑）的复现用例。

运行（在仓库根目录）：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 PYTHONPATH=src .venv/Scripts/python.exe -m pytest review/tests_r3a -q

复用 tests/conftest.py 里的合成数据辅助函数（以 qhelpers 的名字导入），不读 research/ 下的任何行情缓存，
不使用 2024-01-02 之后的真实行情。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "tests" / "conftest.py"
_spec = importlib.util.spec_from_file_location("qhelpers", _SOURCE)
qhelpers = importlib.util.module_from_spec(_spec)
sys.modules["qhelpers"] = qhelpers
_spec.loader.exec_module(qhelpers)

quant_home = qhelpers.quant_home
Scripted = qhelpers.Scripted
make_bars = qhelpers.make_bars
make_costs = qhelpers.make_costs
make_market = qhelpers.make_market
make_universe = qhelpers.make_universe


@pytest.fixture
def journal_path_for(quant_home):
    """返回一个函数：给出某个账户日志文件的绝对路径。"""
    from quant.paper import ledger

    return ledger.journal_path

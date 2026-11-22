"""R1 评审（控制面）的复现用例。复用 tests/conftest.py 里的辅助函数，以 qhelpers 的名字导入。

每条用例断言「应当如此」的行为，在提交 a85404f 的代码下失败。
"""

from __future__ import annotations

import importlib.util
import shutil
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


@pytest.fixture
def project(quant_home):
    """与 tests/test_control.py 的 project 相同：配置目录、一个模拟盘账户 acct、写进原始层的合成行情。"""
    import r1util

    shutil.copytree(_ROOT / "config", quant_home / "config")
    (quant_home / "config" / "universe_etf.toml").write_text(
        '[benchmark]\nsymbol = "000300.SH"\nkind = "index"\n'
        + "".join(
            f'[[etf]]\nsymbol = "{s}"\nasset_class = "x"\n'
            f't0 = {"true" if s == "518880.SH" else "false"}\n'
            f'limit = [{{ from = "1990-01-01", pct = 0.10 }}]\n'
            for s in r1util.SYMBOLS
        ),
        encoding="utf-8",
    )
    market, days = r1util.account()
    market = qhelpers.make_market(market.bars, {}, days)
    r1util.write_raw(market)
    r1util.write_symbol("000300.SH", market.bars[r1util.SYMBOLS[0]])
    return market, days

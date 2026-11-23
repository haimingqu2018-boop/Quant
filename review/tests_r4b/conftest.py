"""R4b 评审（流程与掌控：封存期、前向跟踪、CLI/配置可控性）的复现用例。

运行（在仓库根目录）：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 PYTHONPATH=src .venv/Scripts/python.exe -m pytest review/tests_r4b -q -p no:randomly

只在自己的临时家目录（QUANT_HOME=tmp_path）里落盘，绝不碰真实的 data/、research/、runs/。
复用 tests/conftest.py 的合成行情辅助函数。
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "tests" / "conftest.py"
_spec = importlib.util.spec_from_file_location("qhelpers_b", _SOURCE)
qhelpers = importlib.util.module_from_spec(_spec)
sys.modules["qhelpers_b"] = qhelpers
_spec.loader.exec_module(qhelpers)

# r1util 需要 `conftest` 这个名字能在 sys.path 里找到（tests/ 目录）
sys.path.insert(0, str(_ROOT / "tests"))

REAL_CONFIG = _ROOT / "config"

make_bars = qhelpers.make_bars
make_costs = qhelpers.make_costs
make_market = qhelpers.make_market
make_universe = qhelpers.make_universe


@pytest.fixture
def quant_home(tmp_path, monkeypatch):
    """临时工程家目录 + 覆盖 2014~2027 工作日的交易日历（不复制任何配置）。"""
    from quant.data import calendar

    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    days = pd.bdate_range("2014-01-01", "2027-12-31")
    target = calendar.calendar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(target, index=False)
    calendar._load.cache_clear()
    yield tmp_path
    calendar._load.cache_clear()


@pytest.fixture
def home(quant_home):
    """临时工程：真实 config/ 复制过来 + 空的 research/ + 交易日历。

    所有对配置的改写都发生在这一份副本上，真项目的 config/research.toml 一个字节都不动。
    """
    shutil.copytree(REAL_CONFIG, quant_home / "config")
    (quant_home / "research").mkdir(parents=True, exist_ok=True)
    return quant_home


@pytest.fixture
def project_home(home):
    """带合成行情账户的临时工程（与 tests/conftest.py 的 project 夹具同源）。"""
    import r1util

    (home / "config" / "universe_etf.toml").write_text(
        '[benchmark]\nsymbol = "000300.SH"\nkind = "index"\n'
        + "".join(
            f'[[etf]]\nsymbol = "{s}"\nasset_class = "x"\n'
            f"t0 = {'true' if s == '518880.SH' else 'false'}\n"
            f'limit = [{{ from = "1990-01-01", pct = 0.10 }}]\n'
            for s in r1util.SYMBOLS
        ),
        encoding="utf-8",
    )
    market, days = r1util.account()
    r1util.write_raw(market)
    r1util.write_symbol("000300.SH", market.bars[r1util.SYMBOLS[0]])
    yield market, days


def read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

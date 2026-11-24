"""共享依赖：懒加载 market, universe 等重量级对象。"""

from __future__ import annotations

from functools import lru_cache

from quant.config import load_universe, load_costs
from quant.market import MarketData


@lru_cache(maxsize=1)
def get_universe():
    return load_universe()


@lru_cache(maxsize=1)
def get_costs():
    return load_costs()


@lru_cache(maxsize=1)
def get_market():
    return MarketData.load(get_universe())

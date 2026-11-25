"""共享依赖：懒加载 market, universe 等重量级对象。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from quant import paths
from quant.config import load_costs, load_universe
from quant.market import MarketData

# 配置文件 mtime 缓存，用于检测配置变更
_cache_timestamps: dict[Path, float] = {}


def _check_fresh(path: Path) -> bool:
    """检查配置文件是否变更（通过 mtime）。"""
    if not path.exists():
        return True
    mtime = path.stat().st_mtime
    if _cache_timestamps.get(path) != mtime:
        _cache_timestamps[path] = mtime
        return False
    return True


@lru_cache(maxsize=1)
def _load_universe_cached(path_str: str):
    return load_universe(Path(path_str))


def get_universe():
    """加载标的池，配置变更时自动重新加载。"""
    path = paths.config_dir() / "universe_etf.toml"
    if not _check_fresh(path):
        _load_universe_cached.cache_clear()
    return _load_universe_cached(str(path))


@lru_cache(maxsize=1)
def _load_costs_cached(path_str: str):
    return load_costs(Path(path_str))


def get_costs():
    """加载费率配置，配置变更时自动重新加载。"""
    path = paths.config_dir() / "costs.toml"
    if not _check_fresh(path):
        _load_costs_cached.cache_clear()
    return _load_costs_cached(str(path))


def get_market():
    """加载市场数据（不缓存，因为依赖 universe，universe 变更时 market 也需刷新）。"""
    return MarketData.load(get_universe())

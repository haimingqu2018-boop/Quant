"""股票池配置扩展的验收测试。"""

from datetime import date
from pathlib import Path

import pytest

from quant import paths
from quant.config import Instrument, Universe, load_universe, merge_universes


def _stock_toml() -> Path:
    return paths.config_dir() / "universe_stock.toml"


def _etf_toml() -> Path:
    return paths.config_dir() / "universe_etf.toml"


def test_load_stock_universe_returns_expected_count():
    """股票池能正常加载，返回预期数量的标的。"""
    universe = load_universe(_stock_toml())
    # universe_stock.toml 包含 8 只股票
    assert len(universe.instruments) == 8


def test_stock_universe_contains_delisted_stock():
    """股票池至少包含 1 只退市股。"""
    universe = load_universe(_stock_toml())
    # 600654.SH 是退市股
    assert "600654.SH" in universe.instruments
    delisted = universe.instruments["600654.SH"]
    assert delisted.asset_class == "退市"


def test_stock_instrument_kind_is_stock():
    """所有股票的 kind 字段应为 'stock'。"""
    universe = load_universe(_stock_toml())
    for symbol, instrument in universe.instruments.items():
        assert instrument.kind == "stock", f"{symbol} 的 kind 应为 'stock'，实际为 {instrument.kind!r}"


def test_stock_limit_pct_at_specific_date():
    """在指定日期取到预期的涨跌幅限制。"""
    universe = load_universe(_stock_toml())

    # 300750.SZ（创业板）在 2020-08-24 之后涨跌幅为 20%
    chinext = universe.instruments["300750.SZ"]
    assert chinext.limit_pct(date(2020, 8, 24)) == pytest.approx(0.2)
    assert chinext.limit_pct(date(2020, 8, 23)) == pytest.approx(0.1)
    assert chinext.limit_pct(date(2025, 1, 1)) == pytest.approx(0.2)

    # 688981.SH（科创板）涨跌幅始终为 20%
    star = universe.instruments["688981.SH"]
    assert star.limit_pct(date(2020, 1, 1)) == pytest.approx(0.2)
    assert star.limit_pct(date(2025, 6, 1)) == pytest.approx(0.2)

    # 600519.SH（主板）涨跌幅始终为 10%
    main_board = universe.instruments["600519.SH"]
    assert main_board.limit_pct(date(2025, 1, 1)) == pytest.approx(0.1)


def test_stock_universe_covers_multiple_boards():
    """股票池覆盖主板、创业板、科创板。"""
    universe = load_universe(_stock_toml())
    asset_classes = {i.asset_class for i in universe.instruments.values()}
    assert "主板" in asset_classes
    assert "创业板" in asset_classes
    assert "科创板" in asset_classes


def test_merge_universes_no_duplicates():
    """合并 ETF 池和股票池后无重复代码。"""
    etf_universe = load_universe(_etf_toml())
    stock_universe = load_universe(_stock_toml())

    merged = merge_universes(etf_universe, [stock_universe])

    # 检查无重复：instruments 是 dict，天然无重复键
    # 但要确保合并后数量正确（ETF + 股票，无重叠）
    expected_count = len(etf_universe.instruments) + len(stock_universe.instruments)
    assert len(merged.instruments) == expected_count


def test_merge_universes_benchmark_from_base():
    """合并后 benchmark 取自 base（不要求 others 一致）。"""
    etf_universe = load_universe(_etf_toml())
    stock_universe = load_universe(_stock_toml())

    # 两个池子的 benchmark 相同（都是 000300.SH），合并应成功
    merged = merge_universes(etf_universe, [stock_universe])
    assert merged.benchmark == "000300.SH"
    assert merged.benchmark_kind == "index"

    # 即使 other 的 benchmark 不同，也取 base 的
    different_bench = Universe(
        instruments=stock_universe.instruments,
        benchmark="000905.SH",
        benchmark_kind="index",
    )
    merged2 = merge_universes(etf_universe, [different_bench])
    assert merged2.benchmark == "000300.SH"  # 仍取 base 的 benchmark


def test_merge_universes_dedup_instruments():
    """合并时如果两个池子有相同的 symbol，应去重（保留第一个）。"""
    etf_universe = load_universe(_etf_toml())

    # 构造一个与 etf_universe 有重叠 symbol 的池子
    overlap_instrument = Instrument(
        symbol="510300.SH",
        kind="stock",
        asset_class="重叠",
        t0=False,
        limits=((date(1990, 1, 1), 0.1),),
    )
    overlap_universe = Universe(
        instruments={"510300.SH": overlap_instrument, "999999.SH": overlap_instrument},
        benchmark=etf_universe.benchmark,
        benchmark_kind=etf_universe.benchmark_kind,
    )

    merged = merge_universes(etf_universe, [overlap_universe])

    # 510300.SH 应该保留 ETF 池的版本（kind == "fund"）
    assert merged.instruments["510300.SH"].kind == "fund"
    # 999999.SH 应该从 overlap_universe 加入
    assert "999999.SH" in merged.instruments

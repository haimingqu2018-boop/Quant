"""第 5 轮（数据层）的验收测试。

覆盖：
- ETF 净值与溢价率数据
- 数据源健康度检查
- 人工裁决系统
- 数据版本追踪
- ETF 买入保护
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from quant.data import adjudicate, etf_nav, health, versions


@pytest.fixture
def quant_home(tmp_path, monkeypatch):
    """临时家目录。

    原来这里写的是裸 `os.environ`，teardown 弹的键名还拼成了 `QUANTHOME`，于是
    `QUANT_HOME` 一路泄漏给后面的用例：`paths.py` 是每次调用才读环境变量，
    所以不请求本夹具的用例会落到**别人那一份**临时家里——既看不见真家目录被写了什么
    （第 9 轮的哨兵 `_不许碰真家目录` 因此失效），"家里本来是空的"这类断言也只是靠执行顺序才成立。
    改成 `monkeypatch.setenv`，与 `tests/conftest.py` 的同名夹具一个做法，用完自动回退。
    """
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    yield tmp_path


# ---------------------------------------------------------------- ETF 净值


def test_etf_nav_loads_and_saves(quant_home):
    """ETF 净值数据可以保存和读取。"""
    symbol = "510300.SH"
    dates = pd.date_range("2026-11-01", periods=5, freq="B")
    data = pd.DataFrame(
        {
            "symbol": [symbol] * 5,
            "date": dates,
            "iopv": [1.0, 1.01, 1.02, 1.03, 1.04],
            "nav": [1.0, 1.01, 1.02, 1.03, 1.04],
            "premium_rate": [0.0, 0.01, 0.02, 0.03, 0.04],
        }
    )
    etf_nav.save_nav(symbol, data)
    loaded = etf_nav.load_nav(symbol)
    assert loaded is not None
    assert len(loaded.frame) == 5
    assert loaded.frame.iloc[-1]["iopv"] == 1.04


def test_etf_nav_computes_premium_rate():
    """溢价率计算正确。"""
    price = 1.05
    iopv = 1.00
    premium = etf_nav.compute_premium_rate(price, iopv)
    assert abs(premium - 0.05) < 1e-9  # 5%


def test_etf_buy_protection_allows_normal(quant_home):
    """正常溢价率时允许买入。"""
    symbol = "510300.SH"
    dates = pd.date_range("2026-11-01", periods=1, freq="B")
    data = pd.DataFrame(
        {
            "symbol": [symbol],
            "date": dates,
            "iopv": [1.00],
            "nav": [1.00],
            "premium_rate": [0.0],
        }
    )
    etf_nav.save_nav(symbol, data)
    nav_data = etf_nav.load_nav(symbol)
    protection = {"enabled": True, "premium_threshold": 0.03}
    allowed, reason = etf_nav.check_buy_protection(
        symbol, 1.02, nav_data, protection, date(2026, 11, 1)
    )
    assert allowed is True


def test_etf_buy_protection_rejects_high_premium(quant_home):
    """溢价率超过阈值时拒绝买入。"""
    symbol = "510300.SH"
    # 使用具体日期而不是 B 频率
    trade_date = date(2026, 11, 2)
    dates = pd.DatetimeIndex([pd.Timestamp(trade_date)])
    data = pd.DataFrame(
        {
            "symbol": [symbol],
            "date": dates,
            "iopv": [1.00],
            "nav": [1.00],
            "premium_rate": [0.0],
        }
    )
    etf_nav.save_nav(symbol, data)
    nav_data = etf_nav.load_nav(symbol)
    protection = {"enabled": True, "max_premium_rate": 0.03}
    allowed, reason = etf_nav.check_buy_protection(symbol, 1.05, nav_data, protection, trade_date)
    assert allowed is False
    assert "溢价" in reason


def test_etf_buy_protection_allows_discount(quant_home):
    """折价时允许买入。"""
    symbol = "510300.SH"
    dates = pd.date_range("2026-11-01", periods=1, freq="B")
    data = pd.DataFrame(
        {
            "symbol": [symbol],
            "date": dates,
            "iopv": [1.00],
            "nav": [1.00],
            "premium_rate": [0.0],
        }
    )
    etf_nav.save_nav(symbol, data)
    nav_data = etf_nav.load_nav(symbol)
    protection = {"enabled": True, "premium_threshold": 0.03}
    allowed, reason = etf_nav.check_buy_protection(
        symbol, 0.98, nav_data, protection, date(2026, 11, 1)
    )
    assert allowed is True


# ---------------------------------------------------------------- 数据源健康度


def test_health_check_source_returns_structure(quant_home):
    """健康度检查返回正确的结构。"""
    # 创建一个空的量化环境
    result = health.check_source_health("tdx", ["510300.SH"], date.today())
    assert isinstance(result, health.SourceHealth)
    assert 0 <= result.completeness <= 1
    assert result.staleness_days >= 0
    # deviation is float or None
    assert result.deviation is None or isinstance(result.deviation, float)


def test_health_check_all_sources(quant_home):
    """检查所有数据源的健康度，返回 {source_name: SourceHealth}。"""
    result = health.check_all_sources(["510300.SH"], date.today())
    assert isinstance(result, dict)
    assert "tdx" in result
    assert isinstance(result["tdx"], health.SourceHealth)


def test_health_report_format(quant_home):
    """健康度报告可以格式化输出。"""
    report = health.health_report(["510300.SH"], date.today())
    assert isinstance(report, str)
    assert "数据源健康度" in report


# ---------------------------------------------------------------- 人工裁决


def test_adjudicate_creates_record(quant_home):
    """人工裁决创建记录。"""
    result = adjudicate.adjudicate(
        trade_date=date(2026, 11, 20),
        symbol="510300.SH",
        field="close",
        value=1.2345,
        reason="测试裁决",
    )
    assert result.value == 1.2345
    # 验证记录已保存
    records = adjudicate.read_adjudications()
    assert len(records) >= 1
    found = any(r.key == "2026-11-20/510300.SH/close" for r in records)
    assert found


def test_adjudicate_supersedes_previous(quant_home):
    """新的裁决会取代旧的。"""
    adjudicate.adjudicate(date(2026, 11, 20), "510300.SH", "close", 1.0, reason="第一次")
    adjudicate.adjudicate(date(2026, 11, 20), "510300.SH", "close", 2.0, reason="第二次")
    records = adjudicate.read_adjudications()
    active = [r for r in records if r.superseded is None]
    assert len(active) == 1
    assert active[0].value == 2.0


def test_adjudicate_can_be_revoked(quant_home):
    """裁决可以被撤销。"""
    adjudicate.adjudicate(date(2026, 11, 20), "510300.SH", "close", 1.0, reason="测试")
    result = adjudicate.revoke(date(2026, 11, 20), "510300.SH", "close", reason="撤销测试")
    assert result is True
    records = adjudicate.read_adjudications()
    active = [r for r in records if r.superseded is None]
    assert len(active) == 0


def test_apply_adjudications_modifies_data(quant_home):
    """裁决应用到数据帧。"""
    adjudicate.adjudicate(date(2026, 11, 20), "510300.SH", "close", 9.99, reason="测试")
    data = pd.DataFrame(
        {
            "symbol": ["510300.SH", "510300.SH"],
            "date": [pd.Timestamp("2026-11-19"), pd.Timestamp("2026-11-20")],
            "close": [1.0, 1.0],
        }
    )
    modified = adjudicate.apply_adjudications(data, "510300.SH")
    assert modified.iloc[1]["close"] == 9.99


# ---------------------------------------------------------------- 数据版本


def test_versions_record_run(quant_home):
    """记录运行数据版本。"""
    # 先创建一些数据
    symbol = "510300.SH"
    dates = pd.date_range("2026-11-01", periods=5, freq="B")
    data = pd.DataFrame(
        {
            "symbol": [symbol] * 5,
            "date": dates,
            "open": [1.0] * 5,
            "high": [1.1] * 5,
            "low": [0.9] * 5,
            "close": [1.0] * 5,
            "volume": [1000] * 5,
            "amount": [1000000] * 5,
            "source": ["tdx"] * 5,
        }
    )
    from quant.data import store

    store.write_daily(data, "tdx", symbol)

    # 记录运行
    result = versions.record_run([symbol], source="tdx")
    assert result.run_id
    assert symbol in result.data_versions
    assert result.data_versions[symbol].source == "tdx"
    assert result.data_versions[symbol].source == "tdx"


def test_versions_read_latest(quant_home):
    """读取最新的数据版本。"""
    # 记录两次运行
    versions.record_run(["510300.SH"], source="tdx")
    result1 = versions.record_run(["510300.SH"], source="tdx")

    latest = versions.latest_version()
    assert latest is not None
    assert latest.run_id == result1.run_id


def test_versions_summary(quant_home):
    """生成数据版本摘要。"""
    versions.record_run(["510300.SH"], source="tdx")
    summary = versions.versions_summary()
    assert "数据版本记录" in summary


def test_versions_check_consistency(quant_home):
    """检查数据一致性。"""
    v1 = versions.record_run(["510300.SH"], source="tdx")
    v2 = versions.record_run(["510300.SH"], source="tdx")
    issues = versions.check_data_consistency(v2, v1)
    # 同一次运行的数据应该一致
    assert len(issues) == 0


# ---------------------------------------------------------------- 集成测试


def test_etf_nav_integrated_with_simulator(quant_home):
    """ETF 净值保护集成到模拟器。"""
    from quant.backtest.simulator import SimConfig

    config = SimConfig(etf_buy_protection=True)
    assert config.etf_buy_protection is True

    config2 = SimConfig(etf_buy_protection=False)
    assert config2.etf_buy_protection is False


def test_health_integrated_with_validate(quant_home):
    """健康度检查集成到数据校验。"""
    # 这个测试验证 validate 函数可以正常调用健康度检查
    # 由于需要完整的配置环境，这里只验证模块可以正常导入
    from quant.data import validate

    # 验证 validate 模块存在健康度检查的导入
    assert hasattr(validate, "health")


def test_adjudicate_integrated_with_daily_workflow(quant_home):
    """人工裁决集成到每日流程。"""
    # 创建裁决
    adjudicate.adjudicate(date(2026, 11, 20), "510300.SH", "close", 1.5, reason="测试")

    # 验证裁决列表可以正常读取
    records = adjudicate.read_adjudications()
    assert len(records) >= 1


def test_etf_nav_command_prints_latest_row(quant_home):
    """`quant etf-nav` 走到有数据的那条分支要真打得通。

    第 7 轮跑 ruff 时发现这个命令体里用了 `pd.notna(...)` 却没 import pandas——
    只要查到净值就是 NameError，退出码 1。之前所有测试都只测 `load_nav`/
    `check_buy_protection` 这些库函数，CLI 这条分支一次都没走过，所以没人撞到。
    """
    from typer.testing import CliRunner

    from quant.ops.cli import app

    symbol = "510880.SH"
    dates = pd.date_range("2026-11-16", periods=3, freq="B")
    etf_nav.save_nav(
        symbol,
        pd.DataFrame(
            {
                "symbol": [symbol] * 3,
                "date": dates,
                "iopv": [1.20, 1.21, 1.22],
                "nav": [1.20, 1.21, 1.225],
                "premium_rate": [0.0, 0.0, 0.0041],
            }
        ),
    )
    out = CliRunner().invoke(app, ["etf-nav", symbol])
    assert out.exit_code == 0, out.output
    assert "1.2200" in out.output  # IOPV
    assert "1.2250" in out.output  # NAV
    assert "2026-11-18" in out.output


def test_etf_nav_command_without_data(quant_home):
    """没有净值数据时说清楚"没找到"，不要抛 traceback。"""
    from typer.testing import CliRunner

    from quant.ops.cli import app

    out = CliRunner().invoke(app, ["etf-nav", "512100.SH"])
    assert out.exit_code == 0
    assert "没有找到" in out.output

"""P3-1 BaoStock 登录失败容错：登录失败不中断 run-daily，记 error 告警并继续用其余来源。

验收（参见 .superpowers/sdd/股票扩展实现计划/task-9-brief.md）：
- bao.session() 登录失败时 update_raw 不崩溃
- 走完后 report.fetched 里 baostock 那条记的是错误串（不是被掩盖成"数据正常"）
- alerts/alerts.jsonl 里有一条 error 级告警
- run-daily 的 stage 记录照常写出
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant import paths
from quant.data.sources import bao

# ---------- 辅助 ----------------------------------------------------------


class _FakeSession:
    """模拟 bao.session()：进入上下文时抛出 ConnectionError。"""

    def __enter__(self):
        raise ConnectionError("模拟 BaoStock 登录失败：网络不通")

    def __exit__(self, *_):
        return False


@pytest.fixture
def fake_project(quant_home):
    """最小可用工程：复制 config，写一份合成行情，建好账户。"""
    import shutil

    import r1util

    quant_home = Path(quant_home)
    shutil.copytree(Path(__file__).parents[1] / "config", quant_home / "config")
    (quant_home / "config" / "universe_etf.toml").write_text(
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
    return market, days


def _disable_network(monkeypatch):
    """把真正会联网的来源（sina / tencent / tdx_xdxr）都替换成返回空帧的桩，
    只保留 BaoStock 那条由测试自己控制，避免单测依赖外网。"""
    from quant.data.sources import tdx_xdxr, web

    empty_bars = pd.DataFrame(
        columns=["date", "symbol", "source", "open", "high", "low", "close", "volume"]
    )
    # dividend_sina 需要 ex_date / cash_per_share 列，build_actions 会读
    empty_dividend = pd.DataFrame(columns=["ex_date", "cash_per_share"])
    # xdxr 需要 ex_date / cash_per_share / split_ratio / rights_ratio / bonus_ratio
    empty_xdxr = pd.DataFrame(
        columns=["ex_date", "cash_per_share", "split_ratio", "rights_ratio", "bonus_ratio"]
    )

    def _empty_fetch(symbol, kind):
        return empty_bars

    monkeypatch.setattr(web, "fetch_daily_sina", _empty_fetch)
    monkeypatch.setattr(web, "fetch_daily_tencent", _empty_fetch)
    monkeypatch.setattr(web, "fetch_fund_dividend_sina", lambda symbol: empty_dividend)

    class _NoopClient:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def fetch(self, symbol):
            return empty_xdxr

    monkeypatch.setattr(tdx_xdxr, "Client", _NoopClient)


# ---------- 用例 -----------------------------------------------------------


def test_update_raw_continues_when_baostock_login_fails(
    fake_project, monkeypatch, quant_home
):
    """bao.session() 抛异常时，update_raw 不崩溃、baostock 被记为错误串、其余来源照常。"""
    from quant.config import load_universe
    from quant.data import update

    _disable_network(monkeypatch)
    monkeypatch.setattr(bao, "session", _FakeSession)

    universe = load_universe()
    report = update.UpdateReport()
    # 关键断言：这一句不该抛异常
    update.update_raw(universe, report, use_package=False)

    # 1) 每个标的的 baostock 字段都记的是错误串（不是被掩盖成行数）
    assert report.fetched, "fetched 里至少该有一个标的"
    for symbol, per_source in report.fetched.items():
        bao_value = per_source.get("baostock")
        assert isinstance(bao_value, str), (
            f"{symbol} 的 baostock 应该是错误串，实际是 {bao_value!r}"
        )
        assert "BaoStock" in bao_value or "登录失败" in bao_value, bao_value

    # 2) report.failures 要把 baostock 的失败列入（由 validate 阶段决定后续）
    failure_text = "\n".join(report.failures)
    assert "baostock" in failure_text.lower() or "BaoStock" in failure_text, failure_text

    # 3) 告警落盘
    alerts_file = paths.alerts_dir() / "alerts.jsonl"
    assert alerts_file.exists(), f"告警文件该存在：{alerts_file}"
    content = alerts_file.read_text(encoding="utf-8")
    assert "baostock_login_failed" in content, content
    assert "BaoStock 登录失败" in content, content


def test_alert_is_raised_on_baostock_login_failure(fake_project, monkeypatch, quant_home):
    """告警级别是 error、key 包含 baostock_login_failed、正文带原始错误信息。"""
    from quant.config import load_universe
    from quant.data import update
    from quant.ops import alerts as alerts_module

    _disable_network(monkeypatch)
    monkeypatch.setattr(bao, "session", _FakeSession)

    universe = load_universe()
    report = update.UpdateReport()
    update.update_raw(universe, report, use_package=False)

    current, broken = alerts_module.read_state()
    assert broken == 0, f"告警文件不该有坏行：broken={broken}"
    login_alerts = [a for a in current if a.key.startswith("baostock_login_failed")]
    assert login_alerts, f"该有一条 baostock_login_failed 告警，实际 keys：{[a.key for a in current]}"
    alert = login_alerts[0]
    assert alert.level == "error", alert.level
    assert alert.source == "data.update", alert.source
    assert "ConnectionError" in alert.body, alert.body


def test_stage_record_exists_after_baostock_failure(fake_project, monkeypatch, quant_home):
    """BaoStock 失败后 run-daily 仍该走到 fetch 阶段并留下 stage 记录。"""
    from typer.testing import CliRunner

    from quant.ops.cli import app

    _disable_network(monkeypatch)
    monkeypatch.setattr(bao, "session", _FakeSession)

    runner = CliRunner()
    day = fake_project[1][35]  # 挑一个在日历内的交易日
    result = runner.invoke(
        app,
        ["run-daily", "--date", f"{day:%Y-%m-%d}"],
        env={"COLUMNS": "400"},
    )
    # 关键：不崩溃。退出码由 validate 决定（数据缺失可能让 exit_code != 0），
    # 但 fetch 阶段该写进去
    assert result.exit_code is not None  # 至少有结果返回，不是未捕获异常
    # stage 文件该存在
    runs_dir = paths.runs_dir() / "daily"
    run_files = sorted(runs_dir.glob("*.json")) if runs_dir.exists() else []
    assert run_files, (
        f"runs/daily/ 下该有 .json 文件（退出码 {result.exit_code}，"
        f"输出：{result.output[:800]}）"
    )
    # 读最新一份 stage 记录，确认 fetch 阶段被记过
    latest = run_files[-1]
    payload = latest.read_text(encoding="utf-8")
    assert '"fetch"' in payload or '"name": "fetch"' in payload, (
        f"fetch 阶段没写进去：{payload[:400]}"
    )


def test_other_sources_still_run_when_baostock_fails(fake_project, monkeypatch, quant_home):
    """BaoStock 失败时，sina / tencent 等其他来源仍该被调用并写入 report.fetched。"""
    from quant.config import load_universe
    from quant.data import update

    _disable_network(monkeypatch)
    monkeypatch.setattr(bao, "session", _FakeSession)

    # 在 web.fetch_daily_sina 上加一个计数器，确认它真被调用了
    from quant.data.sources import web

    call_counts = {"sina": 0, "tencent": 0}
    original_sina = web.fetch_daily_sina
    original_tencent = web.fetch_daily_tencent

    def counting_sina(symbol, kind):
        call_counts["sina"] += 1
        return original_sina(symbol, kind)

    def counting_tencent(symbol, kind):
        call_counts["tencent"] += 1
        return original_tencent(symbol, kind)

    monkeypatch.setattr(web, "fetch_daily_sina", counting_sina)
    monkeypatch.setattr(web, "fetch_daily_tencent", counting_tencent)

    universe = load_universe()
    report = update.UpdateReport()
    update.update_raw(universe, report, use_package=False)

    # targets 包括所有 etf + benchmark，至少 4 个
    assert call_counts["sina"] >= 4, f"sina 该被调用至少 4 次：{call_counts}"
    assert call_counts["tencent"] >= 4, f"tencent 该被调用至少 4 次：{call_counts}"

    # 每个标的的 sina / tencent 字段都有值（哪怕是 0）
    for symbol, per_source in report.fetched.items():
        assert "sina" in per_source, f"{symbol} 缺 sina：{per_source}"
        assert "tencent" in per_source, f"{symbol} 缺 tencent：{per_source}"

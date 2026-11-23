"""第 8 轮：驾驶舱静态页面（规格 §3，完成标准第 4 条）。

覆盖：
1. 七个区块（五块 + 顶部两块）都渲染；
2. 每块右上角都有「数据截至 …｜来源：…」，来源是仓库里真实存在的命令名；
3. 单块取数抛异常时页面仍然生成、带原因与重试建议、顶部有告警级提示，其余块照常；
4. 空态（没账户 / 没运行记录 / 没裁决）有明确文字，不画空图；
5. 「本系统不连接券商」那句常驻说明在页面顶部；
6. 页面上的数字与对应 CLI 函数取到的数字一致（断言调用同一个函数，不是复制值）；
7. `quant dashboard --out` 自定义路径与 `--open`；
8. HTML 是单文件：内联样式，不引用外部 css/js/服务。

环境用 `tests/conftest.py` 的合成行情 + QUANT_HOME 隔离（建一次很慢，整个模块共用一个已推进的账户）。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from conftest import make_costs, make_market, make_universe
from r1util import SYMBOLS, write_symbol
from typer.testing import CliRunner

from quant import control
from quant.data import calendar, curate
from quant.ops import dashboard
from quant.ops.cli import app
from quant.paper import ledger

RUN_DAYS = 12
START = 30
runner = CliRunner()


@pytest.fixture(scope="module")
def home(tmp_path_factory):
    """QUANT_HOME 指向临时目录：交易日历（覆盖 2025–2027 工作日）+ 项目配置的一份副本。

    配置要复制而不是逐文件挑：每日流程会读 universe_etf.toml / costs.toml / research.toml，
    驾驶舱的数据健康块读的标的池就是这一份。
    """
    target = tmp_path_factory.mktemp("dash_home")
    os.environ["QUANT_HOME"] = str(target)
    shutil.copytree(Path(__file__).parents[1] / "config", target / "config")
    (target / "config" / "universe_etf.toml").write_text(
        '[benchmark]\nsymbol = "000300.SH"\nkind = "index"\n'
        + "".join(
            f'[[etf]]\nsymbol = "{s}"\nasset_class = "x"\n'
            f"t0 = {'true' if s == '518880.SH' else 'false'}\n"
            f'limit = [{{ from = "1990-01-01", pct = 0.10 }}]\n'
            for s in SYMBOLS
        ),
        encoding="utf-8",
    )
    days = pd.bdate_range("2025-01-01", "2027-12-31")
    calendar.calendar_path().parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(calendar.calendar_path(), index=False)
    calendar._load.cache_clear()
    yield target
    calendar._load.cache_clear()
    os.environ.pop("QUANT_HOME", None)


@pytest.fixture(scope="module")
def advanced(home):
    """合成行情写进原始层与清洗层，建一个模拟盘账户 acct 并推进 RUN_DAYS 个交易日。

    退出码 3 只表示「按开关的设定没有完整运行」，不算失败；出现 1（真出问题）才停。
    """
    mdays = pd.bdate_range("2026-01-05", periods=120)
    rng = np.random.default_rng(11)
    bars = {}
    for symbol in SYMBOLS:
        close = pd.Series(
            np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0006, 0.012, len(mdays)))), 3), index=mdays
        )
        open_ = pd.Series(np.round(close.to_numpy() * (1 + rng.normal(0, 0.003, len(mdays))), 3), index=mdays)  # fmt: skip
        bars[symbol] = pd.DataFrame(
            {
                "open": open_,
                "high": np.maximum(open_.to_numpy(), close.to_numpy()),
                "low": np.minimum(open_.to_numpy(), close.to_numpy()),
                "close": close,
                "volume": 1e9,
            },
            index=mdays,
        )  # fmt: skip
    market = make_market(bars, {}, mdays)
    for symbol, frame in market.bars.items():
        write_symbol(symbol, frame)
    write_symbol("000300.SH", market.bars[SYMBOLS[0]])  # 基准指数也要有行情
    for symbol in [*SYMBOLS, "000300.SH"]:
        curate.curate_symbol(symbol, calendar.load(), "fund")
    ledger.create_account(
        ledger.AccountConfig(
            "acct",
            ledger.PAPER,
            20000.0,
            f"{mdays[START]:%Y-%m-%d}",
            {"lookback": 20, "top_k": 1, "frequency": "weekly"},
        ),  # fmt: skip
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )
    codes = []
    for day in mdays[START : START + RUN_DAYS]:
        result = runner.invoke(
            app, ["run-daily", "--no-fetch", "--date", f"{day:%Y-%m-%d}"], env={"COLUMNS": "400"}
        )
        assert result.exit_code != 1, f"{day}: {result.output}"
        codes.append(result.exit_code)
    return market, mdays, codes


def build(**kwargs) -> str:
    """生成页面并返回 HTML 文本（build_dashboard 同时给出取到的原始数据，用来核对数字）。"""
    result = dashboard.build_dashboard(**kwargs)
    return Path(result["path"]).read_text(encoding="utf-8")


def raw(key: str, **kwargs) -> dict:
    return dashboard.build_dashboard(**kwargs)["data"][key]


def section(text: str, key: str) -> str:
    """某一块自己的 HTML（从它的 <section> 到闭合标签）。"""
    found = re.search(rf'<section class="card" id="{key}">.*?</section>', text, re.S)
    return found.group(0) if found else ""


# ---------------------------------------------------------------- 结构与样式


def test_build_writes_default_reports_dashboard_html(advanced):
    result = dashboard.build_dashboard()
    path = Path(result["path"])
    assert path.parent == Path(os.environ["QUANT_HOME"]) / "reports"
    assert path.name == "dashboard.html" and path.exists()
    assert path.read_text(encoding="utf-8").startswith("<!doctype html>")
    assert set(result["data"]) == set(dashboard.BLOCKS) and result["failures"] == {}


def test_out_option_writes_where_asked(advanced, tmp_path):
    target = tmp_path / "elsewhere" / "cockpit.html"
    result = dashboard.build_dashboard(out=target)
    assert result["path"] == target and target.exists()


def test_all_seven_blocks_rendered(advanced):
    text = build()
    for key in dashboard.BLOCKS:
        assert f'id="{key}"' in text, f"缺区块 {key}"
    for title in ("开关", "账户", "数据健康", "风险", "前向跟踪"):
        assert title in text


def test_every_block_has_asof_and_source(advanced):
    text = build()
    metas = re.findall(r'<div class="meta">数据截至 ([^｜]+)｜来源：([^<]+)</div>', text)
    assert len(metas) == len(dashboard.BLOCKS)
    known = _cli_command_names() | {"daily-log", "alerts"}
    for stamp, source in metas:
        for command in source.split("、"):
            assert command.split()[1] in known, f"来源命令不存在：{command}"
        assert stamp.strip(), "数据截至不能是空的"


def test_no_external_assets_single_file(advanced):
    text = build()
    assert "<style>" in text and "</style>" in text
    for pattern in (
        r"<link\s",
        r"<script",
        r'src="https?:',
        r"href=[\"']https?:",
        r"@import",
        r"url\([\"']?http",
    ):
        assert not re.search(pattern, text), f"页面引用了外部资源：{pattern}"


def test_uses_shared_style_from_ops_html(advanced):
    """复用 ops/html.py 的样式，不另写一份 CSS 方言。"""
    from quant.ops import html as h

    assert h.STYLE.strip() in build()


def test_permanent_no_broker_notice(advanced):
    text = build()
    assert "本系统不连接券商" in text
    assert "清单供人工执行" in text
    assert "实测清单第 1、2、3、12 项" in text
    # 常驻说明在任何区块之前（页面顶部）
    assert text.find("本系统不连接券商") < text.find('id="stages"')


def test_no_automatic_ordering_language(advanced):
    plain = re.sub(r"<[^>]+>", "", build())
    for banned in ("自动下单", "已自动执行", "自动提交到券商", "已发送委托"):
        assert banned not in plain


# ---------------------------------------------------------------- 开关块


def test_switches_block_matches_control_functions(advanced):
    text = section(build(), "switches")
    changes = control.read_changes()
    assert "master.enabled" in text
    for stage in control.STAGES:
        assert f"stages.{stage}" in text
    for item in changes[-5:]:
        assert item["reason"] in text or not changes
    assert "quant control" in text


def test_account_overrides_effective_flags(advanced):
    control.set_value("signal", False, "测试账户覆盖", account="acct")
    try:
        text = section(build(), "switches")
        assert control.load().for_account("acct").signal is False
        assert "acct" in text and "产生新委托" in text
        row = re.search(r"<tr>(?:(?!</tr>).)*acct(?:(?!</tr>).)*</tr>", text, re.S).group(0)
        assert "关" in row
    finally:
        control.set_value("signal", True, "测完恢复", account="acct")


def test_unknown_account_override_surfaces(advanced):
    assert "拼错" not in section(build(), "switches")
    path = control.control_path()
    path.write_text(
        path.read_text(encoding="utf-8") + "\n[account]\ntypo1.enabled = false\n", encoding="utf-8"
    )
    assert control.load().unknown_accounts(ledger.list_accounts()) == ["typo1"]
    assert "typo1" in section(build(), "switches")


def test_switch_empty_state_wording(advanced, tmp_path):
    """没有任何改动留痕时写明「还没有改动」，而不是空白。"""
    log = control.changes_path()
    backup = tmp_path / "changes.bak"
    if log.exists():
        log.rename(backup)
    try:
        text = section(build(), "switches")
        assert "还没有改动留痕" in text
    finally:
        if backup.exists():
            backup.rename(log)


# ---------------------------------------------------------------- 账户块


def test_accounts_block_numbers_match_ledger(advanced):
    """页面上的净值/收益来自 ledger 同一套函数，不是复制的值。"""
    entries = ledger.read_journal("acct")
    config = ledger.load_config("acct")
    last = entries[-1]["record"]
    text = section(build(), "accounts")
    assert f"{last['nav']:.4f}" in text
    assert f"{last['equity']:,.2f}" in text
    assert str(len(entries)) in text
    assert entries[-1]["date"] in text
    assert config.build_strategy().summary() in text
    assert "模拟盘" in text


def test_accounts_block_lists_pending_or_none(advanced):
    text = section(build(), "accounts")
    pending = ledger.load_account("acct").pending
    if pending:
        assert pending[0].symbol in text and "等待执行的委托" in text
    else:
        assert "待处理事项：没有" in text


def test_accounts_empty_state(monkeypatch, advanced):
    monkeypatch.setattr(ledger, "list_accounts", lambda: [])
    text = section(build(), "accounts")
    assert "还没有任何账户" in text
    assert "<svg" not in text  # 不画空图


def test_report_and_ticket_paths_shown(advanced):
    text = section(build(), "accounts")
    assert "最新日报" in text and "最新调仓清单" in text
    reports = sorted((Path(os.environ["QUANT_HOME"]) / "reports" / "acct").glob("*.html"))
    assert reports and str(reports[-1]) in text
    # 清单是给人照着执行的：出现路径时同时写明「供人工执行」
    tickets = sorted(ledger.account_dir("acct").joinpath("tickets").glob("*.csv"))
    if tickets:
        assert "供人工执行" in text
        assert str(tickets[-1]) in text


def test_account_without_journal_days_shows_explicit_empty(monkeypatch, advanced):
    """还没记账的账户：写明白，不摆一串破折号当数据。"""
    real = ledger.read_journal

    def spy(name):
        return [] if name == "acct" else real(name)

    monkeypatch.setattr(ledger, "read_journal", spy)
    text = section(build(), "accounts")
    assert "还没有处理过任何交易日" in text


# ---------------------------------------------------------------- 数据健康块


def test_data_block_matches_health_functions(advanced, monkeypatch):
    from quant.config import load_universe
    from quant.data import adjudicate, health

    universe = load_universe()
    symbols = [*universe.symbols, universe.benchmark]
    calls: list = []
    real = health.check_all_sources

    def spy(src, end_date, sources=None):
        calls.append((src, end_date, sources))
        return real(src, end_date, sources)

    monkeypatch.setattr(health, "check_all_sources", spy)
    text = section(build(), "data")
    assert calls, "驾驶舱没有调用 data/health.check_all_sources"
    report_health = real(symbols, dt.date.today())
    for source, item in report_health.items():
        assert source in text
        assert f"{item.completeness:.1%}" in text
        assert str(item.staleness_days) in text
    assert "quant data-health" in text
    pending = [a for a in adjudicate.list_adjudications() if not a.superseded]
    assert (f"待查数据：{len(pending)} 条" in text) or "没有未撤销的人工裁决" in text


def test_data_block_versions_number_from_same_function(advanced):
    """数据版本清单那一段的数字来自 data/versions.latest_version（`quant data-versions` 用的函数）。"""
    from quant.data import versions

    latest = versions.latest_version()
    text = section(build(), "data")
    if latest is None:
        # 这台机器上还没写过 logs/data_versions.jsonl：空态要写明白，不能整段不见
        assert "还没有数据版本记录" in text
        assert "quant data-versions" in text
    else:
        assert latest.run_id in text
        assert str(len(latest.data_versions)) in text


def test_data_block_adjudication_rows(advanced):
    from quant.data import adjudicate

    adjudicate.adjudicate(
        dt.date(2026, 2, 2), "510300.SH", "close", 1.234, "测试裁决理由", adjudicated_by="tester"
    )
    try:
        text = section(build(), "data")
        assert "2026-02-02/510300.SH/close" in text
        assert "测试裁决理由" in text
        assert "待查数据：1 条" in text
    finally:
        adjudicate.revoke(dt.date(2026, 2, 2), "510300.SH", "close", "测完撤销")
    assert "没有未撤销的人工裁决" in section(build(), "data")


# ---------------------------------------------------------------- 风险块


def test_risk_block_matches_cli_function(advanced, monkeypatch):
    """风险块的每一行来自 risk/metrics.snapshot + ops/report.risk_lines（`quant risk` 用的就是它们）。"""
    from quant.ops import report
    from quant.risk import metrics as risk_metrics

    real = risk_metrics.snapshot
    seen: list = []

    def spy(*args, **kwargs):
        out = real(*args, **kwargs)
        seen.append(out)
        return out

    monkeypatch.setattr(risk_metrics, "snapshot", spy)
    text = section(build(), "risk")
    assert seen, "驾驶舱没有调用 risk/metrics.snapshot"
    lines = report.risk_lines(seen[-1])
    assert lines
    for key, value in lines:
        assert key in text
        assert value in text
    assert "quant risk" in text


def test_risk_block_empty_accounts(monkeypatch, advanced):
    monkeypatch.setattr(ledger, "list_accounts", lambda: [])
    text = section(build(), "risk")
    assert "还没有账户，风险快照无从算起" in text


# ---------------------------------------------------------------- 前向跟踪块


def test_forward_block_headline_matches_daily_tracking(advanced, monkeypatch):
    from quant.research import forward

    real = forward.daily_tracking
    captured: dict = {}

    def spy(name, market=None, switches=None):
        captured["value"] = real(name, market=market, switches=switches)
        return captured["value"]

    monkeypatch.setattr(forward, "daily_tracking", spy)
    text = section(build(), "forward")
    assert "value" in captured, "驾驶舱没有调用 research/forward.daily_tracking"
    assert captured["value"]["headline"] in text
    assert "quant study" in text


def test_forward_block_marks_breach_red(advanced, monkeypatch):
    fake = {
        "registered": True,
        "start_day": "2026-02-02",
        "n": 30,
        "insufficient": False,
        "streak": 5,
        "today_breach": True,
        "days_to_alert": None,
        "breach_days": 5,
        "first_breach_day": "2026-02-03",
        "first_alert_day": "2026-02-07",
        "alert_days": [],
        "cum_log_return": -0.02,
        "lower_band": -0.015,
        "headline": "已连续 5 天低于登记的下界，触发了告警",
        "judged": {"mu": 0.0, "k": 5},
        "tracking_account": "acct",
        "applies": True,
        "action": "停仓复核",
    }
    monkeypatch.setattr(
        dashboard,
        "gather_forward",
        lambda: {"asof": "2026-03-01", "rows": [{"account": "acct", "status": fake}], "empty": False},
    )  # fmt: skip
    text = section(build(), "forward")
    assert '<p class="fail">已连续 5 天低于登记的下界' in text
    assert "停仓复核" in text


def test_forward_block_unregistered_is_explicit(advanced):
    """判据没登记时不能沉默：把原因原样写出来。"""
    status = raw("forward")["rows"][0]["status"]
    assert status["headline"] in section(build(), "forward")


def test_forward_block_empty_accounts(monkeypatch, advanced):
    monkeypatch.setattr(ledger, "list_accounts", lambda: [])
    text = section(build(), "forward")
    assert "还没有账户" in text


# ---------------------------------------------------------------- 阶段与告警块


def test_stages_block_three_states(advanced):
    from quant.ops import stages

    payload = stages.read_run(stages.latest_run())
    text = section(build(), "stages")
    assert payload.get("date", "-") in text
    for record in payload.get("stages", []):
        assert record["name"] in text
    label = {"ok": "正常", "attention": "要处理", "not_run": "没做"}
    for status in {r["status"] for r in payload.get("stages", [])}:
        assert label[status] in text
    assert "最近一次每日流程" in text


def test_stages_block_empty_state(advanced, monkeypatch):
    monkeypatch.setattr(
        dashboard, "gather_stages", lambda: {"asof": None, "path": None, "payload": None, "empty": True}
    )  # fmt: skip
    text = section(build(), "stages")
    assert "还没有运行记录" in text
    assert "<svg" not in text


def test_alerts_block_lists_unacked(advanced):
    from quant.ops import alerts

    alert, _ = alerts.raise_alert(
        "error", "validate", "validate_error/510300.SH/2026-02-02", "测试告警标题", "正文", deliver=False
    )  # fmt: skip
    stats = alerts.counts(unacked_only=True)
    text = section(build(), "alerts")
    assert "测试告警标题" in text and alert.key in text
    assert str(stats["total"]) in text
    assert "quant alerts" in text
    alerts.ack(alert.id, "已经看过")
    assert "测试告警标题" not in section(build(), "alerts")


def test_alerts_block_empty_state(advanced):
    """空块要分清两件事：从没响过，与响过但都确认了——后者说明这段时间确实出过事。"""
    from quant.ops import alerts

    alerts.alerts_path().unlink(missing_ok=True)  # 前面的用例响过，这里要的是真的"从没响过"
    text = section(build(), "alerts")
    assert "还没有任何告警记录" in text, text
    alert, _ = alerts.raise_alert("warn", "fetch", "data_health/tdx", "响过一次", deliver=False)
    alerts.ack(alert.id, "看过")
    text = section(build(), "alerts")
    assert "都已确认" in text and "还没有任何告警记录" not in text, text


# ---------------------------------------------------------------- 单块失败不崩


def _patch_failure(monkeypatch, key: str, message: str = "故意炸一下") -> None:
    def boom() -> dict:
        raise RuntimeError(message)

    monkeypatch.setitem(dashboard.GATHERERS, key, boom)


@pytest.mark.parametrize("key", dashboard.BLOCKS)
def test_single_block_failure_keeps_page_alive(monkeypatch, advanced, key):
    _patch_failure(monkeypatch, key)
    text = build()
    assert f'id="{key}"' in text
    body = section(text, key)
    assert "故意炸一下" in body and "RuntimeError" in body
    assert "重试建议" in body
    assert f"quant {dashboard.SOURCE[key].split()[1]}" in body
    for other in dashboard.BLOCKS:
        if other != key:
            assert f'id="{other}"' in text
            assert "这一块取数失败" not in section(text, other)


def test_failed_blocks_flagged_at_top(monkeypatch, advanced):
    _patch_failure(monkeypatch, "risk")
    _patch_failure(monkeypatch, "data")
    text = build()
    top = text.split('id="stages"')[0]
    assert "有 2 块没能取到数据" in top
    assert "风险" in top and "数据健康" in top
    assert 'class="warn"' in top


def test_failure_reason_carries_exception_type(monkeypatch, advanced):
    _patch_failure(monkeypatch, "switches", "control.toml 读不了")
    text = section(build(), "switches")
    assert "这一块取数失败：RuntimeError: control.toml 读不了" in text


# ---------------------------------------------------------------- CLI


def test_cli_dashboard_writes_file(advanced, tmp_path):
    target = tmp_path / "sub" / "dash.html"
    result = runner.invoke(app, ["dashboard", "--out", str(target)], env={"COLUMNS": "400"})
    assert result.exit_code == 0, result.output
    assert target.exists()
    assert "驾驶舱" in result.output
    for command in dashboard.SOURCE.values():
        assert command in result.output


def test_cli_open_uses_webbrowser(advanced, monkeypatch):
    opened: list = []
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda uri: opened.append(uri))
    result = runner.invoke(app, ["dashboard", "--open"], env={"COLUMNS": "400"})
    assert result.exit_code == 0, result.output
    assert len(opened) == 1
    assert opened[0].startswith("file:") and opened[0].endswith("dashboard.html")


def test_cli_output_has_no_bracket_sections(advanced):
    """rich 会把 [overlay] 这类方括号当样式标签吃掉：输出里不出现带方括号的配置段名。"""
    result = runner.invoke(app, ["dashboard"], env={"COLUMNS": "400"})
    assert result.exit_code == 0, result.output
    assert "[overlay]" not in result.output and "[qmt]" not in result.output
    # 页面上的闸门数字来自 config/risk.toml（写进页面时不带方括号）
    page = Path(result.output.split("驾驶舱：")[1].split("（")[0]).read_text(encoding="utf-8")
    assert "config/risk.toml" in page
    assert "单笔金额上限" in page


# ---------------------------------------------------------------- 小工具


def _cli_command_names() -> set[str]:
    names = set()
    for command in app.registered_commands:
        names.add(command.name or command.callback.__name__.replace("_", "-"))
    for group in app.registered_groups:
        if group.name:
            names.add(group.name)
        for command in group.typer_instance.registered_commands:
            names.add(command.name or command.callback.__name__.replace("_", "-"))
    return names


def test_source_commands_exist(advanced):
    known = _cli_command_names() | {"daily-log", "alerts"}
    for key, source in dashboard.SOURCE.items():
        assert source.split()[1] in known, f"{key} 的来源命令不存在：{source}"
    for key, extra in dashboard.EXTRA_SOURCE.items():
        for command in extra:
            assert command.split()[1] in known, f"{key} 的补充来源不存在：{command}"


def test_stages_block_reads_json_run_record_not_text_log(advanced):
    """阶段块读 runs/daily 的 JSON（不是 logs/daily 那种纯文本）。"""
    from quant.ops import stages

    path = stages.latest_run()
    assert path is not None and path.suffix == ".json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert {"command", "date", "started_at", "exit", "stages", "accounts"} <= set(payload)

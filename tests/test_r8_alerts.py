"""第 8 轮 §2：告警。

分三层：
- 存储与去重：append-only 的 `new/bump/ack` 折叠成当前状态，24 小时窗从**首报**时刻算；
- 外发：默认关闭，关闭时零网络调用；打开时发送失败也不影响记账；
- 产生点：规格列的每个产生点都要有一条测试钉住它的 key 与级别（key 稳定的部分改名不影响排查）。

网络那条分支本机没有端点可打，见 `notify._post` 里的 `# UNVERIFIED:`——测试用注入的假 sender。
"""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta

import pytest
from conftest import make_costs, make_universe
from r1util import PARAMS, SYMBOLS, key, run, runner

from quant.ops import alerts, notify
from quant.ops.cli import app

T0 = datetime(2026, 11, 23, 9, 0, 0)


@pytest.fixture
def store(quant_home):
    """告警文件就是 QUANT_HOME 下的默认位置：不写 path 的调用也落在临时目录，不碰真仓库。"""
    target = alerts.alerts_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def raise_at(moment, level="warn", alert_key="k", title="标题", **kwargs):
    """不传 path 就是写默认位置——`store` 就是它，所以两边永远看到的是同一份文件。"""
    return alerts.raise_alert(level, "test", alert_key, title, now=moment, **kwargs)


def run_fetch(day):
    """不带 --no-fetch 地跑一次流程（联网那层由测试自己打补丁，不会真发请求）。"""
    return runner.invoke(app, ["run-daily", "--date", f"{day:%Y-%m-%d}"], env={"COLUMNS": "400"})


def state(store):
    return alerts.read_state(store)


def lines(store):
    return alerts.read_lines(store)


# ---------------------------------------------------------------- 去重与折叠


def test_first_raise_appends_one_new_line(store):
    alert, bumped = raise_at(T0, level="error", title="回放核对不一致")
    assert not bumped and len(lines(store)) == 1
    row = lines(store)[0]
    assert row["op"] == "new" and row["level"] == "error" and row["key"] == "k"
    assert row["at"] == "2026-11-23T09:00:00" and row["count"] == 1
    assert alert.id.startswith("a20261123-")
    current, broken = state(store)
    assert broken == 0 and len(current) == 1 and current[0].level == "error"


@pytest.mark.parametrize(
    ("delta", "expect_new"),
    [
        (timedelta(minutes=1), False),
        (timedelta(hours=23, minutes=59), False),
        (timedelta(hours=24), True),  # 满 24 小时算新问题，不再并进老的那条
        (timedelta(hours=24, seconds=1), True),
    ],
)
def test_dedup_window_boundary(store, delta, expect_new):
    first, _ = raise_at(T0, alert_key="validate_error/510300.SH/2026-11-23")
    second, bumped = raise_at(T0 + delta, alert_key="validate_error/510300.SH/2026-11-23")
    if expect_new:
        assert not bumped and second.id != first.id
        assert [r["op"] for r in lines(store)] == ["new", "new"]
    else:
        assert bumped and second.id == first.id
        assert [r["op"] for r in lines(store)] == ["new", "bump"]
        assert second.count == 2 and second.last_at == f"{T0 + delta:%Y-%m-%dT%H:%M:%S}"
        assert second.first_at == first.at  # 首报时间不因为合并而漂移


def test_daily_repeat_resurfaces_after_the_window_closes(store):
    """老问题每天响一次：窗口按首报算，第二天满 24 小时就重新浮出来一条新的。

    按最近一次算的话，这条永远在被合并，界面上看是「一条重复了 N 次」，
    实际上没人再被提醒去看它——这是本轮修掉的一个真实缺陷。
    """
    for day in range(4):
        raise_at(T0 + timedelta(days=day), alert_key="fills_missing/live/2026-11-24")
    current, _ = state(store)
    fresh = [a for a in current if not a.acked]
    assert len(fresh) == 4, [(a.at, a.count) for a in current]
    assert all(a.count == 1 for a in fresh)


def test_three_bumps_inside_one_window(store):
    for minute in (0, 10, 20, 30):
        raise_at(T0 + timedelta(minutes=minute), alert_key="data_health/tdx")
    current, _ = state(store)
    assert len(current) == 1 and current[0].count == 4
    assert [r["op"] for r in lines(store)] == ["new", "bump", "bump", "bump"]


def test_different_keys_never_merge(store):
    raise_at(T0, alert_key="replay_mismatch/acct")
    raise_at(T0, alert_key="replay_mismatch/live")
    current, _ = state(store)
    assert {a.key for a in current} == {"replay_mismatch/acct", "replay_mismatch/live"}


def test_ack_then_refire_is_a_new_alert(store):
    """确认过的 key 再响必须另起一条：老问题复发不能躲在「已确认」里。"""
    first, _ = raise_at(T0, level="error", alert_key="replay_mismatch/acct")
    alerts.ack(first.id, "已知问题，人工处理中", path=store, now=T0 + timedelta(hours=1))
    second, bumped = raise_at(
        T0 + timedelta(hours=2), level="error", alert_key="replay_mismatch/acct"
    )
    assert not bumped and second.id != first.id
    current, _ = state(store)
    by_id = {a.id: a for a in current}
    assert by_id[first.id].acked and not by_id[second.id].acked


def test_bad_level_or_empty_key_is_refused(store):
    with pytest.raises(alerts.AlertError, match="不认识的告警级别"):
        alerts.raise_alert("fatal", "test", "k", "标题", path=store)
    with pytest.raises(alerts.AlertError, match="稳定的 key"):
        alerts.raise_alert("warn", "test", "  ", "这条用正文当 key", path=store)


def test_fold_skips_and_counts_broken_rows(store):
    store.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "op": "new",
                        "id": "a1",
                        "at": "2026-11-23T09:00:00",
                        "level": "warn",
                        "source": "test",
                        "account": "",
                        "key": "k1",
                        "title": "一",
                        "body": "",
                    }
                ),
                "{ 坏掉的半行",
                json.dumps({"op": "bump", "id": "不认识 id", "at": "2026-11-23T09:30:00"}),
                json.dumps({"op": "new", "id": "a2", "at": "x", "level": "warn"}),
                json.dumps({"op": "bump", "id": "a1", "at": "2026-11-23T10:00:00"}),
                json.dumps(
                    {"op": "ack", "id": "a1", "at": "2026-11-23T11:00:00", "reason": "看过"}
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    current, broken = state(store)
    assert broken == 3, [(r["op"], r.get("id")) for r in lines(store)]
    assert len(current) == 1 and current[0].count == 2 and current[0].acked
    assert current[0].ack_reason == "看过" and current[0].last_at == "2026-11-23T10:00:00"


def test_fold_orders_by_last_seen(store):
    raise_at(T0, alert_key="旧")
    raise_at(T0 + timedelta(hours=5), alert_key="新")
    current, _ = state(store)
    assert [a.key for a in current] == ["新", "旧"]


# ---------------------------------------------------------------- 查询与展示


def test_list_alerts_hides_acked_unless_asked(store):
    first, _ = raise_at(T0, level="error", alert_key="k1")
    second, _ = raise_at(T0 + timedelta(minutes=1), level="warn", alert_key="k2")
    alerts.ack(second.id, "无关", path=store)
    assert [a.key for a in alerts.list_alerts(path=store)] == ["k1"]
    assert [a.key for a in alerts.list_alerts(unacked_only=False, path=store)] == ["k1", "k2"]


def test_list_alerts_puts_error_first_then_newest(store):
    raise_at(T0, level="info", alert_key="旧 info")
    raise_at(T0 + timedelta(hours=1), level="warn", alert_key="warn")
    raise_at(T0 + timedelta(minutes=30), level="error", alert_key="较早的 error")
    raise_at(T0 + timedelta(hours=2), level="error", alert_key="最近的 error")
    assert [a.key for a in alerts.list_alerts(path=store)] == [
        "最近的 error",
        "较早的 error",
        "warn",
        "旧 info",
    ]


def test_list_alerts_filters(store):
    raise_at(T0, level="warn", alert_key="a", account="acct")
    raise_at(T0 + timedelta(hours=1), level="error", alert_key="b", account="live")
    raise_at(T0 + timedelta(hours=2), level="warn", alert_key="c", account="acct")
    assert [a.key for a in alerts.list_alerts(level="warn", path=store)] == ["c", "a"]
    assert [a.key for a in alerts.list_alerts(account="live", path=store)] == ["b"]
    # since 比的是"最近一次响"（last_at），不是首报时间：一整天没再响的旧告警会被筛掉
    assert [a.key for a in alerts.list_alerts(since="2026-11-23T10:30:00", path=store)] == ["c"]
    assert [a.key for a in alerts.list_alerts(since="2026-11-23T10:00:00", path=store)] == [
        "b",
        "c",
    ]
    assert [a.key for a in alerts.list_alerts(since="2026-11-23", path=store)] == ["b", "c", "a"]


def test_counts_separates_levels_and_events(store):
    raise_at(T0, level="error", alert_key="a")
    raise_at(T0 + timedelta(minutes=1), level="warn", alert_key="b")
    raise_at(T0 + timedelta(minutes=2), level="warn", alert_key="b")  # bump
    stats = alerts.counts(path=store)
    assert stats == {"error": 1, "warn": 1, "info": 0, "total": 2, "events": 3}
    raise_at(T0 + timedelta(minutes=3), level="info", alert_key="c")
    alerts.ack(next(a.id for a in alerts.list_alerts(level="info", path=store)), "", path=store)
    assert alerts.counts(path=store)["total"] == 2
    assert alerts.counts(unacked_only=False, path=store)["total"] == 3


def test_summary_text_says_what_is_pending(store):
    assert alerts.summary_text(path=store) == "告警：没有"
    alert, _ = raise_at(T0, level="error", alert_key="replay_mismatch/acct", title="重放不一致")
    raise_at(T0 + timedelta(hours=1), level="error", alert_key="replay_mismatch/acct")
    text = alerts.summary_text(path=store)
    assert "未确认 1 条" in text and "error 1" in text
    assert "replay_mismatch/acct" in text and "重复 2 次" in text
    alerts.ack(alert.id, "已查明", path=store)
    assert alerts.summary_text(path=store) == "告警：未确认 0 条（此前响过，已全部确认）"


def test_render_shows_the_audit_trail(store):
    alert, _ = raise_at(
        T0, level="error", alert_key="k1", title="标题", body="细节一", account="acct"
    )
    alerts.ack(alert.id, "人工处理", path=store, now=T0 + timedelta(hours=3))
    text = "\n".join(alerts.render(*state(store)))
    for want in ("[error]", "已确认", "key：k1", "确认于", "人工处理", "acct", "细节一"):
        assert want in text, want
    assert "未确认" not in text.replace("已确认", "")
    other = store.with_name("另一份.jsonl")
    text = "\n".join(alerts.render([], broken=2, path=other))
    assert "有 2 行读不出来" in text and str(other) in text
    assert str(store) not in text, "坏行报的必须是调用方在读的那份文件，不是默认位置"


# ---------------------------------------------------------------- 外发（默认关闭）


class Boom:
    """只要被调用就说明测试环境里发生了真网络请求。"""

    def __enter__(self):
        self.original = notify._post
        notify._post = self._fail
        return self

    def __exit__(self, *exc):
        notify._post = self.original
        return False

    @staticmethod
    def _fail(config, text):
        raise AssertionError("测试里不允许真的发请求")


def test_default_config_makes_no_network_call(store):
    with Boom():
        alert, _ = alerts.raise_alert("error", "test", "k", "标题", path=store)
    assert alert.notified == "通知未启用，只写本地文件"
    assert not notify.notify_path().exists() or notify.load().enabled is False


def test_missing_config_file_means_disabled(quant_home):
    assert not notify.notify_path().exists()
    assert notify.load() == notify.NotifyConfig(enabled=False, url="", min_level="warn")
    assert notify.load().sendable("error") is False


def test_template_ships_disabled(tmp_path):
    path = notify.ensure_template(tmp_path / "notify.toml")
    assert notify.load(path).enabled is False
    assert "enabled = false" in path.read_text(encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    assert notify.ensure_template(path) == path and path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    "text",
    [
        "[notify]\nenabled = true\nurl = 'ftp://x'\n",
        "[notify]\nurl = 12\n",
        "[notify]\nmin_level = 'fatal'\n",
        "[notify]\ntimeout = 0\n",
        "[notify]\ntimeout = 120\n",
        "[notify]\nunknown_key = 1\n",
        "[notify]\nenabled = 'yes'\n",
        "[notify\n",
    ],
)
def test_bad_notify_config_is_refused(tmp_path, text):
    path = tmp_path / "notify.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(notify.NotifyError):
        notify.load(path)


def test_enabled_with_sender_sends_once_per_alert(store):
    sent = []

    def sender(config, text):
        sent.append((config.url, text))
        return "已发送"

    config = notify.NotifyConfig(enabled=True, url="https://example.invalid/hook")
    first, _ = raise_at(
        T0, level="error", alert_key="k", title="重放不一致", notify_config=config, sender=sender,
        path=store,
    )  # fmt: skip
    assert first.notified == "已发送" and len(sent) == 1
    assert "https://example.invalid/hook" == sent[0][0] and "重放不一致" in sent[0][1]
    # 24 小时内合并的那次不再外发：一条已经在路上的告警不该刷屏
    second, bumped = raise_at(
        T0 + timedelta(hours=1), level="error", alert_key="k",
        notify_config=config, sender=sender, path=store,
    )  # fmt: skip
    assert bumped and len(sent) == 1 and second.notified == ""


def test_min_level_filters_below(store):
    called = []
    config = notify.NotifyConfig(enabled=True, url="https://example.invalid/hook", min_level="warn")

    def sender(c, text):
        called.append(text)
        return "已发送"

    info, _ = raise_at(
        T0, level="info", alert_key="i", notify_config=config, sender=sender, path=store
    )
    assert info.notified == "info 低于 min_level=warn，不外发" and called == []
    raise_at(T0 + timedelta(minutes=1), level="warn", alert_key="w", notify_config=config, sender=sender, path=store)  # fmt: skip
    assert len(called) == 1


def test_sender_failure_never_breaks_the_alert(store):
    def sender(config, text):
        raise TimeoutError("连不上")

    alert, _ = raise_at(
        T0, level="error", alert_key="k", notify_config=notify.NotifyConfig(
            enabled=True, url="https://example.invalid/hook"
        ),
        sender=sender, path=store,
    )  # fmt: skip
    assert alert.notified.startswith("发送失败：TimeoutError")
    current, broken = state(store)
    assert broken == 0 and len(current) == 1 and current[0].key == "k"


def test_deliver_reads_the_project_config_even_when_the_store_is_elsewhere(tmp_path, quant_home):
    config = quant_home / "config" / "notify.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("[notify]\nenabled = true\nurl = 'https://example.invalid/hook'\n", "utf-8")
    seen = []
    alert, _ = alerts.raise_alert(
        "error", "test", "k", "标题", path=tmp_path / "a.jsonl",
        sender=lambda c, t: seen.append(c.url) or "已发送",
    )  # fmt: skip
    assert seen == ["https://example.invalid/hook"] and alert.notified == "已发送"


def test_notify_body_hides_amounts_by_default():
    alert = alerts.Alert(
        id="a1", at="2026-11-23T09:00:00", level="error", source="verify", account="acct",
        key="replay_mismatch/acct", title="重放不一致", body="现金差 12,345.67 元，持仓 20,000 股",
    )  # fmt: skip
    hidden = notify.text_for(alert)
    for leak in ("12,345.67", "20,000", "acct"):
        assert leak not in hidden, leak
    assert "有账户相关告警" in hidden and "现金差" in hidden and "replay_mismatch" in hidden
    assert "510300" in notify.text_for(
        alerts.Alert(
            id="a2", at="2026-11-23T09:00:00", level="error", source="validate", account="",
            key="validate_error/510300.SH/2026-11-23", title="校验有 error", body="收盘价非正",
        ),
    ), "股票代码不是金额，抹掉就没法排查了"  # fmt: skip
    shown = notify.text_for(alert, include_amounts=True)
    assert "12,345.67" in shown and "账户：acct" in shown and "key：replay_mismatch/acct" in shown


def test_alerts_path_follows_quant_home(quant_home):
    assert alerts.alerts_path() == quant_home / "alerts" / "alerts.jsonl"
    alerts.raise_alert("warn", "test", "k", "标题")
    assert alerts.alerts_path().exists()
    assert len(alerts.list_alerts()) == 1


# ---------------------------------------------------------------- 产生点（规格 §2）


def emit_keys():
    return {a.key for a in alerts.list_alerts()}


def test_producer_replay_mismatch(project):
    """产生点 1：回放核对不一致 → error 级 replay_mismatch/<账户>。"""
    from quant.paper import ledger

    market, days = project
    run(days[34])
    path = ledger.journal_path("acct")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    rows[-1]["state"]["cash"] = float(rows[-1]["state"]["cash"]) + 0.01
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    result = run(days[35])
    found = [a for a in alerts.list_alerts() if a.key == "replay_mismatch/acct"]
    assert found and found[0].level == "error" and found[0].account == "acct"
    assert result.exit_code == 1, result.output


def test_producer_fills_missing(project):
    """产生点 2：实盘有挂起委托但没导入成交 → error 级 fills_missing/<账户>/<日>。"""
    from quant.paper import ledger

    market, days = project
    ledger.create_account(
        ledger.AccountConfig("live", ledger.LIVE, 20000.0, key(days[30]), dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )
    assert run(days[34], ["--account", "live"]).exit_code in (0, 3)
    result = run(days[35], ["--account", "live"])
    keys = emit_keys()
    assert f"fills_missing/live/{key(days[35])}" in keys, keys
    assert result.exit_code == 1, result.output


def test_producer_advance_failed(project, monkeypatch):
    """产生点 2 的后半句："有成交记不进账面"以外的推进故障也要报（兜底 key：advance_failed）。

    缺成交那一支有专门的 key；这支是账现金不够、数量对不上、策略抛异常等等，
    过去只留下一句 halted 在日报正文里——`quant alerts` 和驾驶舱看不见这次停摆。
    """
    from quant.paper import ledger

    market, days = project

    def boom(*args, **kwargs):
        raise ZeroDivisionError("账面算不下去了")

    monkeypatch.setattr(ledger, "advance", boom)
    result = run(days[34])
    keys = emit_keys()
    assert f"advance_failed/acct/{key(days[34])}" in keys, keys
    found = [a for a in alerts.list_alerts() if a.key == f"advance_failed/acct/{key(days[34])}"]
    assert found[0].level == "error" and found[0].account == "acct"
    assert "ZeroDivisionError" in found[0].title, "给人看的正文要带上是哪类异常停住的"
    assert result.exit_code == 1, result.output


def test_producer_etf_premium_guard(project, monkeypatch):
    """产生点 3：溢价保护拒绝买入 → warn 级 etf_premium_guard/<账户>/<日>。

    匹配的是 `simulator.PREMIUM_GUARD` 常量而不是抄一遍文案；这里注入一条该常量的拒绝，
    检查的是告警那条线接通了。常量与文案绑在一起由
    test_premium_guard_message_uses_the_constant 钉住。
    """
    from quant.backtest import simulator
    from quant.paper import daily

    market, days = project
    real = daily.ledger.advance

    def fake(name, upto, *args, **kwargs):
        added = real(name, upto, *args, **kwargs)
        for entry in added:
            entry.setdefault("record", {}).setdefault("rejected", []).append(
                {
                    "symbol": "510300.SH",
                    "reason": f"{simulator.PREMIUM_GUARD} 3.50% 超过 2%，拒绝买入",
                }
            )
        return added

    monkeypatch.setattr(daily.ledger, "advance", fake)
    run(days[34])
    keys = emit_keys()
    assert f"etf_premium_guard/acct/{key(days[34])}" in keys, keys
    found = {a.key: a for a in alerts.list_alerts()}
    alert = [a for a in found.values() if a.key.startswith("etf_premium_guard/")][0]
    assert alert.level == "warn" and alert.account == "acct"
    assert "510300.SH" in alert.body and simulator.PREMIUM_GUARD in alert.body


def test_premium_guard_message_uses_the_constant():
    """文案必须由常量拼出来：改了措辞不带常量，那条告警会静静变成哑巴。"""
    from quant.backtest import simulator
    from quant.paper import daily

    assert simulator.PREMIUM_GUARD.strip()
    body = inspect.getsource(simulator)
    guarded = [line for line in body.splitlines() if "defer" in line and "PREMIUM_GUARD" in line]
    assert guarded, "没找到由常量拼出来的溢价拒绝文案"
    # 收口那边也只认常量：两边各抄一遍文案，谁改字谁断
    assert "simulator.PREMIUM_GUARD" in inspect.getsource(daily), "daily 匹配的是常量吗"


def test_producer_data_health_and_validate_errors(project, monkeypatch):
    """产生点 4、5、6：来源健康度 warn、校验 error、待裁决 warn，一次跑全。"""
    from quant.data import health, update
    from quant.paper import daily

    market, days = project
    monkeypatch.setattr(daily.update, "update_all", lambda scope, fetch=True: update.UpdateReport())
    sick = health.SourceHealth(
        source="sina", completeness=0.10, last_updated=None, staleness_days=90,
        deviation=None, problem_symbols=["510300.SH"],
    )  # fmt: skip
    monkeypatch.setattr(daily.health, "check_all_sources", lambda *a, **k: {"sina": sick})
    problems = [
        daily.validate.Problem("error", "510300.SH", "收盘价非正"),
        daily.validate.Problem("error", "510300.SH", "成交量为负"),
        daily.validate.Problem("warning", "159915.SZ", "停牌"),
    ]
    monkeypatch.setattr(daily.validate, "validate", lambda *a, **k: problems)
    pending = [type("Adjudication", (), {"key": "510300.SH/2026-02-19/tdx"})()]
    monkeypatch.setattr(daily.adjudicate, "list_adjudications", lambda **k: pending)
    # 健康度只在真的取过数之后判（离线补算不该报成问题），所以这一条要走联网分支；
    # update_all 已被打桩，不会真发请求
    result = run_fetch(days[34])
    assert result.exit_code == 1, result.output
    found = {a.key: a for a in alerts.list_alerts()}
    assert found["data_health/sina"].level == "warn"
    error = found[f"validate_error/510300.SH/{key(days[34])}"]
    assert error.level == "error" and "收盘价非正" in error.body and "2 条" in error.title
    assert found[f"adjudication_pending/{key(days[34])}"].level == "warn"
    assert "510300.SH/2026-02-19/tdx" in found[f"adjudication_pending/{key(days[34])}"].body
    assert "159915.SZ" not in found, "warning 不产生 error 级告警，别把噪音算进来"


@pytest.mark.parametrize(
    ("days_to_alert", "expect", "level"),
    [(None, "forward_alert", "error"), (2, "forward_breach", "warn")],
    ids=["门限到了", "还在数天数"],
)
def test_producer_forward_tracking(project, monkeypatch, days_to_alert, expect, level):
    """产生点 7、8：重放偏离 error；前向越界按登记的连续门限给 warn，门限到了给 error。

    只在 today_breach 为真时才响——没越界的那天发一条"一切正常"的告警是噪音。
    """
    from quant.paper import daily

    market, days = project

    def tracking():
        return {
            "registered": True,
            "applies": True,
            "headline": "跑输基准 1.9%，登记区间 [-1.5%, +∞)",
            "judged": {"k": 3},
            "streak": 3 if days_to_alert is None else 1,
            "days_to_alert": days_to_alert,
            "today_breach": True,
            "replay": {"alert": True, "comparable": True, "message": "重放与登记的偏离差 0.4%"},
        }

    monkeypatch.setattr(daily.forward, "daily_tracking", lambda *a, **k: tracking())
    run(days[34])
    keys = emit_keys()
    assert "replay_drift/acct" in keys, keys
    assert f"{expect}/acct" in keys, (expect, keys)
    assert f"forward_{'breach' if days_to_alert is None else 'alert'}/acct" not in keys, keys
    found = {a.key: a for a in alerts.list_alerts()}
    assert found["replay_drift/acct"].level == "error"
    assert found[f"{expect}/acct"].level == level
    assert found[f"{expect}/acct"].account == "acct"


def test_alert_write_failure_does_not_break_the_run(project, monkeypatch):
    """告警自己写不下去时：只记 failed，记账、清单、退出码都不受影响。"""
    from quant.ops import stages
    from quant.paper import daily

    market, days = project

    def broken(*args, **kwargs):
        raise OSError("磁盘只读")

    monkeypatch.setattr(
        daily.validate,
        "validate",
        lambda *a, **k: [daily.validate.Problem("error", "510300.SH", "有错")],
    )
    monkeypatch.setattr(daily.alerts, "raise_alert", broken)
    result = run(days[34])
    got = {r["name"]: r for r in stages.read_run(stages.all_runs()[-1])["stages"]}
    assert got["alerts"]["status"] == "attention" and got["alerts"]["counts"]["failed"] == 1
    assert got["validate"]["status"] == "attention"
    assert not alerts.alerts_path().exists()
    assert result.exit_code == 1, "流程结论不变：有 error 就是不记账"


def test_run_daily_prints_the_alert_summary(project, monkeypatch):
    market, days = project
    alerts.raise_alert("warn", "test", "手动一条", "手工放进去的告警")
    result = run(days[34])
    assert "告警：未确认 1 条" in result.output, result.output


# ---------------------------------------------------------------- quant alerts CLI


def test_alerts_cli_list_empty_then_error(project):
    market, days = project
    empty = runner.invoke(app, ["alerts"], env={"COLUMNS": "400"})
    assert empty.exit_code == 0 and "告警：没有" in empty.output
    assert "网络通知：未启用" in empty.output and "config/notify.toml" in empty.output
    alerts.raise_alert("error", "verify", "replay_mismatch/acct", "重放不一致", account="acct")
    listed = runner.invoke(app, ["alerts"], env={"COLUMNS": "400"})
    assert listed.exit_code == 1
    for want in ("[error]", "未确认", "key：replay_mismatch/acct", "重放不一致"):
        assert want in listed.output, want


def test_alerts_cli_ack_flow(project):
    market, days = project
    alert, _ = alerts.raise_alert("warn", "fetch", "data_health/tdx", "来源不新鲜")
    acked = runner.invoke(app, ["alerts", "ack", alert.id, "--reason", "已知，重建数据"])
    assert acked.exit_code == 0 and "已确认" in acked.output and alert.id in acked.output
    assert "已知，重建数据" in acked.output
    again = runner.invoke(app, ["alerts", "ack", alert.id, "--reason", "重复点"])
    assert "本来就确认过了" in again.output
    assert runner.invoke(app, ["alerts"], env={"COLUMNS": "400"}).exit_code == 0
    unknown = runner.invoke(app, ["alerts", "ack", "a20991231-deadbe"])
    assert unknown.exit_code == 1 and "没有找到" in unknown.output
    assert runner.invoke(app, ["alerts", "ack"]).exit_code == 1
    assert runner.invoke(app, ["alerts", "wipe"], env={"COLUMNS": "400"}).exit_code == 1
    assert "不认识的操作" in runner.invoke(app, ["alerts", "wipe"], env={"COLUMNS": "400"}).output


def test_alerts_cli_filters_and_json(project):
    market, days = project
    alerts.raise_alert("error", "verify", "replay_mismatch/acct", "重放不一致", account="acct")
    alerts.raise_alert("info", "test", "note", "随手记一条")
    only_info = runner.invoke(app, ["alerts", "--level", "info"], env={"COLUMNS": "400"})
    assert "随手记一条" in only_info.output and "重放不一致" not in only_info.output
    assert only_info.exit_code == 0, "info 不影响退出码，只有 error 才让它响"
    as_json = runner.invoke(app, ["alerts", "--json"])
    rows = json.loads(as_json.output[as_json.output.index("[") :])
    assert {r["key"] for r in rows} == {"replay_mismatch/acct", "note"}
    since = runner.invoke(app, ["alerts", "--since", "2026-12-01"], env={"COLUMNS": "400"})
    assert "重放不一致" not in since.output
    alerts.ack(next(a.id for a in alerts.list_alerts(level="error")))
    assert "重放不一致" not in runner.invoke(app, ["alerts"]).output
    assert "重放不一致" in runner.invoke(app, ["alerts", "--all"], env={"COLUMNS": "400"}).output

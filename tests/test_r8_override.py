"""第 8 轮：`quant data-override` —— 行情/除权数据的人工裁决入口。

覆盖：写入与读回、撤销（标记 superseded 不删行）、三类裁决各自对 MarketData 的实际影响、
参数校验（字段范围、非法值、非法日期、负因子）、文件缺失时纯 no-op、与 R5 的 adjudicate
互不覆盖、改到已记账的日子要显著警告、以及「裁决之后账户重放仍然逐日一致」。

行情全部本地构造（清洗层 parquet + 除权表 parquet），不联网、不碰券商接口。
"""

from __future__ import annotations

import json

import pandas as pd
import pytest
import typer
from conftest import make_actions, make_bars, make_costs, make_universe
from typer.testing import CliRunner

from quant import paths
from quant.data import actions as actions_module
from quant.data import adjudicate, curate, overrides
from quant.market import MarketData
from quant.paper import ledger

runner = CliRunner()
DAYS = pd.bdate_range("2026-01-05", periods=6)
SYMBOL = "510300.SH"
DAY = DAYS[3]
PRICE = 1.5
BOOKED_SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")


# ---------------------------------------------------------------- 造数据


def flat_frame(days=DAYS, price: float = PRICE, symbol: str = SYMBOL) -> pd.DataFrame:
    """清洗层里「每天都是 price 元」的一帧，形状与 read_curated(only_ok=True) 的一致。"""
    out = make_bars({d: (price, price) for d in days}).reset_index()
    out = out.rename(columns={"index": "date"})
    out.insert(0, "symbol", symbol)
    out["amount"] = out["volume"] * out["close"]
    out["n_sources"] = 3
    out["n_agree"] = 3
    out["volume_ok"] = True
    out["status"] = "ok"
    return out[curate.CURATED_COLUMNS]


def write_curated(frame: pd.DataFrame, symbol: str = SYMBOL) -> None:
    target = curate.curated_path(symbol)
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(target, index=False)


def write_events(events: pd.DataFrame, symbol: str = SYMBOL) -> None:
    path = actions_module.actions_path(symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    events.to_parquet(path, index=False)


@pytest.fixture
def home(quant_home, write_calendar):
    """干净工程：6 个交易日、一只 ETF、每天 1.5 元；没有 overrides.jsonl。"""
    write_calendar(DAYS)
    write_curated(flat_frame())
    return quant_home


def load() -> MarketData:
    return MarketData.load(make_universe(SYMBOL))


def app_with_commands():
    """本任务的命令还没在 cli.py 里注册（由负责人另外加），测试自己建一个 app 注册 commands_data。"""
    from quant.ops import commands_data

    app = typer.Typer(no_args_is_help=True)
    commands_data.register(app)
    return app


def cli(*args: str):
    return runner.invoke(app_with_commands(), list(args), env={"COLUMNS": "400"})


# ---------------------------------------------------------------- 留痕与撤销


def test_override_writes_and_reads_back(home):
    record = overrides.override(
        DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.777, reason="来源都录错"
    )
    assert record.key == f"{DAY:%Y-%m-%d}/{SYMBOL}/field/close"
    assert overrides.overrides_path() == paths.data_dir() / "overrides.jsonl"
    stored = overrides.read_overrides()
    assert len(stored) == 1
    assert stored[0].value == 1.777 and stored[0].reason == "来源都录错"
    assert stored[0].superseded is None and stored[0].decided_by == "user"
    assert [r.key for r in overrides.active_overrides()] == [record.key]
    assert [r.key for r in overrides.list_overrides(active_only=True)] == [record.key]


def test_revoke_marks_superseded_without_deleting_lines(home):
    first = overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.7,
                               reason="第一次")  # fmt: skip
    second = overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.8,
                                reason="第二次")  # fmt: skip
    lines = [json.loads(line) for line in
             overrides.overrides_path().read_text(encoding="utf-8").splitlines()]  # fmt: skip
    assert len(lines) == 2, "改同一条也只是追加，旧行被标记取代"
    assert lines[0]["superseded"] and lines[0]["revoke_reason"].startswith("被新裁决取代")
    assert lines[1]["superseded"] is None
    active = overrides.active_overrides()
    assert len(active) == 1 and active[0].value == 1.8

    victim = overrides.revoke_override(DAY, SYMBOL, overrides.KIND_FIELD, "撤了", field="close")
    assert victim is not None and victim.value == 1.8
    assert overrides.active_overrides() == []
    after = overrides.read_overrides()
    assert len(after) == 2, "撤销绝不删行"
    assert all(r.superseded for r in after)
    assert [r.key for r in after] == [first.key, second.key]
    assert (
        overrides.revoke_override(DAY, SYMBOL, overrides.KIND_FIELD, "再撤一次", field="close")
        is None
    )


def test_missing_file_is_pure_noop(quant_home, write_calendar):
    """没有 data/overrides.jsonl 时：读取为空，应用返回同一个对象（不给每次加载添开销）。"""
    write_calendar(DAYS)
    write_curated(flat_frame())
    assert not overrides.overrides_path().exists()
    assert overrides.read_overrides() == [] and overrides.active_overrides() == []
    frame = flat_frame()
    assert overrides.apply_frame(frame, SYMBOL) is frame
    assert overrides.apply_bars(frame, SYMBOL, []) is frame
    events = make_actions(SYMBOL, [(DAYS[2], 0.05, 1.0)])
    assert overrides.adjust_actions(events, SYMBOL, []) is events
    market = load()
    assert len(market.bars[SYMBOL]) == len(DAYS)
    assert "没有人工裁决" in overrides.overrides_summary()


def test_records_of_other_symbols_are_ignored(home):
    overrides.override(DAY, "159915.SZ", kind=overrides.KIND_FIELD, field="close", value=9.9,
                       reason="别的证券")  # fmt: skip
    assert load().bar(SYMBOL, DAY).close == PRICE


# ---------------------------------------------------------------- --set 的作用点


def test_set_field_changes_the_bar(home):
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=2.5,
                       reason="收盘价录错")  # fmt: skip
    market = load()
    assert market.bar(SYMBOL, DAY).close == 2.5
    assert market.last_close(SYMBOL, DAY) == 2.5
    assert market.view(DAYS[-1]).adjusted_close([SYMBOL]).loc[DAY, SYMBOL] == 2.5
    assert market.bar(SYMBOL, DAYS[0]).close == PRICE, "只改那一天"


def test_set_field_on_indexed_frame(home):
    """apply_bars 同时支持 date 列和 DatetimeIndex 索引（MarketData 用后者）。"""
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="high", value=3.0,
                       reason="最高价录错")  # fmt: skip
    indexed = flat_frame().set_index("date")[["open", "high", "low", "close", "volume"]]
    out = overrides.apply_frame(indexed, SYMBOL)
    assert out.loc[DAY, "high"] == 3.0
    assert isinstance(out.index, pd.DatetimeIndex)


def test_apply_frame_does_not_touch_files(home):
    """读时应用零副作用：raw/curated 的文件一个字节都没变。"""
    target = curate.curated_path(SYMBOL)
    digest = target.read_bytes()
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_SUSPENDED, reason="停牌")
    overrides.override(DAYS[0], SYMBOL, kind=overrides.KIND_FIELD, field="close", value=9.0,
                       reason="改一下")  # fmt: skip
    load()
    assert target.read_bytes() == digest


# ---------------------------------------------------------------- --as-suspended


def test_as_suspended_removes_the_bar(home):
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_SUSPENDED, reason="全天停牌")
    market = load()
    assert market.bar(SYMBOL, DAY) is None
    assert len(market.bars[SYMBOL]) == len(DAYS) - 1
    assert DAY not in market.bars[SYMBOL].index
    # 估值回退到前一根，而不是把那天当成 0
    assert market.last_bar_on_or_before(SYMBOL, DAY) == 2
    assert market.last_close(SYMBOL, DAY) == PRICE
    assert market.view(DAYS[-1]).bars_available(SYMBOL) == len(DAYS) - 1


def test_as_suspended_drops_event_effective_that_day(home):
    """除权日被标成停牌时，事件不该顺延到复牌日凭空多出一个折算步。"""
    ex_day = DAYS[2]
    write_events(make_actions(SYMBOL, [(ex_day, 0.0, 2.0)]))
    baseline = load()
    assert baseline.effective_actions(SYMBOL, None, DAYS[-1]) == []
    assert baseline.effective_actions(SYMBOL, None, ex_day) != []

    overrides.override(ex_day, SYMBOL, kind=overrides.KIND_SUSPENDED, reason="除权日停牌")
    market = load()
    assert market.action_frames[SYMBOL].empty or (
        market.effective_actions(SYMBOL, None, DAYS[-1]) == []
    )
    assert market.effective_actions(SYMBOL, None, DAYS[-1]) == []


# ---------------------------------------------------------------- --factor


def test_factor_changes_adjusted_price_only(home):
    """--factor 改的是除权事件的折算因子：只进复权价（策略信号）那条链路，不改未复权价。"""
    ex_day = DAYS[2]
    write_events(make_actions(SYMBOL, [(ex_day, 0.0, 2.0)]))
    before = load()
    assert before.bar(SYMBOL, ex_day).close == PRICE
    adjusted_before = before.view(DAYS[-1]).adjusted_close([SYMBOL])
    assert adjusted_before.loc[DAYS[-1], SYMBOL] == pytest.approx(3.0)

    overrides.override(ex_day, SYMBOL, kind=overrides.KIND_FACTOR, value=4.0, reason="比例录错")
    after = load()
    adjusted_after = after.view(DAYS[-1]).adjusted_close([SYMBOL])
    assert adjusted_after.loc[DAYS[-1], SYMBOL] == pytest.approx(6.0)
    assert adjusted_after.loc[DAYS[0], SYMBOL] == adjusted_before.loc[DAYS[0], SYMBOL]
    assert after.bar(SYMBOL, ex_day).close == PRICE, "撮合用的真实价格不受因子影响"
    assert after.action_frames[SYMBOL]["split_ratio"].iloc[0] == 4.0
    # 磁盘上的除权表没被改
    assert actions_module.read_actions(SYMBOL)["split_ratio"].iloc[0] == 2.0


def test_factor_needs_an_existing_event(home):
    """没有对应除权事件时 --factor 无处可改：记录照样留痕，数据不变。"""
    overrides.override(DAYS[2], SYMBOL, kind=overrides.KIND_FACTOR, value=3.0, reason="想改因子")
    assert len(overrides.active_overrides()) == 1
    assert load().view(DAYS[-1]).adjusted_close([SYMBOL]).loc[DAYS[-1], SYMBOL] == pytest.approx(
        PRICE
    )


# ---------------------------------------------------------------- 参数校验


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"kind": overrides.KIND_FIELD, "field": "nav", "value": 1.0}, "只能覆盖"),
        ({"kind": overrides.KIND_FIELD, "field": "amount", "value": -1.0}, "负数"),
        ({"kind": overrides.KIND_FIELD, "field": "volume", "value": -5.0}, "负数"),
        ({"kind": overrides.KIND_FIELD, "field": "close"}, "必须给出数值"),
        ({"kind": overrides.KIND_FACTOR, "value": 0.0}, "正数"),
        ({"kind": overrides.KIND_FACTOR, "value": -2.0}, "正数"),
        ({"kind": overrides.KIND_FACTOR, "value": float("nan")}, "正数"),
        ({"kind": "nonsense", "value": 1.0}, "未知的裁决种类"),
    ],
)
def test_illegal_values_are_rejected(home, kwargs, message):
    with pytest.raises(overrides.OverrideError) as excinfo:
        overrides.override(DAY, SYMBOL, reason="想试试", **kwargs)
    assert message in str(excinfo.value)
    assert overrides.read_overrides() == []


def test_illegal_date_and_blank_reason_rejected(home):
    with pytest.raises(overrides.OverrideError):
        overrides.override("2026-13-45", SYMBOL, kind=overrides.KIND_SUSPENDED, reason="坏日期")
    with pytest.raises(overrides.OverrideError):
        overrides.override("20261120", SYMBOL, kind=overrides.KIND_SUSPENDED, reason="不是这个格式")
    with pytest.raises(overrides.OverrideError):
        overrides.override(DAY, SYMBOL, kind=overrides.KIND_SUSPENDED, reason="   ")
    with pytest.raises(overrides.OverrideError):
        overrides.revoke_override(DAY, SYMBOL, overrides.KIND_FIELD, "  ", field="close")
    assert overrides.read_overrides() == []


# ---------------------------------------------------------------- 与 adjudicate 的关系


def test_adjudicate_and_override_do_not_clobber_each_other(home):
    """两边各自留痕、互不删除；同一字段都有生效记录时 override 赢（顺序在代码里定死）。"""
    adjudicate.adjudicate(DAY.date(), SYMBOL, "close", 1.9, reason="R5 的裁决")
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=2.4,
                       reason="R8 的裁决")  # fmt: skip
    assert len(adjudicate.read_adjudications()) == 1
    assert adjudicate.read_adjudications()[0].superseded is None
    assert len(overrides.read_overrides()) == 1

    frame = flat_frame()
    out = overrides.apply_frame(frame, SYMBOL)
    assert out.loc[out["date"] == DAY, "close"].iloc[0] == 2.4, "override 后套，赢"

    overrides.revoke_override(DAY, SYMBOL, overrides.KIND_FIELD, "先撤 override", field="close")
    assert len(adjudicate.read_adjudications()) == 1, "撤 override 不动 adjudicate 的行"
    back = overrides.apply_frame(frame, SYMBOL)
    assert back.loc[back["date"] == DAY, "close"].iloc[0] == 1.9

    adjudicate.revoke(DAY.date(), SYMBOL, "close", reason="撤 R5")
    assert len(overrides.read_overrides()) == 1, "撤 adjudicate 不动 override 的行"
    assert overrides.active_overrides() == []


# ---------------------------------------------------------------- 命令行


def test_cli_write_list_and_revoke(home):
    stamp = f"{DAY:%Y-%m-%d}"
    written = cli("data-override", SYMBOL, "--date", stamp, "--set", "close=2.22",
                  "--reason", "三个来源都录错")  # fmt: skip
    assert written.exit_code == 0, written.output
    assert "已记录裁决" in written.output
    assert overrides.active_overrides()[0].value == 2.22
    assert load().bar(SYMBOL, DAY).close == 2.22, "命令行写的裁决真的参与计算"

    listed = cli("data-override")
    assert listed.exit_code == 0, listed.output
    assert SYMBOL in listed.output and "2.22" in listed.output

    revoked = cli("data-override", SYMBOL, "--revoke", "--date", stamp, "--field", "close",
                  "--reason", "其实没错")  # fmt: skip
    assert revoked.exit_code == 0, revoked.output
    assert "已撤销" in revoked.output
    assert overrides.active_overrides() == []
    stored = overrides.read_overrides()
    assert len(stored) == 1 and stored[0].superseded is not None, "撤销只标记，行还在"
    assert load().bar(SYMBOL, DAY).close == PRICE


def test_cli_suspended_and_factor_branches(home):
    write_events(make_actions(SYMBOL, [(DAYS[2], 0.0, 2.0)]))
    suspended = cli("data-override", SYMBOL, "--date", f"{DAY:%Y-%m-%d}", "--as-suspended",
                    "--reason", "停牌")  # fmt: skip
    assert suspended.exit_code == 0, suspended.output
    assert load().bar(SYMBOL, DAY) is None

    factor = cli("data-override", SYMBOL, "--date", f"{DAYS[2]:%Y-%m-%d}", "--factor", "4",
                 "--reason", "折算因子录错")  # fmt: skip
    assert factor.exit_code == 0, factor.output
    assert load().action_frames[SYMBOL]["split_ratio"].iloc[0] == 4.0
    assert "复权价" in factor.output


def test_cli_rejects_bad_arguments(home):
    stamp = f"{DAY:%Y-%m-%d}"
    cases = [
        ["data-override", SYMBOL, "--date", stamp, "--set", "nav=1.0", "--reason", "字段不在范围"],
        ["data-override", SYMBOL, "--date", stamp, "--set", "close=abc", "--reason", "值不是数字"],
        ["data-override", SYMBOL, "--date", stamp, "--set", "close", "--reason", "少了等号"],
        ["data-override", SYMBOL, "--date", stamp, "--factor", "-0.5", "--reason", "负因子"],
        ["data-override", SYMBOL, "--date", stamp, "--reason", "三种模式都没给"],
        [
            "data-override",
            SYMBOL,
            "--date",
            stamp,
            "--as-suspended",
            "--factor",
            "2",
            "--reason",
            "给了两个",
        ],  # fmt: skip
        ["data-override", SYMBOL, "--reason", "没给日期"],
        [
            "data-override",
            SYMBOL,
            "--date",
            "2026年11月20日",
            "--as-suspended",
            "--reason",
            "坏日期",
        ],
        ["data-override", SYMBOL, "--date", stamp, "--as-suspended"],
    ]
    for args in cases:
        result = cli(*args)
        assert result.exit_code != 0, args
    assert overrides.read_overrides() == []


def test_cli_bad_arguments_never_warn_about_history(booked):
    """参数不合法时不该先抛出「改历史」的警告——校验在写之前就得拦掉。"""
    target = booked[20]
    result = cli("data-override", SYMBOL, "--date", f"{target:%Y-%m-%d}", "--set", "nav=1.0",
                 "--reason", "字段不在范围")  # fmt: skip
    assert result.exit_code != 0
    assert "警告" not in result.output and "account-rebase" not in result.output
    assert overrides.active_overrides(SYMBOL) == []


def test_cli_revoke_without_active_record_exits_nonzero(home):
    result = cli("data-override", SYMBOL, "--revoke", "--date", f"{DAY:%Y-%m-%d}",
                 "--reason", "什么都没写过")  # fmt: skip
    assert result.exit_code != 0


# ---------------------------------------------------------------- 改历史要警告


@pytest.fixture
def booked(tmp_path, monkeypatch):
    """QUANT_HOME 指向临时目录，里面有一个已经记到账的模拟盘账户 acct（行情走真实的清洗层）。"""
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    from quant.data import calendar

    days = pd.bdate_range("2026-01-05", periods=60)
    target = calendar.calendar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(target, index=False)
    calendar._load.cache_clear()
    symbols = BOOKED_SYMBOLS
    universe = make_universe(*symbols, t0=("518880.SH",))
    for symbol in symbols:
        write_curated(flat_frame(days, PRICE if symbol == SYMBOL else 2.0, symbol))
    ledger.create_account(
        ledger.AccountConfig(
            "acct",
            ledger.PAPER,
            20000.0,
            f"{days[10]:%Y-%m-%d}",
            {"lookback": 20, "top_k": 1, "frequency": "weekly"},
        ),
        universe,
        make_costs(slippage_rate=0.0005),
    )
    market = MarketData.load(universe, until=days[25])
    ledger.advance("acct", days[25], market)
    assert ledger.load_account("acct").last_day == f"{days[25]:%Y-%m-%d}"
    yield days
    calendar._load.cache_clear()


def next_after(days: pd.DatetimeIndex, stamp: str) -> pd.Timestamp:
    """日历里某一天之后的第一个交易日。"""
    later = days[days > pd.Timestamp(stamp)]
    return later[0]


def test_cli_warns_when_the_day_is_already_booked(booked):
    target = booked[20]
    result = cli("data-override", SYMBOL, "--date", f"{target:%Y-%m-%d}", "--set", "close=1.111",
                 "--reason", "现场修数")  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "警告" in result.output
    assert "account-rebase" in result.output
    assert "acct" in result.output
    assert len(overrides.active_overrides(SYMBOL)) == 1, "警告之后仍然允许写入"


def test_cli_no_warning_for_a_day_the_account_has_not_booked(booked):
    upcoming = next_after(booked, ledger.load_account("acct").last_day)
    result = cli("data-override", SYMBOL, "--date", f"{upcoming:%Y-%m-%d}", "--as-suspended",
                 "--reason", "明天停牌")  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "警告" not in result.output and "account-rebase" not in result.output
    assert len(overrides.active_overrides(SYMBOL)) == 1


# ---------------------------------------------------------------- 重放一致性


def test_override_on_booked_day_breaks_replay_until_rebase(booked):
    """规格最重要的正确性：改已记账的日子 → 逐日核对不一致 → account-rebase 之后重新一致。"""
    from quant.paper import daily

    name = "acct"
    assert ledger.verify(name, daily.load_market(name, booked[-1])) == []

    target = booked[20]
    overrides.override(target, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.001,
                       reason="故意改历史")  # fmt: skip
    found = ledger.verify(name, daily.load_market(name, booked[-1]))
    assert found, "改了已记账的日子，回放核对必须报不一致"
    assert found[0].date == f"{target:%Y-%m-%d}"

    ledger.rebase(name, "按 data-override 修正历史后重新定基")
    assert ledger.verify(name, daily.load_market(name, booked[-1])) == []


def test_override_on_unbooked_day_keeps_replay_consistent(booked):
    """裁决存在的意义：账户还没记到的日子按裁决走，已有账本的重放仍然逐日一致。"""
    from quant.paper import daily

    name = "acct"
    upcoming = next_after(booked, ledger.load_account(name).last_day)
    overrides.override(upcoming, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.234,
                       reason="今天各来源全错")  # fmt: skip
    market = daily.load_market(name, booked[-1])
    assert market.bar(SYMBOL, upcoming).close == 1.234
    assert ledger.verify(name, market) == []
    # 记账之后重放仍然一致（新的一天用的是裁决后的价格）
    ledger.advance(name, upcoming, market)
    assert ledger.verify(name, daily.load_market(name, booked[-1])) == []


def test_validate_reports_effective_overrides(booked):
    """校验把「今天被人工改过」写进日报（只有提醒，不该新增错误）。"""
    from quant.data import validate

    universe = make_universe(*BOOKED_SYMBOLS, t0=("518880.SH",))
    day = booked[20].date()
    before = validate.validate(universe, day)
    overrides.override(
        booked[20], SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.4, reason="来源都错"
    )
    overrides.override(booked[21], SYMBOL, kind=overrides.KIND_SUSPENDED, reason="停牌")
    after = validate.validate(universe, day)
    notes = [p for p in after if p.subject == "人工裁决（override）"]
    assert notes and all(p.level == "warning" for p in notes)
    assert any("参与了今天的计算" in str(p) for p in notes)
    assert not any(p.subject.startswith("人工裁决（override）") for p in before)


def test_summary_lists_active_and_revoked(home):
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_FACTOR, value=2.0, reason="因子")
    overrides.override(DAYS[0], SYMBOL, kind=overrides.KIND_SUSPENDED, reason="停牌")
    overrides.revoke_override(DAYS[0], SYMBOL, overrides.KIND_SUSPENDED, "撤掉")
    text = overrides.overrides_summary()
    assert "共 2 条" in text and "有效：1 条" in text and "已撤销：1 条" in text
    assert "折算因子改为 2" in text


def test_replacing_a_record_keeps_the_old_line(home):
    """同一条改成新值：旧行只是被标记取代，两条都留在文件里（与 adjudicate 一致）。"""
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=1.0,
                       reason="旧")  # fmt: skip
    overrides.override(DAY, SYMBOL, kind=overrides.KIND_FIELD, field="close", value=2.0,
                       reason="新")  # fmt: skip
    lines = overrides.overrides_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["superseded"] is not None
    assert json.loads(lines[1])["superseded"] is None
    assert load().bar(SYMBOL, DAY).close == 2.0

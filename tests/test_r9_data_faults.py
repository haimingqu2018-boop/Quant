"""第 9 轮 §3：喂进去的数据本身是坏的，系统该当什么反应。

这一文件问的是"**行情层出问题**时流程停在哪、说什么"，不是崩在中途（那是 `test_r9_crash.py`）。
口径对着源码核实过（`quant/data/curate.py:236-270`、`quant/data/validate.py`、`quant/paper/daily.py:156-240`）：

- 清洗层 `status != "ok"` 的日子对系统**等同于没有行情**：`MarketData.load` 只读 ok 的行；
- 只有"今天"缺确认才升格成 error 并**停住这个账户**（`daily.py` 的 `own_errors` 分支），
  历史上的待查日只进日报当提醒；
- 人工裁决（`data-override --set`）是唯一能把一个待查日救回计算桌的入口。第 9 轮把它缺的
  另一半补上：`overrides.keep_rescued()` 放行被 `--set` 覆盖且价格齐全的那一天，
  `validate` 对应的 error 降级成写明依据的 warning——本文件把这两个方向都钉住；
- 来源**一致地**错（全体 +30%）清洗层照收，靠的是涨跌幅校验那一关；
- 来源**悄悄改写历史**靠 `write_daily_tracked` 留旧行 + 回放核对拦住，出口是 `account-rebase`。

边界跟整轮一样：不联网、真柜台一行代码都不碰（全部 `--no-fetch`），
2024-01-02 之后的真实行情一行不读，行情全部来自 `tests/r1util.py` 的合成数据。
"""

from __future__ import annotations

import math

import faults
import pandas as pd
from r1util import SYMBOLS, key, run, runner

from quant import paths
from quant.config import load_universe
from quant.data import calendar, curate, store, validate
from quant.data.schema import finalize_daily
from quant.ops import alerts
from quant.ops.cli import app
from quant.paper import daily, ledger

SOURCES = ("tdx", "baostock", "sina")
PRICE_FIELDS = ("open", "high", "low", "close")


def _cli(*args: str, ok: bool | None = None):
    result = runner.invoke(app, list(args), env={"COLUMNS": "400"})
    if result.exception is not None and not isinstance(result.exception, SystemExit):
        raise result.exception
    if ok is not None:
        assert (result.exit_code == 0) == ok, result.output
    return result


def recurate(*symbols: str) -> None:
    """改完原始层就得重跑清洗，否则 curated 还是旧的，而 `MarketData.load` 只读 curated。"""
    universe = load_universe()
    days = calendar.load()
    for symbol in symbols:
        curate.curate_symbol(symbol, days, universe.kind_of(symbol))


def status_of(symbol: str, day) -> str | None:
    frame = curate.read_curated(symbol, only_ok=False)
    hit = frame[frame["date"] == pd.Timestamp(day)]
    return None if hit.empty else str(hit.iloc[0]["status"])


def visible_days(symbol: str):
    """撮合与估值实际看得见的那些天（只读 ok 行，与 `MarketData.load` 同一帧）。"""
    return set(pd.DatetimeIndex(curate.read_curated(symbol)["date"]))


def original_row(symbol: str, day) -> dict:
    """改动之前那天的字段值，用来当"人工裁决的权威价"或做对照。"""
    frame = pd.read_parquet(store.daily_path("tdx", symbol))
    return frame[frame["date"] == pd.Timestamp(day)].iloc[0].to_dict()


def set_day(symbol: str, day, values: dict, *, tracked: bool = False) -> None:
    """把某天的字段改成给定值。

    三个来源一起改 = "一致地错"（清洗层照收，只能靠业务规则拦）；
    只改一个来源 = "分歧"（清洗层记待查）。两类故障都得能造出来。
    """
    for name in SOURCES:
        path = store.daily_path(name, symbol)
        frame = pd.read_parquet(path)
        hit = frame["date"] == pd.Timestamp(day)
        assert hit.any(), f"注入没命中：{name} 里根本没有 {key(day)} 这一天"
        for column, value in values.items():
            frame.loc[hit, column] = value
        table = finalize_daily(frame, symbol, name)
        if tracked:
            store.write_daily_tracked(table, name, symbol)
        else:
            store.write_daily(table, name, symbol)
    recurate(symbol)


def disagree(symbol: str, day) -> None:
    """三个来源在有一天各说各的：谁也不等于谁，清洗层给不出多数。"""
    for factor, name in zip((1.010, 1.020, 1.030), SOURCES, strict=True):
        path = store.daily_path(name, symbol)
        frame = pd.read_parquet(path)
        hit = frame["date"] == pd.Timestamp(day)
        assert hit.any(), f"注入没命中：{name} 里没有 {key(day)}"
        for column in PRICE_FIELDS:
            frame.loc[hit, column] = frame.loc[hit, column] * factor
        store.write_daily(finalize_daily(frame, symbol, name), name, symbol)
    recurate(symbol)


def truncate(symbol: str, through) -> None:
    """三个来源都只到 `through`（含）为止：模拟"数据没跟上今天"。"""
    for name in SOURCES:
        frame = pd.read_parquet(store.daily_path(name, symbol))
        frame = frame[frame["date"] <= pd.Timestamp(through)]
        store.write_daily(finalize_daily(frame, symbol, name), name, symbol)
    recurate(symbol)


def mine(problems, symbol: str, level: str) -> list[str]:
    return [str(p) for p in problems if p.level == level and p.subject == symbol]


def bad_numbers(value, path: str = "entry") -> list[str]:
    """账面记录里出现 NaN 就是"算出了假净值"，这里把它找出来。"""
    bad: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            bad += bad_numbers(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            bad += bad_numbers(v, f"{path}[{i}]")
    elif isinstance(value, float) and not math.isfinite(value):
        bad.append(path)
    return bad


def market_asof(name: str, day):
    return daily.load_market(name, pd.Timestamp(day))


# ---------------------------------------------------------------- 少一个来源 / 各说各的


def test_一个来源缺失_另两个一致仍然确认_记账照常(project):
    """来源覆盖不齐是常态：少一个不该把流程停下，也不该让那一天变成待查。"""
    market, days = project
    symbol = SYMBOLS[0]
    store.daily_path("sina", symbol).unlink()
    recurate(symbol)

    assert status_of(symbol, days[34]) == curate.OK, status_of(symbol, days[34])
    curated = curate.read_curated(symbol, only_ok=False)
    assert int(curated["n_sources"].min()) == 2, curated["n_sources"].tolist()
    problems = validate.validate(load_universe(), days[34].date())
    assert not mine(problems, symbol, "error"), problems

    assert run(days[34]).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]
    assert ledger.verify("acct", market) == []


def test_三源各说各的_当天等同于没有行情_记账停下(project):
    """没有多数就没有确认：这一天系统当它不存在，而且不许悄悄往前走。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    before = faults.journal_dates("acct")
    symbol, day = SYMBOLS[0], days[35]
    disagree(symbol, day)

    assert status_of(symbol, day) == curate.DISAGREE, status_of(symbol, day)
    assert pd.Timestamp(day) not in visible_days(symbol), "待查的日子进了撮合"

    problems = validate.validate(load_universe(), day.date())
    errors = mine(problems, symbol, "error")
    assert errors and "未获确认" in errors[0], errors

    result = run(day)
    assert result.exit_code != 0, result.output
    assert "数据校验没有通过" in result.output, result.output
    assert faults.journal_dates("acct") == before, "数据没确认却还是记了账"
    rows = [r for r in alerts.read_lines() if str(r["key"]).startswith(f"validate_error/{symbol}")]
    assert rows, "校验报了 error 却没有对应告警，第二天没人知道为什么停"


# ---------------------------------------------------------------- 人工裁决救回一天


def test_set裁决把待查的一天救回计算_校验降级且记账走得了(project):
    """`--set` 本来就是为"哪都不肯信的某一天"准备的：裁决做完流程还停着，等于这个入口没用。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    symbol, day = SYMBOLS[0], days[35]
    stamp = key(day)
    truth = original_row(symbol, day)
    disagree(symbol, day)
    assert status_of(symbol, day) == curate.DISAGREE

    for field in PRICE_FIELDS:
        out = _cli(
            "data-override",
            symbol,
            "--date",
            stamp,
            "--set",
            f"{field}={float(truth[field]):.4f}",
            "--reason",
            "各来源一直对不上，按交易所公布价补齐",
        )
        assert "已记录裁决" in out.output, out.output

    # 磁盘上的清洗层一个字没改：override 只作用于读
    assert status_of(symbol, day) == curate.DISAGREE
    bar = market_asof("acct", day).bar(symbol, pd.Timestamp(day))
    assert bar is not None, "裁决生效了却仍然读不到 bar"
    assert abs(bar.close - float(truth["close"])) < 5e-4, (bar, truth["close"])

    problems = validate.validate(load_universe(), day.date())
    assert not mine(problems, symbol, "error"), problems
    rescued = [p for p in problems if p.level == "warning" and "已按人工裁决计算" in str(p)]
    assert rescued, problems

    assert run(day).exit_code == 0
    assert stamp in faults.journal_dates("acct")
    assert ledger.verify("acct", market_asof("acct", day)) == []


def test_撤销裁决之后那天重新变成待查_校验重新报错(project):
    """方向必须两头都钉住：撤销之后"救回"立刻失效，不能留下幽灵值继续算。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    symbol, day = SYMBOLS[0], days[35]
    stamp = key(day)
    truth = original_row(symbol, day)
    disagree(symbol, day)
    for field in PRICE_FIELDS:
        _cli(
            "data-override",
            symbol,
            "--date",
            stamp,
            "--set",
            f"{field}={float(truth[field]):.4f}",
            "--reason",
            "先按公布价补齐",
        )
    assert market_asof("acct", day).bar(symbol, pd.Timestamp(day)) is not None

    for field in PRICE_FIELDS:
        _cli(
            "data-override",
            symbol,
            "--revoke",
            "--date",
            stamp,
            "--field",
            field,
            "--reason",
            "测试撤销",
        )
    assert market_asof("acct", day).bar(symbol, pd.Timestamp(day)) is None, "撤销后还在用旧裁决"
    errors = mine(validate.validate(load_universe(), day.date()), symbol, "error")
    assert errors and "未获确认" in errors[0], errors
    assert run(day).exit_code != 0
    assert stamp not in faults.journal_dates("acct")


def test_set裁决造不出整行缺失的一天_命令行当场说清(project):
    """`--set` 改得值、造不出行。整行都没有时不许让人以为"已经补好了"。"""
    market, days = project
    symbol, day = SYMBOLS[0], days[34]
    truth = original_row(symbol, day)
    truncate(symbol, days[33])
    assert status_of(symbol, day) is None, "原始层截掉了 yet 清洗层还留着那一行"

    out = _cli(
        "data-override",
        symbol,
        "--date",
        key(day),
        "--set",
        f"close={float(truth['close']):.4f}",
        "--reason",
        "试着把缺的那一天补出来",
    )
    assert "没有" in out.output and "那一行" in out.output, out.output
    assert pd.Timestamp(day) not in visible_days(symbol), "整行缺失被 --set 造出了 bar"
    errors = mine(validate.validate(load_universe(), day.date()), symbol, "error")
    assert errors and "数据只到" in errors[0], errors


# ---------------------------------------------------------------- 一致地错 / 改写历史


def test_全体一致的荒谬价格_清洗层照收但涨跌幅校验拦住(project):
    """三个来源一起错（单位、复权、拼接）时投票毫无办法，兜底只能是业务规则。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    before = faults.journal_dates("acct")
    symbol, day = SYMBOLS[0], days[35]
    truth = original_row(symbol, day)
    set_day(symbol, day, {k: float(truth[k]) * 1.3 for k in PRICE_FIELDS})

    assert status_of(symbol, day) == curate.OK, "三个来源一致，清洗层本该照收"
    assert pd.Timestamp(day) in visible_days(symbol)
    errors = mine(validate.validate(load_universe(), day.date()), symbol, "error")
    assert any("超过涨跌幅限制" in e for e in errors), errors

    result = run(day)
    assert result.exit_code != 0, result.output
    assert faults.journal_dates("acct") == before, "超限的价格被记进账里了"


def test_来源悄悄改写历史_旧行另存_回放核对拦住并指向accountrebase(project):
    """免费来源会修订历史。改完账面必须对不上并停下，而且给出可执行的出口。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    before = faults.journal_dates("acct")
    symbol, past = SYMBOLS[0], days[31]
    truth = original_row(symbol, past)
    set_day(symbol, past, {k: round(float(truth[k]) * 1.02, 3) for k in PRICE_FIELDS}, tracked=True)

    archived = list((paths.raw_dir() / "revisions").glob(f"*/{symbol}_*.parquet"))
    assert archived, "来源改写过历史却没有另存旧记录，回测对不上时无据可查"
    old = pd.read_parquet(archived[0])
    old_close = float(old.loc[old["date"] == pd.Timestamp(past), "close"].iloc[0])
    assert abs(old_close - float(truth["close"])) < 1e-9, (old_close, truth["close"])

    result = run(days[35])
    assert result.exit_code != 0, result.output
    assert "回放核对不一致" in result.output, result.output
    assert "account-rebase" in result.output, result.output
    assert faults.journal_dates("acct") == before, "核对不一致还继续推进"
    rows = [r for r in alerts.read_lines() if str(r["key"]).startswith("replay_mismatch/acct")]
    assert rows, "核对不一致没有留下告警"

    _cli("account-rebase", "acct", "--reason", "已查明：来源修订了历史，以当前数据为准", ok=True)
    assert run(days[35]).exit_code == 0
    assert key(days[35]) in faults.journal_dates("acct")


# ---------------------------------------------------------------- 滞后、NaN、日历、停牌


def test_数据没跟上今天_停下并写明数据只到哪天_补回后能接上(project):
    market, days = project
    symbol, day = SYMBOLS[0], days[32]
    assert run(days[31]).exit_code == 0
    before = faults.journal_dates("acct")
    truth = {s: pd.read_parquet(store.daily_path(s, symbol)) for s in SOURCES}
    truncate(symbol, days[31])

    errors = mine(validate.validate(load_universe(), day.date()), symbol, "error")
    assert errors and "数据只到" in errors[0] and key(days[31]) in errors[0], errors

    result = run(day)
    assert result.exit_code != 0, result.output
    assert faults.journal_dates("acct") == before, "数据滞后却把这一天混过去了"

    for name in SOURCES:  # 来源补齐之后不重记、照旧往前推
        store.write_daily(finalize_daily(truth[name], symbol, name), name, symbol)
    recurate(symbol)
    assert run(day).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:33]]


def test_价格字段全是NaN_既不确认也不落进日志(project):
    """NaN 比缺一天更坏：它形状对、能算，算出来的净值却是 NaN。这里要求它一步都走不出去。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    before = faults.journal_dates("acct")
    symbol, day = SYMBOLS[0], days[35]
    nan = float("nan")
    set_day(symbol, day, {k: nan for k in PRICE_FIELDS})

    assert status_of(symbol, day) != curate.OK, status_of(symbol, day)
    assert pd.Timestamp(day) not in visible_days(symbol), "全 NaN 的一行进了撮合"
    result = run(day)
    assert result.exit_code != 0, result.output
    assert faults.journal_dates("acct") == before
    for entry in ledger.read_journal("acct"):
        assert bad_numbers(entry) == [], (entry["date"], bad_numbers(entry))


def test_交易日历覆盖不到当天_停下并说清是日历问题(project):
    """年初最常见的故障：日历还没更新，流程必须停在那里等人，而不是拿旧日历硬推。"""
    market, days = project
    target = calendar.calendar_path()
    backup = target.with_suffix(".bak")
    target.rename(backup)
    try:
        result = run(days[34])
        assert result.exit_code == 1, result.output
        assert "交易日历有问题，今天什么都不做" in result.output, result.output
        assert "update-data" in result.output, "只说坏了不说下一步该干什么"
        assert not isinstance(result.exception, calendar.CalendarError), (
            f"日历缺失应该是流程停下来，不是把命令打崩：{result.exception!r}"
        )
        assert faults.journal_dates("acct") == [], "日历读不出来却记了账"
    finally:
        backup.rename(target)
    assert run(days[34]).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]


def test_缺口由停牌参考解释_不再报数据没跟上(project):
    """停牌那来本来就没有行情：靠配套参考把它解释掉，免得每个停牌的标的天天报警。"""
    market, days = project
    symbol, day = SYMBOLS[0], days[34]
    store.write_reference("suspended", symbol, pd.DataFrame({"date": [pd.Timestamp(day)]}))
    truncate(symbol, days[33])

    problems = validate.validate(load_universe(), day.date())
    assert not mine(problems, symbol, "error"), problems
    notes = [str(p) for p in problems if p.subject == symbol and p.level == "warning"]
    assert any("起停牌" in n for n in notes), notes

    result = run(day)
    assert "数据校验没有通过" not in result.output, result.output


def test_日历存在时数据版本清单真的记上了(project):
    """第 9 轮独立参考实现撞到的缺陷（记在 `review\\R9_fault_matrix.md` 第 7 节）。

    `versions.record_run` 里算"日历版本"那行原本拿 float 的 `st_mtime` 去套日期格式串，
    一调用就 `ValueError`；而调用方（`daily.py`）把它包在 `except` 里，于是这份审计清单
    **从写下那天起一次都没成功记过**，也没有任何地方把这件事报出来。
    现在两头都钉住：直接调，记不上就算失败；走流程，也不能再冒"没记上"的说法。
    """
    import re

    from quant.data import versions

    _, days = project
    record = versions.record_run(list(SYMBOLS))
    assert record.calendar_version is not None, "日历文件明明在，版本却记成 None"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", record.calendar_version), record.calendar_version
    assert record.data_versions, "标的池的原始层都写好了，数据版本清单却是空的"
    back = versions.read_versions(record.run_id)
    assert back is not None and back.calendar_version == record.calendar_version

    result = run(days[34])
    assert result.exit_code == 0, result.output
    assert "数据版本没记上" not in result.output, result.output

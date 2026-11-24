"""第 9 轮 §5：重复提交与幂等。

这一文件问的是另一件事：**同一件事被人（或崩掉之后的重跑）做了两遍，账面和柜台各看到什么。**
`test_r9_crash.py` 钉的是"崩在半路账会不会算错"，这里钉的是"命令层面重复"：

- 记账：同一个交易日跑两遍，日志只有一条，最后一天的记录逐字段不变；
- 报单：同一份清单连着敲三次 `submit-order`，通道只收到一次报单——每次都新建通道实例也照样只一次
  （真正的护栏是订单日志，不是通道里的内存）；
- 导入成交：同一份文件导两次是**替换**不是叠加；这一天已经记过账就要被拒，且原因写清是"已经处理完"，
  不是格式错误；
- 资金进出：同一天登记两笔**金额累加**——这是设计如此，本文件把它钉住，防止后面哪一轮把它
  当"重复提交"顺手"修"掉；
- 告警：同一个问题反复出现只留一条，靠计数说明它响过几次。

边界跟整轮一样：不联网、不碰真柜台（`fake_xtquant` / 模拟通道）、封存期一行不读。
"""

from __future__ import annotations

import faults
import pytest
from conftest import make_costs, make_universe
from r1util import PARAMS, SYMBOLS, key, run, runner

from quant import control, paths
from quant.live import sim_channel
from quant.ops import alerts
from quant.ops.cli import app
from quant.paper import ledger


def _cli(*args: str, ok: bool | None = None):
    result = runner.invoke(app, list(args), env={"COLUMNS": "400"})
    if result.exception is not None and not isinstance(result.exception, SystemExit):
        raise result.exception
    if ok is not None:
        assert (result.exit_code == 0) == ok, result.output
    return result


def add_live(name: str, days) -> str:
    ledger.create_account(
        ledger.AccountConfig(name, ledger.LIVE, 20000.0, key(days[30]), dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )
    return name


def execution_toml(mode: str = "sim", *, enabled: bool = True) -> None:
    """写 QUANT_HOME 下的 config/execution.toml（`project` 已经把仓库那份复制进临时目录了）。"""
    target = paths.config_dir() / "execution.toml"
    target.write_text(
        "[auto_trade]\n"
        f"enabled = {'true' if enabled else 'false'}\n"
        f'mode = "{mode}"\n'
        'confirm_phrase = "我已知风险并自担合规"\n\n'
        "[sim_channel]\nfill_delay_ms = 0\npartial_rate = 0.0\nrandom_seed = 7\n",
        encoding="utf-8",
    )


def latest_ticket(name: str):
    files = sorted((ledger.account_dir(name) / "tickets").glob("*.csv"))
    assert files, "清单没写出来，后面三条命令都没有可操作的对象"
    return files[-1]


def broker_export(name: str, tmp_path):
    """照清单"下单"：买卖都按建议限价成交（演练用的价一定在涨跌停以内），买入用账面现金卡数量。

    写成券商客户端导出的那个样子（GBK、带"证券买入"这种操作名），让 `fills-import` 走真实解析路径。
    """
    import pandas as pd

    ticket = latest_ticket(name)
    day = ticket.stem
    plan = pd.read_csv(ticket, dtype=str, encoding="utf-8-sig")
    cash = ledger.load_account(name).cash
    lines = ["成交日期,证券代码,操作,成交数量,成交均价,成交金额,手续费"]
    for row in sorted(plan.to_dict("records"), key=lambda r: r["方向"] != "卖出"):
        code, quantity, limit = row["证券代码"], int(row["数量"]), float(row["建议限价"])
        price = limit
        if row["方向"] == "卖出":
            cash += quantity * price - 5
        else:
            quantity = min(quantity, int((cash - 5) / price // 100) * 100)
            if quantity <= 0:
                continue
            cash -= quantity * price + 5
        lines.append(
            f"{day.replace('-', '')},{code},证券{row['方向']},{quantity},{price:.3f},"
            f"{quantity * price:.2f},5.00"
        )  # fmt: skip
    if len(lines) == 1:
        return None, day
    target = tmp_path / f"成交_{day.replace('-', '')}.csv"
    target.write_text("\n".join(lines) + "\n", encoding="gbk")
    return target, day


def must_export(name: str, tmp_path):
    """`broker_export` 的"这天真有成交"版本：前提没了就报错，**不许写成 skip**。

    规格 §9.7 的那条硬规矩（"不许用 xfail 掩掉缺陷"）同样适用于跳过：这三条用例证明的是
    "同一份成交导入两次只认一份""已记账那天再导入被拒""none→import 可以、import→none 要先 --discard"。
    哪天合成行情变了、清单上凑不出一个可成交的委托，这几条就一个字都没证明——
    静默跳过等于把"没测到"盖成"测过了"，必须让它红，由人把数据改回有单可成。
    """
    export, day = broker_export(name, tmp_path)
    assert export is not None, (
        f"{day} 那天清单上没生成任何可成交的委托，导入这一类用例没有前提。"
        "请调整合成行情/账户现金，让这一天真的有单可成（规格 §9.7：不许把没测到的写成跳过）。"
    )
    return export, day


# ---------------------------------------------------------------- 记账的重复执行


def test_同一个交易日跑两遍_日志只有一条且最后一天逐字段不变(project):
    market, days = project
    assert run(days[34]).exit_code == 0
    first = ledger.read_journal("acct")
    assert [e["date"] for e in first] == [key(d) for d in days[30:35]]

    again = run(days[34])
    assert again.exit_code == 0, again.output
    after = ledger.read_journal("acct")
    assert [e["date"] for e in after] == [e["date"] for e in first], "同一天被记了两遍"
    assert after[-1] == first[-1], "第二次跑改动了最后一天的记录"
    assert ledger.verify("acct", market) == []


def test_同一天被手工写进日志两遍_读的时候报错不静默接受(project):
    """账面"看起来正常"是最坏的结果：这里要的是它一读就报错，并且拒绝再往前走。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    target = ledger.journal_path("acct")
    lines = target.read_text(encoding="utf-8").splitlines()
    target.write_text("\n".join(list(lines) + [lines[-1]]) + "\n", encoding="utf-8")

    with pytest.raises(ledger.LedgerError) as exc:
        ledger.read_journal("acct")
    assert "严格递增" in str(exc.value), exc.value
    assert run(days[35]).exit_code == 1, "日志里重了一天还照常推进"
    assert faults.journal_line_count("acct") == len(lines) + 1, "报错的那次又动了日志"


# ---------------------------------------------------------------- 报单的重复提交


def test_同一份清单连报三次_通道只收到一次报单(project, monkeypatch, tmp_path):
    """每次命令都新建一个通道实例（模拟通道里的委托表是空的），所以护栏只能是盘上的订单日志。

    这一条同时否掉两种"看起来能过"的想法：把幂等寄托在通道内存上、或者寄托在"同一天只会被敲一次"上。
    """
    market, days = project
    name = add_live("live", days)
    execution_toml()
    assert run(days[34], ["--account", name]).exit_code in (0, 1)

    calls = faults.recorder(monkeypatch, sim_channel.SimChannel, "submit")
    first = _cli("submit-order", name, "--force", ok=None).output
    submitted = len(calls)
    assert submitted >= 1, first

    second = _cli("submit-order", name, "--force", ok=None).output
    third = _cli("submit-order", name, "--force", ok=None).output
    assert len(calls) == submitted, (
        f"三次命令报了 {len(calls)} 笔单，柜台会当成 {len(calls)} 笔真单："
        f"\n第二次：{second}\n第三次：{third}"
    )
    assert "幂等" in second and "幂等" in third, (second, third)
    orders = ledger.account_dir(name) / "orders"
    files = sorted(orders.glob("*.jsonl")) if orders.exists() else []
    assert files, "订单日志没落盘，重跑就没有任何东西可依据"


def test_重连之后重复提交仍然只报一次单(project, monkeypatch):
    """`channel-reconnect` 会新建通道实例；规格 §5 最后一条要的就是"重连不会顺手补一笔"。"""
    market, days = project
    name = add_live("live", days)
    execution_toml()
    control.set_value("stages.execution", True, "测试：打开执行")
    assert run(days[34], ["--account", name]).exit_code in (0, 1)
    _cli("submit-order", name, "--force", ok=None)

    calls = faults.recorder(monkeypatch, sim_channel.SimChannel, "submit")
    out = _cli("channel-reconnect", name, ok=None).output
    assert not calls, f"重连命令向通道报了 {len(calls)} 笔新单：{out}"
    # 闸门全开时它应当成功并明说没报单；闸门没过时它必须拒绝——两种都不许顺手下单
    assert "没有报出任何新委托" in out or "拒绝重连" in out, out


def test_同一委托号内容变了_通道拒绝复用旧回执(tmp_path, monkeypatch):
    """委托号里带清单指纹：内容变了就是新的一单，绝不拿旧回执糊过去（旧回执对应的是旧的量/价）。

    时钟与"是否交易日"注入成固定的盘中时刻，这条用例只问接口的口径，不随一天里的时间飘移。
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import fake_xtquant as fxq

    from quant.live.channel import OrderRequest, SubmitRefused
    from quant.live.qmt import QmtChannel

    folder = tmp_path / "userdata_mini"
    folder.mkdir()
    trader = fxq.XtQuantTrader(path="fake", session_id=42)
    monkeypatch.setenv("QMT_CONFIRM", "测试确认")  # 确认门在装配阶段就查，必须先把环境变量摆好
    channel = QmtChannel(
        account="1000000365",
        path=str(folder),
        session_id=42,
        confirm_phrase="测试确认",
        trader=trader,
        require_path_exists=True,
        clock=lambda: datetime(2026, 11, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        trading_day=lambda _day: True,
    )
    cid = "live/2026-11-20/001@abcdef12"
    first = channel.submit(OrderRequest(cid, "510300.SH", "buy", 1000, 4.0))
    assert first.ok
    assert trader.order_stock_calls == 1

    again = channel.submit(OrderRequest(cid, "510300.SH", "buy", 1000, 4.0))
    assert again.client_order_id == cid and trader.order_stock_calls == 1, (
        "同内容重复提交报了第二笔"
    )

    with pytest.raises(SubmitRefused) as exc:
        channel.submit(OrderRequest(cid, "510300.SH", "buy", 2000, 4.0))
    assert "内容" in str(exc.value), exc.value
    assert trader.order_stock_calls == 1, "内容冲突却把新单报了出去"


# ---------------------------------------------------------------- 成交导入


def test_同一份成交导入两次_账面只认一份(project, tmp_path):
    market, days = project
    name = add_live("live", days)
    assert run(days[34], ["--account", name]).exit_code in (0, 1)
    export, day = must_export(name, tmp_path)

    first = _cli("fills-import", name, "--file", str(export), "--date", day).output
    assert "已保存" in first, first
    stored = ledger.read_inputs(name, day).fills
    assert stored, "导入没落进当天的输入"

    second = _cli("fills-import", name, "--file", str(export), "--date", day).output
    assert "替换" in second, second
    assert ledger.read_inputs(name, day).fills == stored, "第二次导入把成交变成两笔了"

    assert _cli("run-daily", "--no-fetch", "--date", day, "--account", name).exit_code in (0, 1)
    entry = ledger.read_journal(name)[-1]
    day_fills = (entry["inputs"] or {}).get("fills") or []
    assert day_fills == stored, "记进日志的成交和导入的不是同一份"


def test_已经记过账的那天再导入成交_被拒且原因说清已处理完(project, tmp_path):
    market, days = project
    name = add_live("live", days)
    assert run(days[34], ["--account", name]).exit_code in (0, 1)
    export, day = must_export(name, tmp_path)
    _cli("fills-import", name, "--file", str(export), "--date", day)
    _cli("run-daily", "--no-fetch", "--date", day, "--account", name, ok=None)

    out = _cli("fills-import", name, "--file", str(export), "--date", day, ok=False).output
    assert "已经处理完" in out, out
    assert "格式" not in out, "拒绝原因说成了格式问题"
    # 同一天的其它外部输入也一样不能再改：资金进出走的是同一条拒绝路径
    assert (
        "已经处理完" in _cli("cash-flow", name, "--deposit", "100", "--date", day, ok=False).output
    )


def test_先确认没有成交再导入是允许的_反过来要先discard(project, tmp_path):
    """正向（none→import）随时可以：确认"没有成交"不是终态；
    反向（import→none）会把已经导进来的成交作废，所以必须显式 `--discard`。"""
    market, days = project
    name = add_live("live", days)
    assert run(days[34], ["--account", name]).exit_code in (0, 1)
    export, day = must_export(name, tmp_path)

    _cli("fills-none", name, "--date", day)
    assert ledger.read_inputs(name, day).fills == []
    _cli("fills-import", name, "--file", str(export), "--date", day)
    stored = ledger.read_inputs(name, day).fills
    assert stored, "none 之后导入不进来"

    out = _cli("fills-none", name, "--date", day, ok=False).output
    assert "--discard" in out, out
    assert ledger.read_inputs(name, day).fills == stored, "没给 --discard 就把成交作废了"
    _cli("fills-none", name, "--date", day, "--discard")
    assert ledger.read_inputs(name, day).fills == []


# ---------------------------------------------------------------- 资金与持仓的重复登记


def test_同一天两笔转入金额累加_这是设计如此不许当重复提交修掉(project):
    market, days = project
    name = add_live("live", days)
    assert run(days[34], ["--account", name]).exit_code in (0, 1)
    day = f"{days[35]:%Y-%m-%d}"

    _cli("cash-flow", name, "--deposit", "5000", "--note", "第一笔", "--date", day)
    _cli("cash-flow", name, "--deposit", "3000", "--note", "第二笔", "--date", day)
    inputs = ledger.read_inputs(name, day)
    assert inputs.deposit == pytest.approx(8000.0), inputs.deposit
    assert "第一笔" in inputs.note and "第二笔" in inputs.note, inputs.note


def test_同一天两次持仓修正_不同标的各自登记_同标的以最后一次为准(project, tmp_path):
    """持仓修正给的是"实际份额"这个目标状态，不是增量，所以同标的第二次是覆盖而不是相加。"""
    market, days = project
    name = add_live("live", days)
    assert run(days[34], ["--account", name]).exit_code in (0, 1)
    trade_day = f"{days[35]:%Y-%m-%d}"
    _cli("run-daily", "--no-fetch", "--date", trade_day, "--account", name, ok=None)
    day = f"{days[36]:%Y-%m-%d}"
    book = ledger.load_account(name)
    symbol = next((s for s in SYMBOLS if book.shares(s) > 0), None)
    if symbol is None:
        # 合成行情下这一天正好没买到东西。没有持仓就无从"修正"，但用例不该因此静默 skip
        # （规格 §9.7：不许把没测到的盖起来），那就按真实流程把清单上的委托走完：
        # 导入券商导出的成交，让记账把仓位建起来，再谈修正。
        target, filled_day = broker_export(name, tmp_path)
        assert target is not None, "清单上没有任何可成交的行，无法建仓"
        assert filled_day == trade_day, (filled_day, trade_day)
        assert (
            _cli("fills-import", name, "--file", str(target), "--date", filled_day).exit_code == 0
        ), "导入成交这一步就没过，后面的修正无从谈起"
        assert _cli(
            "run-daily", "--no-fetch", "--date", filled_day, "--account", name
        ).exit_code in (0, 1)
        book = ledger.load_account(name)
        assert book.last_day == filled_day, (
            f"导入成交之后账面还是没走到 {filled_day}，现在停在 {book.last_day}"
        )
        symbol = next((s for s in SYMBOLS if book.shares(s) > 0), None)
        assert symbol is not None, f"成交记进账了却没建出仓位：{book.positions}"

    _cli("position-adjust", name, "-p", f"{symbol}={book.shares(symbol) + 100}",
         "--reason", "测试折算", "--date", day)  # fmt: skip
    first = dict(ledger.read_inputs(name, day).positions)
    assert first, "持仓修正没登记进去"

    other = next(s for s in SYMBOLS if s != symbol)
    _cli("position-adjust", name, "-p", f"{other}=2000", "--reason", "测试第二个标的",
         "--date", day)  # fmt: skip
    merged = ledger.read_inputs(name, day).positions
    assert symbol in merged and other in merged, merged

    _cli("position-adjust", name, "-p", f"{symbol}={book.shares(symbol) + 300}",
         "--reason", "改成 300", "--date", day)  # fmt: skip
    final = ledger.read_inputs(name, day).positions
    assert final[symbol] != first[symbol], "同标的改了实际份额，登记的差额却没变"
    assert final[other] == merged[other], "后一次的修正把别的标的冲掉了"


# ---------------------------------------------------------------- 告警的重复


def test_同一问题反复出现只留一条告警_计数说明它响过几次(project):
    alerts.raise_alert("error", "test", "replay_mismatch/live", "第一次", now="2026-03-02T09:00:00")
    alert, absorbed = alerts.raise_alert(
        "error", "test", "replay_mismatch/live", "第二次", now="2026-03-02T09:30:00"
    )
    assert absorbed, "同一问题第二次响的时候另起了一条"
    assert alert.count == 2, alert.count

    lines = alerts.read_lines()
    # `bump` 行只带 {op, id, at}，没有 key——按 key 过滤会把"重复的那次"漏掉，
    # 于是看起来像是"第二次什么都没写"。断言要对着 id 做。
    new_rows = [line for line in lines if line.get("op") == "new"]
    bump_rows = [line for line in lines if line.get("op") == "bump"]
    assert [line["key"] for line in new_rows] == ["replay_mismatch/live"], new_rows
    assert [line["id"] for line in bump_rows] == [alert.id], bump_rows

    later, absorbed = alerts.raise_alert(
        "error", "test", "replay_mismatch/live", "跨窗之后", now="2026-03-05T09:00:00"
    )
    assert not absorbed, "过了去重窗口还并进老的那条，老问题就再也浮不上来了"

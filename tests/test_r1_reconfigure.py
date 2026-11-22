"""account-reconfigure：--set 的路径与取值、差异说明。"""

from __future__ import annotations

import pytest
from conftest import make_universe
from r1util import SYMBOLS, account, runner

from quant import config as config_module
from quant.ops.cli import app
from quant.paper import ledger

SILENT_NO_OP = [
    # 规格和命令帮助里原样写着的例子：少了一层 fees，费率其实在 costs.fees.fund.commission_min
    "costs.fund.commission_min=0",
    "universe.benchmrk=000300.SH",  # 键名拼错
    "costs.slipage_rate=0.001",  # 键名拼错
]


@pytest.mark.parametrize("item", SILENT_NO_OP)
def test_set_refuses_a_path_nobody_reads(quant_home, item):
    """路径写错时应当报错。实际：悄悄新建了一个没有任何代码读取的键，还回显「已调整」，并写进日志。"""
    market, days = account()
    ledger.advance("acct", days[40], market)
    before = ledger.load_config("acct")
    result = runner.invoke(app, ["account-reconfigure", "acct", "--set", item, "--reason", "x"])
    after = ledger.load_config("acct")
    same_behaviour = (
        after.build_costs() == before.build_costs()
        and after.build_universe().symbols == before.build_universe().symbols
    )
    assert result.exit_code == 1, (
        f"{item} 被接受了（撮合用到的费率和标的池{'完全没变' if same_behaviour else '变了'}）：\n"
        f"{result.output}"
    )
    assert ledger.config_marks("acct") == []


BAD_VALUES = [
    "sim.price_band=abc",  # 字符串
    "sim.price_band=null",
    "sim.price_band=true",
    "sim.price_band=NaN",
    "sim.price_band=-0.5",
    "sim.cash_buffer=5",
    "sim.dividend_lag=-3",
    "sim.dividend_lag=2.5",
    "strategy.lookback=2.5",
    "strategy.top_k=1.5",
    "strategy.min_momentum=abc",
    "costs.slippage_rate=-1",
    "costs.max_participation=0",
    "costs.fees.fund.commission_min=-5",
    "costs.fees.fund.commission_rate=abc",
]


@pytest.mark.parametrize("item", BAD_VALUES)
def test_set_refuses_values_that_cannot_work(quant_home, item):
    """规格：调整前先用新配置构造一遍策略和撮合对象，构造不出来就拒绝，不写日志。

    实际：SimConfig、FeeSchedule 是不做任何检查的数据类，EtfRotation 只查 <1，这些值都能「构造出来」。
    写进日志之后要么账户每天报错停住，要么带着荒唐的参数记账。
    """
    market, days = account()
    ledger.advance("acct", days[40], market)
    result = runner.invoke(app, ["account-reconfigure", "acct", "--set", item, "--reason", "x"])
    consequence = ""
    if ledger.config_marks("acct"):
        try:
            ledger.advance("acct", days[-1], market)
            consequence = "之后照常记账，没有任何报错"
        except Exception as exc:  # noqa: BLE001
            consequence = (
                f"之后推进到 {ledger.load_account('acct').last_day} 就报错停住："
                f"{type(exc).__name__}: {exc}"
            )
    assert result.exit_code == 1 and not ledger.config_marks("acct"), (
        f"{item} 被接受并写进了日志。{consequence}"
    )


@pytest.mark.parametrize("item", ["sim.price_band.x=1", "universe.instruments.0.t0=true"])
def test_set_into_a_non_table_fails_cleanly(quant_home, item):
    """路径穿过一个不是表的值时，应当给出一句话的错误；实际是未捕获的 AttributeError（一屏堆栈）。"""
    market, days = account()
    ledger.advance("acct", days[40], market)
    result = runner.invoke(app, ["account-reconfigure", "acct", "--set", item, "--reason", "x"])
    assert isinstance(result.exception, SystemExit), (
        f"未捕获的异常：{type(result.exception).__name__}: {result.exception}"
    )
    assert result.exit_code == 1


def test_universe_diff_names_only_what_changed(quant_home):
    """加一只证券进标的池，差异说明应当只说加了谁。实际把整张证券表的前后内容各打印一遍。"""
    market, days = account()
    ledger.advance("acct", days[40], market)
    bigger = make_universe(*SYMBOLS, "512000.SH", t0=("518880.SH",))
    mark = ledger.reconfigure(
        "acct", {"universe": config_module.universe_to_dict(bigger)}, "加一只"
    )
    assert any("512000.SH" in line for line in mark["diff"])
    assert not any(SYMBOLS[0] in line for line in mark["diff"]), mark["diff"]


def test_set_is_not_silently_dropped_when_combined_with_use_global(quant_home):
    """--use-global-costs 与 --set costs.xxx 一起用：应当两者都生效（先换成全局的再改），或者报错说不能同用。

    实际：--set 先被处理，随后整段被全局费率覆盖，--set 的值悄悄丢了，命令照样成功。
    """
    import shutil
    from pathlib import Path

    shutil.copytree(Path(__file__).resolve().parents[1] / "config", quant_home / "config")
    market, days = account()
    ledger.advance("acct", days[40], market)
    result = runner.invoke(
        app,
        ["account-reconfigure", "acct", "--use-global-costs",
         "--set", "costs.slippage_rate=0.0077", "--reason", "x"],
    )  # fmt: skip
    stored = ledger.load_config("acct").costs["slippage_rate"]
    assert result.exit_code == 1 or stored == 0.0077, (
        f"命令成功了，但滑点是 {stored}，不是 --set 给的 0.0077：\n{result.output}"
    )


def test_reconfigure_history_can_be_seen_from_the_command_line(quant_home):
    """调整记在日志里，但没有任何命令或日报把它显示出来（ledger.config_marks 在 src 里没有调用方）。

    account-status 应当至少列出历次调整的生效日和内容，否则半年后看净值曲线时无从知道中途换过参数。
    """
    market, days = account()
    ledger.advance("acct", days[40], market)
    ledger.reconfigure(
        "acct", {"strategy": {"lookback": 20, "top_k": 2, "frequency": "weekly"}}, "改成持有两只"
    )
    shown = runner.invoke(app, ["account-status", "acct"])
    assert shown.exit_code == 0
    # 不能拿日期来判断：「处理到 2026-03-02」本来就会打印，与调整无关
    assert "改成持有两只" in shown.output, shown.output

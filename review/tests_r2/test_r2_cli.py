"""命令行：账户调整、参数解析、费率校验。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from qhelpers import make_costs
from typer.testing import CliRunner

from quant import config as config_module
from quant.ops.cli import app
from quant.paper import ledger

runner = CliRunner()


@pytest.fixture
def home(quant_home):
    shutil.copytree(Path(__file__).resolve().parents[2] / "config", quant_home / "config")
    return quant_home


def _create(*args):
    made = runner.invoke(app, ["account-create", *args, "--start", "2026-03-02"])
    assert made.exit_code == 0, made.output


# ------------------------------------------------------------ C1：帮助和规格里的例子现在被拒绝


def test_c1_the_example_in_the_help_text_works(home):
    """account-reconfigure --help 和升级计划第 1 轮规格都写着 `--set costs.fund.commission_min=0`；
    config/costs.toml 的注释也说「确认免五的话把 commission_min 改成 0」，这是用户最可能照着敲的一条命令。
    本轮给 costs_from_dict 加了「不认识的项」校验之后，这条命令被拒绝（仓库的测试把它当成「写错的键」来断言）。
    应当：要么这个写法能用（映射到 costs.fees.fund.…），要么帮助和规格改成 costs.fees.fund.commission_min。
    """
    _create("rot", "--lookback", "20", "--top-k", "2")
    shown = runner.invoke(app, ["account-reconfigure", "--help"]).output
    assert "costs.fund.commission_min=0" in shown  # 帮助里确实这么写
    done = runner.invoke(
        app, ["account-reconfigure", "rot", "--set", "costs.fund.commission_min=0", "--reason", "免五"]
    )
    assert done.exit_code == 0, done.output


# ------------------------------------------------------------ C2：换策略类型


def test_c2_reconfigure_can_switch_the_strategy_type(home):
    """--set 只能加键、改键，不能删键。把 rotation 换成 fixed 时旧的 lookback、top_k 还留在 strategy 里，
    build 以「fixed 策略不认识这些参数」拒绝；反过来 weights 留着，同样被拒绝。
    account-create 的说明写的是「之后用 account-reconfigure 调整」，但策略类型实际上换不了。
    """
    _create("rot", "--lookback", "20", "--top-k", "2")
    to_fixed = runner.invoke(
        app,
        ["account-reconfigure", "rot", "--set", "strategy.type=fixed", "--frequency", "monthly",
         "--set", "strategy.weights.510300.SH=0.6", "--reason", "换成固定权重"],
    )  # fmt: skip
    assert to_fixed.exit_code == 0, to_fixed.output
    assert ledger.load_config("rot").build_strategy().kind == "fixed"

    _create("perm", "--strategy", "fixed", "-P", "weights.510300.SH=0.6")
    to_rotation = runner.invoke(
        app,
        ["account-reconfigure", "perm", "--set", "strategy.type=rotation", "--lookback", "20",
         "--top-k", "2", "--reason", "换成轮动"],
    )  # fmt: skip
    assert to_rotation.exit_code == 0, to_rotation.output


# ------------------------------------------------------------ C3：费率的范围


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("fees", "fund", "commission_rate"), 2.5),  # 把「万 2.5」敲成 2.5：每笔收成交额的 250%
        (("fees", "fund", "commission_rate"), 0.25),
        (("fees", "stock", "stamp_duty_rate"), 0.5),
        (("fees", "fund", "commission_min"), float("nan")),  # --set …=NaN，json.loads 认
    ],
)
def test_c3_costs_from_dict_applies_the_same_ranges_as_load_costs(path, value):
    """load_costs 要求三个费率都在 0 到 0.01 之间；costs_from_dict（账户配置、account-reconfigure 走这里）
    新加的校验只查「不小于 0」。提交说明写的是「越界的数值不再悄悄留在配置里」。
    """
    data = config_module.costs_to_dict(make_costs())
    data[path[0]][path[1]][path[2]] = value
    with pytest.raises(config_module.ConfigError):
        config_module.costs_from_dict(data)


# ------------------------------------------------------------ C4：-P 与专用选项不一致


def test_c4_rotation_parameters_given_with_dash_p_are_enough(home):
    """--lookback/--top-k 与 -P lookback=…/-P top_k=… 写进配置的是同一个键，但必填检查只认前一种。"""
    made = runner.invoke(
        app,
        ["account-create", "viaP", "-P", "lookback=[20,60]", "-P", "top_k=2", "--start", "2026-03-02"],
    )
    assert made.exit_code == 0, made.output


def test_c6_the_frequency_in_effect_is_written_into_the_account(home):
    """升级前 account-create 总是把 frequency 写进 account.json（默认 weekly）。
    现在不写 --frequency 时配置里没有这个键，运行时取类的默认值（rotation 是 weekly，fixed 是 monthly）；
    日后默认值一变，已有账户的行为和重放跟着变。
    """
    _create("rot", "--lookback", "20", "--top-k", "2")
    assert ledger.load_config("rot").strategy.get("frequency") == "weekly"
    _create("perm", "--strategy", "fixed", "-P", "weights.510300.SH=0.6")
    assert ledger.load_config("perm").strategy.get("frequency") == "monthly"


def test_c5_bad_numbers_typed_on_the_command_line_do_not_create_an_account(home):
    for bad in ("hold_rank=2.5", "trend_ma=60.5", "min_momentum=NaN"):
        made = runner.invoke(
            app,
            ["account-create", "bad", "--lookback", "20", "--top-k", "2", "-P", bad,
             "--start", "2026-03-02"],
        )  # fmt: skip
        assert made.exit_code == 1 and "bad" not in ledger.list_accounts(), (bad, made.output)

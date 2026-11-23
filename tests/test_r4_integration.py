"""第 4 轮的集成验收：新加的落盘、报告、登记、命令行为能不能互相咬上。

对的是 `docs/升级计划_第4轮规格.md` 的完成标准：
- 标准 4：同一份输入必须给同一串数字；`study` 报告里那一节能由 `quant inference` 单独复现；
  缺数据时写「数据不足」，不是省掉这一节、也不是给 0。
- 标准 5：前向跟踪判据看了结果也不能静默改；起算日随判据变化作废。
- 标准 6：结束日期落进封存期的推断调用被拒绝，除非显式解除并写明理由（写进试验日志）。
- 标准 7：配置读不到就停下，并说清缺哪一项，没有口头兜底。

统计数值本身在 `tests/test_r4_inference.py`（对算例），常见错法在 `tests/test_r4_guards.py`，这里只管接口与流程。
"""

from __future__ import annotations

import dataclasses
import json
import math
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from conftest import make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant import paths
from quant.ops.cli import app
from quant.research import forward as fw
from quant.research import grid_store as gs
from quant.research import inference as inf
from quant.research import inference_report as ir
from quant.research import protocol as rp
from quant.research import study

runner = CliRunner()
REAL_CONFIG = Path(__file__).resolve().parents[1] / "config"
Q = math.sqrt(244.0)

# 库层跑一遍用的设定：小一点，测试要跑得动；报告里的公式与默认值完全一致
FAST = {"pbo_splits": [8], "walk_W": 336, "walk_H": 56, "bootstrap_B": 200, "seed": 20261122}


@pytest.fixture
def home(quant_home):
    """临时工程：正式配置、research 目录，外加一份覆盖 2014~2026 的交易日历。"""
    from quant.data import calendar

    shutil.copytree(REAL_CONFIG, quant_home / "config")
    (quant_home / "research").mkdir(parents=True, exist_ok=True)
    days = pd.bdate_range("2014-01-01", "2026-12-31")
    target = calendar.calendar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(target, index=False)
    calendar._load.cache_clear()
    return quant_home


def make_matrix(n_days=600, N=4, seed=3, end="2018-12-31"):
    """一张 T×N 的收益矩阵：列名就是规范化之后的参数字，日期完全对齐。"""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end=end, periods=n_days)
    cols = {}
    for i in range(N):
        key = gs.key_of({"lookback": 10 + 10 * i, "top_k": 1 + i, "frequency": "weekly"})
        cols[key] = pd.Series(rng.normal(0.0002 * (i + 1), 0.008 + 0.004 * i, n_days), index=days)
    return pd.DataFrame(cols)


# ------------------------------------------------------------------ 标准 1/2：网格落盘


def test_grid_save_load_round_trip_keeps_the_params(home):
    matrix = make_matrix()
    params = {name: gs.params_of(name) for name in matrix.columns}
    path = gs.save(
        "design",
        matrix.to_dict("series"),
        params=params,
        span=("2017-01-02", "2018-12-31"),
        note="测试",
    )
    assert path == home / "research" / "grid_returns_design.parquet"
    assert gs.list_grids() == ["design"]
    back = gs.load("design")
    assert list(back.index) == list(matrix.index) and list(back.columns) == list(matrix.columns)
    assert np.allclose(back.to_numpy(float), matrix.to_numpy(float))
    meta = gs.read_meta(path)
    assert (meta["T"], meta["N"]) == matrix.shape
    assert meta["start"] == f"{matrix.index.min():%Y-%m-%d}"
    assert meta["end"] == f"{matrix.index.max():%Y-%m-%d}"
    assert meta["span"] == ["2017-01-02", "2018-12-31"] and meta["note"] == "测试"
    assert meta["columns"][matrix.columns[0]] == params[matrix.columns[0]]
    assert gs.load(path).shape == matrix.shape  # 按路径读与按标签读一样
    assert gs.trials_with_returns("design") == matrix.shape[1]


def test_grid_save_refuses_columns_that_do_not_share_the_calendar(home):
    """U3 §9 的坑：把「那天没数据」写成 0 会低估波动、抬高夏普，而且从矩阵里看不出来。

    所以缺一天就停下，并且**不落盘**——不能留下一个看起来成功、其实少一列的文件。
    """
    matrix = make_matrix()
    hole = matrix.copy()
    hole.iloc[-1, 0] = np.nan
    with pytest.raises(gs.GridError, match="空格子"):
        gs.save("bad", hole.to_dict("series"))
    short = {name: (s.iloc[:-1] if i == 0 else s) for i, (name, s) in enumerate(matrix.items())}
    with pytest.raises(gs.GridError, match="日期与其他列不一致"):
        gs.save("bad", short)
    assert gs.list_grids() == []
    assert not (home / "research" / "grid_returns_bad.parquet").exists()
    assert not (home / "research" / "grid_returns_bad.meta.json").exists()


def test_grid_save_refuses_a_non_date_index_and_an_empty_grid(home):
    matrix = make_matrix()
    plain = {name: pd.Series(s.to_numpy(), index=range(len(s))) for name, s in matrix.items()}
    with pytest.raises(gs.GridError, match="索引不是日期"):
        gs.save("bad", plain)
    with pytest.raises(gs.GridError, match="没有列"):
        gs.save("bad", {})


def test_load_checks_the_file_against_its_metadata(home):
    matrix = make_matrix()
    gs.save("design", matrix.to_dict("series"))
    meta = gs.meta_path("design")
    payload = json.loads(meta.read_text(encoding="utf-8"))
    payload["T"] = 5
    meta.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(gs.GridError, match="元数据不符"):
        gs.load("design")
    with pytest.raises(gs.GridError, match="找不到网格收益文件"):
        gs.load("没有这个标签")


def test_daily_returns_drops_the_anchor_row(home):
    r = make_matrix().iloc[:, 0]
    nav = (1.0 + r).cumprod()
    back = gs.daily_returns(nav)
    assert len(back) == len(nav) - 1 and list(back.index) == list(nav.index[1:])
    assert np.allclose(back.to_numpy(float), r.to_numpy(float)[1:], rtol=1e-12)
    hole = nav.copy()
    hole.iloc[3] = np.nan
    with pytest.raises(gs.GridError, match="算不出收益"):
        gs.daily_returns(hole)


def test_match_hits_one_column_or_refuses(home):
    names = list(make_matrix().columns)
    hit = gs.match(names, "lookback=20/top_k=2")
    assert hit == "frequency=weekly/lookback=20/top_k=2"
    assert gs.match(names, {"lookback": 20, "top_k": 2}) == hit
    assert gs.match(names, "lookback=20,top_k=2") == hit  # 逗号写法与斜杠等价
    assert gs.params_of(hit) == {"frequency": "weekly", "lookback": 20, "top_k": 2}
    with pytest.raises(KeyError, match="没有"):
        gs.match(names, "lookback=99/top_k=2")
    with pytest.raises(KeyError, match="同时对上"):
        gs.match(names, "frequency=weekly")
    with pytest.raises(ValueError, match="键=值"):
        gs.parse_key("lookback")
    with pytest.raises(ValueError, match="没有解析到任何参数"):
        gs.parse_key("")


def test_key_of_ignores_the_order_it_was_written_in():
    assert gs.key_of({"top_k": 2, "lookback": 30}) == gs.key_of({"lookback": 30, "top_k": 2})
    assert gs.key_of({"lookback": 30, "top_k": 2}) == "lookback=30/top_k=2"
    assert gs.key_of({"symbols": ["510300.SH", "159915.SZ"]}) == "symbols=510300.SH,159915.SZ"
    assert gs.params_of(gs.key_of({"symbols": ["a", "b"]}))["symbols"] == ["a", "b"]


# -------------------------------------------------------------- 标准 4：报告不自己算数


def test_analyse_is_deterministic_and_reuses_the_same_functions(home):
    matrix = make_matrix()
    chosen = matrix.columns[0]
    bench = pd.Series(
        np.random.default_rng(1).normal(0.0001, 0.006, len(matrix)), index=matrix.index
    )
    one = json.loads(ir.to_json(ir.analyse(matrix, chosen=chosen, bench=bench, **FAST)))
    two = json.loads(ir.to_json(ir.analyse(matrix, chosen=chosen, bench=bench, **FAST)))
    assert one == two  # 同输入同数字，报告里的数才能被引用

    raw = ir.analyse(matrix, chosen=chosen, bench=bench, **FAST)
    blocks = {b.key: b for b in raw["blocks"]}
    assert set(blocks) == {"single", "trials", "pbo", "bootstrap", "walk_forward", "rc"}
    assert raw["summary"]["usable"] == 6, [b.rows for b in blocks.values() if not b.usable]

    # 每一项数字都必须等于直接调 inference 的结果：报告里没有第二份公式
    col = matrix[chosen]
    mom = inf.moments(col)
    assert blocks["single"].raw["T"] == mom["T"] == len(matrix)
    assert blocks["single"].raw["psr"]["vs_zero"] == pytest.approx(
        inf.psr(mom["SR"], mom["T"], mom["skew"], mom["kurt"], 0.0), rel=1e-12
    )
    assert blocks["single"].raw["min_trl"] == pytest.approx(
        inf.min_trl(mom["SR"], mom["skew"], mom["kurt"], 0.0), rel=1e-12
    )
    assert blocks["single"].raw["se"]["mertens"] == pytest.approx(
        inf.sharpe_se(col)["mertens"], rel=1e-12
    )
    row_labels = [name for name, _ in blocks["single"].rows]
    for wanted in (
        "每期夏普 / 年化夏普",
        "PSR：真夏普 > 0 的概率",
        "MinTRL：要让 PSR 达到 95% 需要的交易日数",
    ):
        assert wanted in row_labels

    # 没有传试验总数时，报告只用矩阵列数，并把「只数到留下的记录」写进限制里
    assert blocks["trials"].raw["dsr_grid"]["n_trials"] == matrix.shape[1]
    assert "脑子里试过没记下来的那些数不进去" in blocks["trials"].limits
    assert "dsr_all_trials" not in blocks["trials"].raw
    # 传一个更大的 N，才多出一行对照，并且两个 N 都进 raw
    wide = ir.analyse(matrix, chosen=chosen, n_trials_total=100, **FAST)
    trials_block = next(b for b in wide["blocks"] if b.key == "trials")
    assert trials_block.raw["dsr_all_trials"]["n_trials"] == 100
    assert trials_block.raw["dsr_grid"]["n_trials"] == matrix.shape[1]
    assert any("试验日志里的全部 100 次" in name for name, _ in trials_block.rows)


def test_missing_inputs_say_数据不足_instead_of_disappearing_or_zero(home):
    """完成标准 4：缺数据时那一节写「数据不足」，不是不给这一节、也不是给 0。"""
    matrix = make_matrix()
    got = ir.analyse(matrix, chosen=None, bench=None, **FAST)
    blocks = {b.key: b for b in got["blocks"]}
    assert set(blocks) == {"single", "trials", "pbo", "bootstrap", "walk_forward", "rc"}
    assert not blocks["single"].usable and not blocks["rc"].usable
    assert "没有指定选定配置" in blocks["single"].rows[0][1]
    assert "没有给出基准收益序列" in blocks["rc"].rows[0][1]
    assert blocks["trials"].usable and blocks["pbo"].usable

    payload = json.loads(ir.to_json(got))
    by_key = {b["key"]: b for b in payload["blocks"]}
    assert set(by_key) == set(blocks)
    assert by_key["single"]["status"] == by_key["rc"]["status"] == "insufficient"
    assert by_key["pbo"]["status"] == "ok"
    assert by_key["single"]["rows"][0][0] == "数据不足"  # 给人看的状态写在行里
    html = ir.render_html(got)
    assert html.count("数据不足") >= 2 and "None" not in html and "nan" not in html.lower()
    markdown = ir.render_markdown(got)
    assert markdown.count("数据不足") >= 2 and "| 指标 | 数值 |" in markdown

    with pytest.raises(inf.NotEnoughData, match="至少需要 2 个配置"):
        ir.analyse(matrix.iloc[:, :1], chosen=matrix.columns[0], **FAST)
    with pytest.raises(KeyError, match="不在这张矩阵里"):
        ir.analyse(matrix, chosen="lookback=999", **FAST)


def test_short_matrix_degrades_with_the_real_reason(home):
    matrix = make_matrix(n_days=200)
    got = ir.analyse(matrix, chosen=matrix.columns[0], bench=matrix.iloc[:, 1], **FAST)
    blocks = {b.key: b for b in got["blocks"]}
    assert blocks["walk_forward"].status == "insufficient"
    assert "训练窗 336 + 测试窗 56 放不下，样本只有 200 天" in blocks["walk_forward"].rows[0][1]
    assert blocks["single"].usable and blocks["trials"].usable
    # 状态码是英文、给人看的标签在 rows[0][0]
    assert blocks["walk_forward"].rows[0][0] == "数据不足"
    assert json.loads(ir.to_json(got))["summary"]["insufficient"] == ["walk_forward"]


def test_pbo_with_an_absurd_split_count_is_refused_before_it_runs(home):
    """CSCV 的切法数量按 2^S 涨：S=16 是一万三千种，S=20 十七万八，S=32 六亿。

    不挡的话表现为「跑到一半机器没内存」，人得去猜是哪来的。库里、报告里、配置文件三处
    都要在动手之前拒绝，并且说清上限是多少、为什么不该靠加切法来提高精度。
    """
    assert inf.pbo_combo_count(16) == 12_870
    assert inf.max_pbo_S() == 18 and inf.pbo_combo_count(18) <= inf.MAX_PBO_COMBOS
    with pytest.raises(ValueError, match="偶数"):
        inf.pbo_combo_count(7)

    matrix = make_matrix(n_days=200)
    with pytest.raises(ValueError, match="超过上限"):
        inf.pbo_cscv(matrix.to_numpy(float), S=20)
    got = ir.analyse(matrix, chosen=matrix.columns[0], **{**FAST, "pbo_splits": [20]})
    block = next(b for b in got["blocks"] if b.key == "pbo")
    assert block.status == "insufficient" and "超过上限" in block.rows[0][1]
    assert "数据不足" in ir.render_markdown(got)  # 报告里明写，不是省掉这一节

    # 数据不够切是另一种原因，也不能拿 0 顶
    with pytest.raises(inf.NotEnoughData, match="每块不到 2 天"):
        inf.pbo_cscv(matrix.to_numpy(float)[:60], S=40)

    # 配置文件里写贵了的 S，读规程时就要拒绝，不等跑推断才发现
    target = home / "config" / "research.toml"
    text = target.read_text(encoding="utf-8")
    assert "pbo_S = [8, 12, 16]" in text
    target.write_text(patch_field(text, "inference", "pbo_S", [8, 32]), encoding="utf-8")
    with pytest.raises(ValueError, match="太贵"):
        rp.load_protocol(target)


def test_unavailable_helper_still_gives_a_section(home):
    got = ir.unavailable("config/research.toml 里没有 [inference] 段", grid_label="design")
    assert len(got["blocks"]) == 1
    assert got["blocks"][0].status == "insufficient" and not got["blocks"][0].usable
    assert "没有 [inference] 段" in got["blocks"][0].rows[0][1]
    payload = json.loads(ir.to_json(got))
    assert payload["input"]["grid_label"] == "design"
    assert payload["summary"]["usable"] == 0 and payload["summary"]["insufficient"] == ["setup"]
    assert payload["blocks"][0]["status"] == "insufficient"
    assert payload["blocks"][0]["rows"][0][0] == "数据不足"  # 渲染时换成中文状态
    assert "数据不足" in ir.render_markdown(got) and "数据不足" in ir.render_html(got)


# --------------------------------------------------------------------- 标准 7：配置


def test_the_committed_config_is_the_numbers_we_planned(home):
    settings = rp.load_protocol().inference
    assert settings.benchmark == "equal_weight_frictionless"
    assert settings.pbo_S == (8, 12, 16) and settings.walk_W == 732 and settings.walk_H == 244
    assert settings.bootstrap_B == 2000 and settings.seed == 20261122
    reg = rp.load_protocol().forward
    assert reg is not None and reg.account == "paper1" and reg.H == 244
    # 登记的 mu/sigma 必须是日量纲，否则前向跟踪永远不会告警
    assert 0 < abs(reg.mu) < 0.01 and 0 < reg.sigma < 0.1
    assert reg.k == 5 and reg.n_min == 20 and reg.z == pytest.approx(2.32635)
    assert reg.replay_divergence_log > 0 and reg.action


def test_an_unknown_benchmark_name_is_refused_not_replaced(home):
    """基准名字写错时不能悄悄换成另一个基准：那份报告的 RC 就在回答另一个问题。"""
    settings = rp.load_protocol().inference
    assert settings.benchmark in settings.BENCHMARKS
    broken = dataclasses.replace(settings, benchmark="buy_and_hold")
    with pytest.raises(ValueError, match="程序只实现了"):
        broken.benchmark_returns(None, None, pd.Timestamp("2017-01-02"), pd.Timestamp("2018-12-31"))
    universe = make_universe("510300.SH", "159915.SZ", t0=("159915.SZ",))
    days = pd.bdate_range("2017-06-01", "2018-12-31")
    bars = {}
    for i, symbol in enumerate(universe.symbols):
        close = np.round(
            2.0 * np.exp(np.cumsum(np.random.default_rng(9 + i).normal(0.0006, 0.011, len(days)))),
            3,
        )
        bars[symbol] = pd.DataFrame(
            {
                "open": close,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "volume": 1e9,
            },
            index=days,
        )
    market = make_market(bars, {}, days)
    bench = settings.benchmark_returns(market, universe, days[60], days[-1])
    simple = pd.DataFrame({s: bars[s]["close"].pct_change() for s in universe.symbols})
    expect = simple[(simple.index >= days[60]) & (simple.index <= days[-1])].mean(axis=1)
    assert isinstance(bench, pd.Series) and len(bench) == len(expect) == len(days) - 60
    assert list(bench.index) == list(expect.index) and bench.index.min() == days[60]
    assert bench.to_numpy(float) == pytest.approx(expect.to_numpy(float), rel=1e-9)
    assert not np.allclose(bench.to_numpy(float), simple[universe.symbols[0]].to_numpy(float)[60:])


def patch_field(text: str, section: str, field: str, value) -> str:
    """把指定小节里 `field = ...` 那一行的值换掉（小节外的同名字段不动），保留行尾注释。"""
    lines, inside, hits = text.splitlines(keepends=True), False, 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped == f"[{section}]"
            continue
        if inside and stripped.startswith(f"{field} ="):
            head, _, tail = line.rstrip("\n").partition("=")
            comment = f" # {tail.split('#', 1)[1].strip()}" if "#" in tail else ""
            lines[i] = f"{head}= {json.dumps(value)}{comment}\n"
            hits += 1
    assert hits == 1, f"{section} 里的 {field} 找到 {hits} 行，测试前提不成立"
    return "".join(lines)


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        ("pbo_S", [9], "偶数"),
        ("bootstrap_B", 100, "太小"),
        ("walk_W", 0, "至少是 1"),
        ("walk_H", 0, "至少是 1"),
        ("benchmark", "buy_and_hold", "程序只实现了"),
    ],
)
def test_inference_settings_refuse_silly_values(home, field, value, why):
    text = (REAL_CONFIG / "research.toml").read_text(encoding="utf-8")
    written = Path(home) / f"bad_{field}.toml"
    written.write_text(patch_field(text, "inference", field, value), encoding="utf-8")
    if field == "benchmark":
        # 读配置时不校验名字（写了也算通过），用到基准时才拒绝：拒绝点在 benchmark_returns
        settings = rp.load_protocol(written).inference
        with pytest.raises(ValueError, match=why):
            settings.benchmark_returns(
                None, None, pd.Timestamp("2017-01-02"), pd.Timestamp("2018-12-31")
            )
        return
    with pytest.raises(ValueError, match=why):
        rp.load_protocol(written)


def test_pbo_S_must_be_even_and_at_least_four(home):
    """9 是奇数、2 段切不出「对半」——两条都在读配置时拒绝，不等跑到 CSCV 才发现。"""
    text = (REAL_CONFIG / "research.toml").read_text(encoding="utf-8")
    for value, why in (([9], "偶数"), ([8, 2], "不少于 4"), ([], "不少于 4")):
        written = Path(home) / f"bad_pbo_{len(value)}.toml"
        written.write_text(patch_field(text, "inference", "pbo_S", value), encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            rp.load_protocol(written)


def drop_field(text: str, section: str, field: str) -> str:
    """从指定小节里删掉 `field = ...` 那一行（其他小节、其他行不动）。"""
    out, inside, dropped = [], False, 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped == f"[{section}]"
        if inside and stripped.startswith(f"{field} ="):
            dropped += 1
            continue
        out.append(line)
    assert dropped == 1, f"{section} 里的 {field} 找到 {dropped} 行，测试前提不成立"
    return "".join(out)


def test_protocol_errors_name_the_missing_field(home):
    """标准 7：没有口头兜底，读不到就停下，并且要说清缺哪一项。"""
    text = (REAL_CONFIG / "research.toml").read_text(encoding="utf-8")

    def write(name: str, payload: str) -> Path:
        out = Path(home) / f"{name}.toml"
        out.write_text(payload, encoding="utf-8")
        return out

    with pytest.raises(ValueError, match=r"\[inference\] 缺字段：.*walk_W"):
        rp.load_protocol(write("no_walk", drop_field(text, "inference", "walk_W")))
    with pytest.raises(ValueError, match=r"\[forward_tracking\] 缺字段：.*registered_at"):
        rp.load_protocol(write("no_reg", drop_field(text, "forward_tracking", "registered_at")))
    # 缺两项时要把两项都列出来，而不是报第一个就停
    with pytest.raises(ValueError, match="walk_H"):
        rp.load_protocol(
            write("two", drop_field(drop_field(text, "inference", "walk_W"), "inference", "walk_H"))
        )

    stripped = rp.load_protocol(
        write(
            "no_sections",
            text.split(
                "# ---------------------------------------------------------------- 统计推断"
            )[0],
        )
    )
    assert stripped.inference is None and stripped.forward is None  # 整段缺失是合法状态

    with pytest.raises(ValueError, match="不可能是"):
        rp.load_protocol(write("annual_mu", text.replace("mu = 0.000572", "mu = 0.15")))
    with pytest.raises(ValueError, match="不可能是"):
        rp.load_protocol(write("annual_sigma", text.replace("sigma = 0.012552", "sigma = 0.1961")))
    with pytest.raises(ValueError, match="不一致"):
        rp.load_protocol(write("bad_h", text.replace("H = 244", "H = 252")))


# ---------------------------------------------------------------- 标准 5：前向跟踪

BASE_REG = dict(
    registered_at="2026-11-22",
    account="paper1",
    mu=0.000572,
    sigma=0.012552,
    z=2.32635,
    k=5,
    n_min=20,
    H=244,
    replay_divergence_log=0.004988,
    action="查",
)


def test_forward_registration_checks_its_own_fields():
    """H 与回测的每年交易日数不同口径时，年化就是错的；其余几项同理，直接拒绝。"""
    with pytest.raises(ValueError, match="不一致"):
        rp.ForwardTracking(**{**BASE_REG, "H": 252}).check()
    assert rp.ForwardTracking(**BASE_REG).check() is None
    for bad in (
        {"sigma": 0.0},
        {"z": 0.0},
        {"k": 0},
        {"n_min": 0},
        {"replay_divergence_log": 0.0},
        {"mu": 0.15},
        {"sigma": 0.1961},
    ):
        with pytest.raises(ValueError):
            rp.ForwardTracking(**{**BASE_REG, **bad}).check()
    # 判据指纹只含判据本身：换账户、换说法不算换了检验
    assert rp.ForwardTracking(**{**BASE_REG, "account": "paper2"}).signature() == (
        rp.ForwardTracking(**BASE_REG).signature()
    )
    assert rp.ForwardTracking(**{**BASE_REG, "k": 6}).signature() != (
        rp.ForwardTracking(**BASE_REG).signature()
    )


def test_annualized_numbers_are_refused_not_silently_computed():
    """R3a 评审要求补的断言：`mu` 传年化值时报错，而不是静默通过。

    年化 μ=15%、σ=20% 直接代进日频式子，第 20 天的下界是 μn − zσ√n = +2.8（要求累计涨 2.8 倍），
    任何真实回撤都不会越界——判据看起来在跑，其实永久沉默。
    """
    days = np.zeros(60)
    with pytest.raises(ValueError, match="日均对数收益"):
        inf.forward_tracking(days, 0.15, 0.02, 2.32635, 5, 20)
    with pytest.raises(ValueError, match="日波动"):
        inf.forward_tracking(days, 0.0004, 0.20, 2.32635, 5, 20)
    # 换算对了才跑得起来：mu = ln(1+R)/244，sigma = V/√244
    mu, sigma = math.log(1.15) / 244.0, 0.20 / Q
    got = inf.forward_tracking(days, mu, sigma, 2.32635, 5, 20)
    assert got["lower"][19] == pytest.approx(mu * 20 - 2.32635 * sigma * math.sqrt(20))
    assert got["lower"][19] < 0 == got["cum"][19] and got["first_alert_day"] is None
    assert 0.15 * 20 - 2.32635 * 0.02 * math.sqrt(20) > 2.5  # 年化写法：下界早就跑到正数区
    with pytest.raises(ValueError, match="不可能是"):
        rp.ForwardTracking(
            "2026-11-21", "paper1", 0.15, 0.0125, 2.32635, 5, 20, 244, 0.005, "查"
        ).check()
    with pytest.raises(ValueError, match="不可能是"):
        rp.ForwardTracking(
            "2026-11-21", "paper1", 0.0004, 0.20, 2.32635, 5, 20, 244, 0.005, "查"
        ).check()


def test_set_registration_needs_a_written_reason(tmp_path):
    target = tmp_path / "research.toml"
    target.write_text(
        '[forward_tracking]\nregistered_at = "2026-11-21"\nmu = 0.000572 # 日均对数收益，来源：设计期\n'
        "sigma = 0.012552\nz = 2.32635\nk = 5 # 连续 k 天越界才告警\nn_min = 20\nH = 244\n"
        'replay_divergence_log = 0.004988\naction = "暂停"\n',
        encoding="utf-8",
    )
    import tomllib

    before = target.read_text(encoding="utf-8")
    with pytest.raises(fw.RegistrationLocked, match="理由"):
        fw.set_registration("k", 8, "   ", config_path=target)
    assert target.read_text(encoding="utf-8") == before  # 被拒绝时一个字都不改

    msg = fw.set_registration(
        "k",
        8,
        "设计期里 5 天误报两次",
        config_path=target,
        seen_before="已看到 11 月 20 日为止的回撤",
    )
    text = target.read_text(encoding="utf-8")
    assert "5 → 8" in msg and "重新起算" in msg
    assert tomllib.loads(text)["forward_tracking"]["k"] == 8
    assert tomllib.loads(before)["forward_tracking"]["k"] == 5
    assert text.count("k = 8") == 1 and "# 连续 k 天越界才告警" in text  # 行尾注释还在
    assert "# 日均对数收益，来源：设计期" in text and "mu = 0.000572" in text  # 没动的行原样
    assert text.count("[[forward_tracking.revision]]") == 1
    assert "设计期里 5 天误报两次" in text and "11 月 20 日" in text

    again = fw.set_registration("k", 8, "再写一次", config_path=target)
    assert "本来就是 8" in again
    assert target.read_text(encoding="utf-8").count("[[forward_tracking.revision]]") == 1

    with pytest.raises(ValueError, match="不是判据字段"):
        fw.set_registration("account", "paper2", "想换账户", config_path=target)


def test_set_registration_refuses_an_ambiguous_line(tmp_path):
    """同一个小节里出现两次同一个键时不敢自动改：改错一行等于改了另一件事。

    TOML 自己先拒绝重复键，所以 `_replace_number` 里「出现了 2 次」那道防线平时到不了；
    这里两层都钉住：读配置时被 tomllib 挡下、字符串替换层自己也能挡下。
    """
    target = tmp_path / "research.toml"
    target.write_text(
        '[forward_tracking]\nregistered_at = "2026-11-21"\nk = 5\nk = 6\n', encoding="utf-8"
    )
    before = target.read_text(encoding="utf-8")
    with pytest.raises(ValueError):  # tomllib 的重复键错误，同样是「拒绝」
        fw.set_registration("k", 7, "重复行", config_path=target)
    assert target.read_text(encoding="utf-8") == before  # 一个字都不改
    with pytest.raises(ValueError, match="不敢自动改"):
        fw._replace_number(before, "k", 7)

    missing = tmp_path / "missing.toml"
    missing.write_text(
        '[forward_tracking]\nregistered_at = "2026-11-21"\nk = 5\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="找不到"):
        fw.set_registration("z", 1.0, "配置里没有这一项", config_path=missing)
    other = tmp_path / "other.toml"
    other.write_text('[periods]\ndesign = ["2014-01-02", "2019-12-31"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="找不到"):
        fw.set_registration("z", 1.0, "整段都没有", config_path=other)


def test_sync_state_resets_the_clock_only_when_the_criterion_changes(home):
    reg = rp.load_protocol().forward
    assert reg is not None
    path = home / "research" / "forward_tracking.json"
    assert fw.read_state(path) == {}
    first = fw.sync_state(reg, today=pd.Timestamp("2026-11-20").date(), path=path)
    assert first["start_day"] == "2026-11-20" and first["previous_signature"] is None
    assert first["reset_reason"] == "首次生效" and first["account"] == reg.account
    same = fw.sync_state(reg, today=pd.Timestamp("2026-11-25").date(), path=path)
    assert same["start_day"] == "2026-11-20"  # 判据没变，天数继续累计
    changed = dataclasses.replace(reg, k=8)
    moved = fw.sync_state(changed, today=pd.Timestamp("2026-11-26").date(), path=path)
    assert moved["start_day"] == "2026-11-26" and moved["previous_signature"] == reg.signature()
    assert moved["reset_reason"].startswith("判据与状态文件不一致")
    # action 不在判据指纹里，改它不该作废累计天数
    kept = fw.sync_state(
        dataclasses.replace(changed, action="换个说法"),
        today=pd.Timestamp("2026-11-27").date(),
        path=path,
    )
    assert kept["start_day"] == "2026-11-26"
    assert fw.sync_state(None, path=path) == {}


def test_tracking_status_unregistered_says_so(home):
    nav = pd.Series(
        [1.0, 1.01, 0.9], index=pd.to_datetime(["2026-11-20", "2026-11-23", "2026-11-24"])
    )
    got = fw.tracking_status(nav, None)
    assert got["registered"] is False and "未登记，不做跟踪" in got["message"]


def test_tracking_status_counts_streaks_from_the_registration_day(home):
    reg = rp.load_protocol().forward
    days = pd.bdate_range("2026-11-20", periods=30)
    state = fw.sync_state(reg, today=days[0].date(), path=home / "research" / "fwd.json")
    assert state["start_day"] == "2026-11-20"
    flat = pd.Series(1.0, index=days)
    ok = fw.tracking_status(flat, reg, start_day="2026-11-20", state=state)
    assert ok["registered"] and ok["start_day"] == "2026-11-20"
    assert ok["n"] == 29  # 起算日算第 0 天，之后 29 个交易日才是 n
    assert ok["cum_log_return"] == pytest.approx(0.0)
    assert ok["streak"] == 0 and ok["today_breach"] is False
    assert ok["days_to_alert"] == reg.k and ok["first_alert_day"] is None
    assert "在登记区间内" in ok["headline"]
    assert ok["judged"] == {n: getattr(reg, n) for n in ("mu", "sigma", "z", "k", "n_min", "H")}

    crash = flat.copy()
    crash.iloc[1:] = 0.80  # 起算日之后第一个交易日跌 20%，之后横盘：一直待在下界下方
    bad = fw.tracking_status(crash, reg, start_day="2026-11-20", state=state)
    assert bad["cum_log_return"] == pytest.approx(math.log(0.80))
    # streak 从第一个被跟踪的交易日数起（29 天全在界外）；breach_days 只数过了 n_min 的那些天，
    # 因为第 20 天之前判不了，「越界天数」是判定意义上的计数——两者定义不同，别当同一个数读。
    assert bad["today_breach"] is True and bad["streak"] == 29
    assert bad["breach_days"] == 29 - reg.n_min + 1
    # 第 20 天才够 n_min，所以首次告警落在第 20 个被跟踪的交易日
    assert bad["first_alert_day"] == f"{days[reg.n_min]:%Y-%m-%d}" == "2026-12-18"
    assert bad["days_to_alert"] is None and bad["insufficient"] is False
    assert "触发了告警" in bad["headline"] and bad["action"] == reg.action
    assert bad["alert_days"][0] == bad["first_alert_day"]
    assert bad["first_breach_day"] == bad["first_alert_day"]  # 同样是只数已判定的天

    early = fw.tracking_status(crash.iloc[:12], reg, start_day="2026-11-20", state=state)
    assert early["n"] == 11 and early["insufficient"] is True
    assert "样本不足" in early["headline"] and early["first_alert_day"] is None
    few = fw.tracking_status(flat.iloc[:2], reg, start_day="2026-11-20", state=state)
    assert few["n"] == 1 and few["insufficient"] is True and "不到 3 天" in few["message"]
    assert few["headline"] == few["message"]  # 只有 message 的话，日报读 headline 会 KeyError
    assert few["streak"] == 0 and few["today_breach"] is False  # 键给全，读哪个都不炸
    none = fw.tracking_status(flat.iloc[:1], reg, start_day="2026-11-20", state=state)
    assert none["n"] == 0 and "还没有一个交易日" in none["message"]


def test_tracking_status_refuses_a_nav_that_has_no_log(home):
    reg = rp.load_protocol().forward
    days = pd.bdate_range("2026-11-20", periods=5)
    state = fw.sync_state(reg, today=days[0].date(), path=home / "research" / "fwd.json")
    with pytest.raises(inf.NotEnoughData, match="非正数"):
        fw.tracking_status(
            pd.Series([1.0, 0.0, 1.0, 1.0, 1.0], index=days), reg, start_day="2026-11-20"
        )
    with pytest.raises(inf.NotEnoughData, match="空格子"):
        fw.tracking_status(
            pd.Series([1.0, np.nan, 1.0, 1.0, 1.0], index=days), reg, start_day="2026-11-20"
        )
    with pytest.raises(inf.NotEnoughData, match="起算日"):
        fw.tracking_status(
            pd.Series([0.0, 1.0, 1.0, 1.0, 1.0], index=days), reg, start_day="2026-11-20"
        )
    with pytest.raises(inf.NotEnoughData, match="净值不足两天"):
        fw.daily_log_returns(pd.Series([1.0], index=days[:1]))
    with pytest.raises(inf.NotEnoughData, match="没有净值序列"):
        fw.daily_log_returns(pd.Series([], dtype=float))
    # 净值整个是空的：账户还没跑出净值，和「起算日之后没有交易日」是两件事，话要分开说
    empty = fw.tracking_status(pd.Series([], dtype=float), reg, start_day="2026-11-20", state=state)
    assert empty["registered"] is True and empty["n"] == 0
    assert "还没有一条净值记录" in empty["message"] and empty["headline"] == empty["message"]
    # 索引不是日期（比如忘了转成时间）：说清是索引的问题，而不是抛一个 pandas 的类型错误
    with pytest.raises(inf.NotEnoughData, match="索引不是交易日"):
        fw.tracking_status(
            pd.Series([1.0, 1.0, 1.0], index=[0, 1, 2]), reg, start_day="2026-11-20", state=state
        )


def test_replay_alert_separates_the_two_kinds_of_failure(home):
    """重放对不上有两种：一种是真的偏离，一种是根本比不了。后者不能报「在容差内」。"""
    days = pd.bdate_range("2026-01-05", periods=40)
    paper = pd.Series(np.random.default_rng(0).normal(0.0005, 0.008, len(days)), index=days)
    same = fw.replay_alert(paper, paper.copy(), 0.004988)
    assert same["comparable"] and not same["alert"] and abs(same["cum_log_diff"]) < 1e-12
    assert same["paper_cum_log"] == pytest.approx(same["replay_cum_log"])
    assert "在容差内" in same["message"] and same["worst_day"] == f"{days[0]:%Y-%m-%d}"
    assert same["worst_day_diff"] == 0.0  # 完全一致时「最差那天」只是占位，别读成「那天差了 0」

    worse = paper.copy()
    worse.iloc[20:] -= 0.0009
    gap = fw.replay_alert(paper, worse, 0.004988)
    assert gap["comparable"] and gap["alert"] and gap["cum_log_diff"] > 0.004988
    assert "已超过容差" in gap["message"] and "别先改判据" in gap["message"]

    missing = fw.replay_alert(paper, paper.iloc[:-3], 0.004988)
    assert not missing["comparable"] and "只有一边有收益" in missing["message"]
    assert "alert" not in missing  # 比不了就不给「没超容差」这种结论


def test_replay_divergence_consumes_nav_levels_not_returns():
    """`ledger.replay_nav` 给的是净值水平量，判偏离要用逐日收益：先差分、丢掉没有「前一天」的起点。

    这一步搞错过一次——把净值当收益喂进去，起点那天的 1.0 会被读成「涨了 e−1」，
    于是每天第一条结论都是假的。这里把口径钉住：等比放大整条净值不改变累计对数偏离。
    """
    days = pd.bdate_range("2026-01-05", periods=21)
    rng = np.random.default_rng(5)
    journal_nav = pd.Series((1.0 + rng.normal(0.0004, 0.007, len(days))).cumprod(), index=days)
    # 整体等比缩放只改水平量、不改任何一天的收益——如果代码把净值当收益吃了，这里会差出一大截
    replay_nav = journal_nav * 0.999
    got = fw.replay_divergence(
        pd.DataFrame({"journal": journal_nav, "replay": replay_nav}), 0.004988
    )
    assert got["comparable"] and got["days"] == len(days) - 1
    assert got["cum_log_diff"] == pytest.approx(0.0, abs=1e-12)
    assert got["paper_cum_log"] == pytest.approx(
        math.log(journal_nav.iloc[-1] / journal_nav.iloc[0])
    )
    assert got["alert"] is False
    # 每天多让 0.06%：漂移按天累积，起点那天没有「前一天」，所以是 20 天而不是 21 天
    drift = pd.Series(np.power(1.0006, np.arange(len(days))), index=days)
    off = fw.replay_divergence(
        pd.DataFrame({"journal": journal_nav, "replay": journal_nav * drift}), 0.004988
    )
    assert off["cum_log_diff"] == pytest.approx(-math.log(1.0006) * (len(days) - 1), rel=1e-6)
    assert off["alert"] is True and "已超过容差" in off["message"]


# ---------------------------------------------------------------- 账本重放（标准 4）


def test_replay_nav_reproduces_the_journal_and_surfaces_tampering(project):
    from quant.paper import ledger

    market, days = project
    made = ledger.advance("acct", days[-1], market)
    assert made and all(e["kind"] == "day" and e["record"]["nav"] for e in made)
    frame = ledger.replay_nav("acct", market)
    recorded = [e["date"] for e in ledger.read_journal("acct")]
    assert list(frame.columns) == ["journal", "replay"] and len(frame) == len(recorded)
    assert [f"{d:%Y-%m-%d}" for d in frame.index] == recorded
    assert np.allclose(frame["journal"], frame["replay"])
    assert frame["journal"].iloc[0] > 0 and frame.attrs["rebase_day"] is None

    # 日志里的净值被改过：重放不报错，但两列必须分开——不一致要被看出来
    path = ledger.journal_path("acct")
    lines = path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[-1])
    tampered["record"]["nav"] = float(tampered["record"]["nav"]) * 1.05
    lines[-1] = json.dumps(tampered, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    after = ledger.replay_nav("acct", market)
    assert after["journal"].iloc[-1] != pytest.approx(after["replay"].iloc[-1])
    assert np.allclose(after["journal"].iloc[:-1], after["replay"].iloc[:-1])


def test_replay_nav_reports_failure_instead_of_agreement(project):
    """重放中途报错是一致性检查失败，不能当成「没有差异」；还没跑过也没有差异可给。"""
    from quant.paper import ledger

    market, days = project
    assert ledger.read_journal("acct") == []
    with pytest.raises(ledger.LedgerError, match="没有可比的日子"):
        ledger.replay_nav("acct", market)

    ledger.advance("acct", days[-1], market)
    path = ledger.journal_path("acct")
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[-1])
    entry["inputs"]["nonsense_field"] = 1
    lines[-1] = json.dumps(entry, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ledger.LedgerError, match="重放到"):
        ledger.replay_nav("acct", market)


def test_rebase_moves_the_replay_window(project):
    """重新定基 = 「这天之前以日志为准」，重放只能从定基点之后开始比。

    `rebase` 只能定在最后记账那天，所以先记到 days[-5] 再定基，然后补记四天：
    重放给的日子应当正好是那四天，之前的一行都不该再算。
    """
    from quant.paper import ledger

    market, days = project
    ledger.advance("acct", days[-5], market)
    done = ledger.read_journal("acct")
    mark = ledger.rebase("acct", "验收：从这天起以日志状态为准")
    assert mark["date"] == done[-1]["date"]
    with pytest.raises(ledger.LedgerError, match="没有可比的日子"):
        ledger.replay_nav("acct", market)  # 定基点就是最后一天，之后一天都还没有

    added = ledger.advance("acct", days[-1], market)
    frame = ledger.replay_nav("acct", market)
    assert frame.attrs["rebase_day"] == mark["date"]
    assert len(added) == 4 and len(frame) == 4
    assert [f"{d:%Y-%m-%d}" for d in frame.index] == [e["date"] for e in added]
    assert np.allclose(frame["journal"], frame["replay"])
    with pytest.raises(ledger.LedgerError, match="原因"):
        ledger.rebase("acct", "  ")


# ------------------------------------------------- 标准 5：跟踪挂在每日流程上


def _register_for(name: str, start_day: pd.Timestamp) -> None:
    """把登记账户改成交给测试的那个账户，并把起算日写到日志的第一天。

    `account` 不是判据字段（换账户不等于换检验），所以改了不重置时钟；时钟在这里手动对齐，
    否则起算日是「今天」，日志里的日子全在它前面，n 就是 0，测不出判据有没有生效。
    """
    from quant import paths

    target = paths.config_dir() / "research.toml"
    text = target.read_text(encoding="utf-8")
    target.write_text(patch_field(text, "forward_tracking", "account", name), encoding="utf-8")
    reg = rp.load_protocol().forward
    state = fw.sync_state(reg, today=start_day.date())
    if state["start_day"] != f"{start_day:%Y-%m-%d}":
        # 判据没变（account 不在敏感字段里）时 sync_state 不动时钟，这是设计如此；
        # 测试要的是「登记发生在开跑那天」，所以直接把起算日写进去
        fw.write_state({**state, "start_day": f"{start_day:%Y-%m-%d}"})


def _run_account(name: str, day: pd.Timestamp):
    from quant import control
    from quant.execution.ticket import load_risk
    from quant.paper import daily

    return daily.run_account(
        name, day.date(), load_risk(), [], controls=control.Controls(report=False)
    )


def _journal_days(name: str) -> list[pd.Timestamp]:
    from quant.paper import ledger

    return [pd.Timestamp(e["date"]) for e in ledger.read_journal(name)]


def _warm_up(days: list[pd.Timestamp]) -> None:
    """用每日流程本身把账户记到 days[-30]，让日志与行情同源。

    不在这里调 `ledger.advance`：那样用的是测试手里的行情对象，而 run-daily 从清洗层重新读一份，
    两者不完全相同，之后的回放核对必然报「不一致」，测出来的就不是跟踪而是记账口径。
    """
    first = _run_account("acct", days[-30])
    assert not first.halted and not first.mismatches, (first.halted, first.mismatches)
    assert _journal_days("acct"), "账户没有记进任何一天，后面的断言都是空的"


def test_run_daily_puts_the_tracking_verdict_in_the_report(project):
    """完成标准 5：前向跟踪不是孤立的函数，它得在真实链路上跑出来——日报里要有一句，
    运行结果里要有结构化的状态，重放偏离要按天算而不是按净值算。"""
    _market, days = project
    _warm_up(days)
    start = _journal_days("acct")[0]
    _register_for("acct", start)

    result = _run_account("acct", days[-1])
    assert result.tracking != {}, (result.halted, result.skipped, result.mismatches)
    status = result.tracking
    assert status["applies"] is True and status["registered"] is True
    assert status["start_day"] == f"{start:%Y-%m-%d}"
    assert status["n"] == len(_journal_days("acct")) - 1  # 记账的第一天没有「前一天」
    line = status["headline"]
    assert line and line in result.notices, (line, result.notices)
    assert status["judged"]["k"] == 5

    replay = status["replay"]
    assert replay["comparable"] is True and replay["days"] == status["n"]
    assert replay["cum_log_diff"] == pytest.approx(0.0, abs=1e-9)
    assert replay["alert"] is False and "容差" in replay["message"]


def test_run_daily_says_which_account_the_rule_was_registered_for(project):
    """判据只属于登记时那一个账户。跑到别的账户上时不能照抄结论，也不能干脆不说。"""
    _market, days = project
    _warm_up(days)
    result = _run_account("acct", days[-1])
    assert result.tracking != {}, (result.halted, result.skipped, result.mismatches)
    assert result.tracking["applies"] is False
    assert "登记在账户" in result.tracking["headline"]
    assert "paper1" in result.tracking["headline"]
    assert "前向跟踪" in "\n".join(result.notices)


def test_run_daily_stops_judging_when_the_replay_does_not_match(project):
    """日志被改过 → 核对不过 → 账户停住，这时判「越界没有」是在自欺，跟踪整段不算。

    差异只由篡改引入（日志先前是用每日流程本身记的），否则这条测试测的是记账而不是停止条件。
    """
    from quant.paper import ledger

    _market, days = project
    _warm_up(days)
    _register_for("acct", _journal_days("acct")[0])
    path = ledger.journal_path("acct")
    lines = path.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    last["record"]["nav"] = float(last["record"]["nav"]) * 1.05
    lines[-1] = json.dumps(last, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = _run_account("acct", days[-1])
    assert result.mismatches and result.halted
    assert result.tracking == {}
    assert "重新定基" in result.halted


# ------------------------------------------------------------ 标准 4/6：命令行


def _save_project_grid(label):
    """用合成行情造一张列与列日期完全一致的矩阵（列名是合法参数写法，内容不评策略好坏）。"""
    import r1util

    market, days = r1util.market(n=120)
    levels = market.view(days[-1]).adjusted_close(list(r1util.SYMBOLS))
    cols = {}
    for i, symbol in enumerate(r1util.SYMBOLS):
        key = gs.key_of({"lookback": 20 + 20 * i, "top_k": 1 + i, "frequency": "weekly"})
        nav = levels[symbol] / levels[symbol].iloc[0]
        cols[key] = gs.daily_returns(nav)
    matrix = pd.DataFrame(cols)
    gs.save(label, matrix.to_dict("series"), params={k: gs.params_of(k) for k in matrix.columns})
    return label, matrix


def _invoke(args):
    return runner.invoke(app, args, env={"COLUMNS": "250"})


def test_inference_cli_lists_grids_and_refuses_a_short_matrix(project):
    assert rp.read_trials() == []
    empty = _invoke(["inference", "--list"])
    assert empty.exit_code == 0 and "还没有存过" in empty.output

    label, matrix = _save_project_grid("short")
    listing = _invoke(["inference", "--list"])
    assert listing.exit_code == 0 and label in listing.output

    missing = _invoke(["inference", "--grid", "nope"])
    assert missing.exit_code == 1 and "找不到网格收益文件" in missing.output

    no_grid = _invoke(["inference"])
    assert no_grid.exit_code == 1 and "--grid" in no_grid.output

    head = f"{matrix.index[57]:%Y-%m-%d}"
    short = _invoke(["inference", "--grid", label, "--end", head])
    assert short.exit_code == 1 and "不到 60 个交易日" in short.output
    reversed_ = _invoke(
        ["inference", "--grid", label, "--start", "2026-06-01", "--end", "2026-01-06"]
    )
    assert reversed_.exit_code == 1 and "结束日期早于起始日期" in reversed_.output
    assert list(paths.runs_dir().glob("inference_*")) == []  # 拒绝时不产出目录


def test_inference_cli_refuses_the_sealed_window_then_matches_the_library(project):
    """完成标准 4 + 6：这一节能由 `quant inference` 单独复现，同输入同数字；
    结束日期落进封存期时先拒绝，`--unseal` 还要配 `--note`，写了就进试验日志。"""
    label, matrix = _save_project_grid("cli")
    chosen = matrix.columns[0]

    refused = _invoke(["inference", "--grid", label, "--chosen", chosen])
    assert refused.exit_code == 1 and "封存期" in refused.output
    assert rp.read_trials() == []

    half = _invoke(["inference", "--grid", label, "--unseal"])
    assert half.exit_code == 1 and "--note" in half.output
    assert rp.read_trials() == []

    ok = _invoke(
        [
            "inference",
            "--grid",
            label,
            "--chosen",
            chosen,
            "--unseal",
            "--note",
            "验收：只为确认命令能跑",
        ]
    )
    assert ok.exit_code == 0, ok.output
    assert "这个结论有多可信" in ok.output and "推断报告" in ok.output

    trials = rp.read_trials()
    assert len(trials) == 1 and trials[0]["holdout"] is True
    assert "验收" in trials[0]["note"] and trials[0]["grid"] == label
    assert trials[0]["chosen"] == chosen

    folders = sorted(paths.runs_dir().glob("inference_*"))
    assert len(folders) == 1
    assert (folders[0] / "report.md").exists() and (folders[0] / "grid_used.csv").exists()
    payload = json.loads((folders[0] / "numbers.json").read_text(encoding="utf-8"))
    assert payload["header_meta"]["label"] == label
    assert payload["header_meta"]["N"] == matrix.shape[1]

    # 与库层直接跑一遍对照：基准、时段、设定全部取自 config
    from quant.config import load_universe
    from quant.market import MarketData
    from quant.research import inference as inf_module

    universe = load_universe()
    settings = rp.load_protocol().inference
    market = MarketData.load(universe, until=matrix.index.max())
    bench = settings.benchmark_returns(market, universe, matrix.index.min(), matrix.index.max())
    # 计算 sr_floor（与 CLI 同一口径）
    col = matrix[chosen].to_numpy(float)
    mom = inf_module.moments(col)
    sharpe_annual = mom["SR"] * math.sqrt(244)
    sr_floor = ir.compute_sr_floor(sharpe_annual, rp.load_protocol().min_sharpe_ratio_vs_design)
    mine = json.loads(
        ir.to_json(
            ir.analyse(
                matrix,
                chosen=chosen,
                bench=bench,
                n_trials_total=0,
                sr_floor=sr_floor,
                pbo_splits=list(settings.pbo_S),
                walk_W=settings.walk_W,
                walk_H=settings.walk_H,
                bootstrap_B=settings.bootstrap_B,
                seed=settings.seed,
                grid_label=label,
            )
        )
    )
    theirs = payload["result"]
    assert theirs["input"] == mine["input"]
    assert theirs["summary"] == mine["summary"]
    by_key = {b["key"]: b for b in theirs["blocks"]}
    assert set(by_key) == {b["key"] for b in mine["blocks"]}
    for block in mine["blocks"]:
        assert by_key[block["key"]]["status"] == block["status"]
        assert by_key[block["key"]]["rows"] == block["rows"]
        assert by_key[block["key"]]["raw"] == block["raw"]


# ------------------------------------------------------------ 标准 6：三道门口径一致


def test_unseal_always_costs_a_written_reason(project):
    """完成标准 6：读封存期一定要留书面理由，而且各条入口是同一个口径。

    这条规则原先散在各命令里，`backtest` 与 `inference` 都只拦了「没带 --unseal」，
    带了 `--unseal` 不写 `--note` 就悄悄读到了封存数据（对抗评审实测出来的）。
    现在收进 `Protocol.check_sealed` 一处：命令行、库层入口都绕不过，没碰到封存期也不拦人。
    """
    from quant.config import load_costs, load_universe

    sealed = pd.Timestamp("2024-06-03")
    protocol = rp.load_protocol()

    # 窗口没落进封存期：带着 --unseal 也不该被拦（study 的设计期/验证期网格就是这么跑的）
    protocol.check_sealed(pd.Timestamp("2023-12-29"), True)
    protocol.check_sealed(pd.Timestamp("2023-12-29"), False)
    with pytest.raises(rp.HoldoutSealed):
        protocol.check_sealed(sealed, False)
    with pytest.raises(ValueError, match="--note"):
        protocol.check_sealed(sealed, True)
    with pytest.raises(ValueError, match="--note"):
        protocol.check_sealed(sealed, True, note="   ")
    protocol.check_sealed(sealed, True, note="定稿后的唯一一次验收")

    # 库层入口同样要留痕：不写理由就停，一次回测都不许跑
    with pytest.raises(ValueError, match="--note"):
        rp.run_trial(
            project[0],
            load_universe(),
            load_costs(),
            protocol,
            {"lookback": 20, "top_k": 1},
            sealed - pd.Timedelta(days=90),
            sealed,
            label="绕过尝试",
            unseal=True,
        )
    assert rp.read_trials() == []

    refused = _invoke(["backtest", "--end", "2024-06-03"])
    assert refused.exit_code == 1 and "封存期" in refused.output
    partial = _invoke(["backtest", "--end", "2024-06-03", "--unseal"])
    assert partial.exit_code == 1 and "--note" in partial.output
    loose = _invoke(["study", "--unseal-holdout"])
    assert loose.exit_code != 0 and "--note" in loose.output
    assert rp.read_trials() == []  # 三道门都拦在真正跑数据之前


# ------------------------------------------------------------ study 侧：网格与那一节


def test_study_grid_table_dumps_a_matrix_the_report_can_read(home, monkeypatch):
    """`study` 落盘的矩阵必须能被 `grid_store` 读回、被 `inference_report` 用掉。

    网格缩小到 3 个配置（真实网格几十格，测试要跑得动），其余走的都是 study 的同一份代码。
    """
    from quant.strategy import etf_rotation as strategies

    symbols = ["510300.SH", "159915.SZ", "518880.SH"]
    universe = make_universe(*symbols, t0=("518880.SH",))
    days = pd.bdate_range("2017-06-01", "2018-12-31")
    rng = np.random.default_rng(4)
    bars = {}
    for i, symbol in enumerate(symbols):
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0004 * (i + 1), 0.011, len(days)))), 3)
        bars[symbol] = pd.DataFrame(
            {
                "open": close,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "volume": 1e9,
            },
            index=days,
        )
    market = make_market(bars, {}, days)
    protocol = rp.load_protocol()
    cells = [
        {"lookback": 20, "top_k": 1},
        {"lookback": 40, "top_k": 2, "frequency": "monthly"},
        {"lookback": 60, "top_k": 2, "weighting": "inverse_vol"},
    ]
    monkeypatch.setattr(rp, "grid", lambda _p: cells)
    span = (pd.Timestamp("2017-07-03"), pd.Timestamp("2018-12-31"))

    table, keys = study._grid_table(
        market, universe, make_costs(), protocol, span, "测试网格", dump="design"
    )
    assert len(table) == 3 and len(keys) == 3
    assert set(keys) == {gs.key_of(strategies.normalise(universe.symbols, cell)) for cell in cells}
    matrix = gs.load("design")
    assert list(matrix.columns) == list(keys)
    assert matrix.shape[1] == 3
    # 一行一个交易日，且正好是区间内的交易日：净值序列在区间首日之前多一个「基点」（1.0，没有收益），
    # daily_returns 丢掉的是那个基点行，不是区间首日——区间首日的收益是真实发生的，必须留在矩阵里
    trading = days[(days >= span[0]) & (days <= span[1])]
    assert matrix.shape[0] == len(trading) and matrix.shape[0] >= 300
    assert list(matrix.index) == list(trading)
    assert not matrix.isna().any().any()
    meta = gs.read_meta(gs.grid_path("design"))
    assert meta["note"] == "测试网格" and meta["span"] == ["2017-07-03", "2018-12-31"]
    assert meta["columns"][matrix.columns[0]] == strategies.normalise(universe.symbols, cells[0])
    assert gs.list_grids() == ["design"]

    got = ir.analyse(
        matrix,
        chosen=matrix.columns[0],
        bench=pd.Series(matrix.iloc[:, 1].to_numpy(), index=matrix.index),
        **FAST,
    )
    blocks = {b.key: b for b in got["blocks"]}
    assert blocks["single"].usable and blocks["trials"].usable and blocks["pbo"].usable
    # 试验日志里每一次都记了参数，与矩阵列一一对应
    trials = rp.read_trials()
    assert len(trials) == 3 and all(t["label"] == "测试网格" for t in trials)
    assert {gs.key_of(t["params"]) for t in trials} == set(matrix.columns)

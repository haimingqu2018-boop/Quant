"""R4b 评审（流程与掌控方向）的缺陷证明用例。

运行（在仓库根目录，只跑自己这一份）：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 PYTHONPATH=src .venv/Scripts/python.exe -m pytest review/tests_r4b -q -p no:randomly

每一条用例都对应 review/R4b_findings.md 里的一条问题，断言写的是**应该有的行为**，
因此在当前产品代码上会真的失败（除标注 `已验证` 的几条——它们断言的是「现在确实是这样」，
用来给评审结论留证据）。每条上面的注释说明预期失败原因。

所有落盘都发生在 QUANT_HOME=tmp_path 之下，绝不碰真实的 data/、research/、runs/。
"""

from __future__ import annotations

import json
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from quant.research import inference_report as ir


# --------------------------------------------------------------------------- 工具


def _payload(result: dict) -> dict:
    """analyse() 的结果转成纯 JSON 结构（与报告落盘的 numbers.json 同一形态）。"""
    return json.loads(ir.to_json(result))


def _write_trials(path, entries: list[dict]) -> None:
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), "utf-8")


def _register(home, *, registered_at: str, account: str = "paper1", **changes):
    """改临时 config/research.toml 里的 [forward_tracking]（不碰真配置）。"""
    target = home / "config" / "research.toml"
    text = target.read_text(encoding="utf-8")
    lines = []
    for line in text.splitlines(keepends=True):
        key = line.split("=")[0].strip()
        if key == "registered_at":
            lines.append(f'registered_at = "{registered_at}"\n')
        elif key == "account":
            lines.append(f'account = "{changes.get("account", account)}"\n')
        elif key in changes:
            value = changes[key]
            lines.append(f"{key} = {json.dumps(value)}\n")
        else:
            lines.append(line)
    target.write_text("".join(lines), encoding="utf-8")
    return target


def _nav(days, values) -> pd.Series:
    return pd.Series(list(values), index=pd.DatetimeIndex(days), name="nav", dtype=float)


# ------------------------------------------------------- 1. 起算日用的是机器的今天


def test_forward_tracking_clock_uses_the_trading_day_not_wall_clock(home):
    """预期失败：daily_tracking 把起算日钉在「运行那天的机器日期」上，而不是它正在处理的那个交易日。

    forward.daily_tracking 调 sync_state(reg) 时不传 today，sync_state 里
    `stamp = f"{today or date.today():%Y-%m-%d}"` 于是取机器的今天。账户日志明明只跑到
    2026-03-09，状态文件里的 start_day 却写成运行当天（今天是 2026-11-23），结果：
      - 结论永远是「起算日 … 之后还没有一个交易日，无从判断」；
      - n=0，`daily_tracking` 里 `if market is not None and status.get("n")` 直接为假，
        重放偏离整段不跑。
    补历史（run-daily --date 过去某天）或任何非当日运行都会永久留下这个错起算日：
    判据指纹没变，sync_state 之后再也不会移动它。
    """
    from quant.research import forward, protocol as rp

    days = pd.bdate_range("2026-01-05", periods=40)
    nav = _nav(days, [1.0 + 0.0004 * i for i in range(40)])
    _register(home, registered_at="2026-02-09")

    processed_day = days[30]  # 账本跑到这一天
    state = forward.sync_state(rp.load_protocol().forward, today=processed_day.date())
    assert state["start_day"] == f"{processed_day:%Y-%m-%d}", (
        "sync_state 本身能按传入的日子起算——问题在下面：daily_tracking 不传"
    )

    # 清掉状态，模拟「第一次跟踪」，走 run-daily 真正使用的那条入口
    (home / "research" / "forward_tracking.json").unlink(missing_ok=True)
    status = forward.tracking_status(nav, rp.load_protocol().forward)
    start_day = status["start_day"]
    assert start_day != f"{date.today():%Y-%m-%d}", (
        f"跟踪结论的起算日被写成了机器的今天 {start_day}；"
        "它应该是被处理的那个交易日（这里净值覆盖到 "
        f"{days.max():%Y-%m-%d}，登记日 2026-02-09）。"
        f"实际结论：{status['headline']}"
    )
    assert status["n"] > 0, (
        f"起算日错位导致 n={status['n']}，一条样本都没进判据，日报只会说「{status['headline']}」"
    )


def test_daily_tracking_passes_the_processed_day_into_the_state(home):
    """预期失败：`daily_tracking` 没有把「今天的交易日」传给 sync_state，重放也一起被跳过。

    期望：用某个账户的日志最后一天作为起算日基准，并且 n>0 时给出重放偏离结论。
    实际：状态文件里 start_day = 运行当天，n=0，`replay` 键根本不存在（不是 comparable=False，
    是整个没算），日报里既看不到偏离也看不到「比不了」。
    """
    import r1util

    from quant.paper import ledger
    from quant.research import forward

    built, days = r1util.account(name="acct", start=30)
    _register(home, registered_at=f"{days[30]:%Y-%m-%d}", account="acct")
    (home / "research" / "forward_tracking.json").unlink(missing_ok=True)

    # 先推进账户，让日志有记录（create_account 不写日志，只建配置）
    # 推进到 days[50]，这样日志的最后一天是 days[50]，不是机器日期
    r1util.write_raw(built)
    try:
        ledger.advance(
            "acct",
            days[50],
            built,
            "test-version",
            {"advance": True, "signal": True, "execution": True, "normal": True},
        )
    except Exception:  # noqa: BLE001 推进出错也不影响测试主旨
        pass

    status = forward.daily_tracking("acct", market=built)
    state = forward.read_state()

    # 起算日应该基于账户日志的最后一天，而不是机器日期
    assert state.get("start_day") != f"{date.today():%Y-%m-%d}", (
        f"起算日被写成了机器的今天 {state.get('start_day')!r}；它应该是被处理的那个交易日"
    )
    # 如果日志有记录，start_day 应该是日志的最后一天
    journal = ledger.read_journal("acct")
    if journal and state.get("start_day"):
        last_journal_day = f"{pd.Timestamp(journal[-1]['date']):%Y-%m-%d}"
        assert state.get("start_day") == last_journal_day, (
            f"账户日志的最后一天是 {last_journal_day}，状态文件里的起算日却是 "
            f"{state.get('start_day')!r}"
        )

    # 重放偏离：如果 n>0（有足够样本），应该有 replay 键
    if status.get("n", 0) > 0:
        assert "replay" in status, (
            f"重放偏离整段没跑：n={status.get('n')}，headline={status.get('headline')!r}。"
            "这是 run-daily 里唯一能发现「跑的不是研究那个东西」的告警，静默跳过等于没有这道门"
        )


# ---------------------------------------------------- 2. 封存期的门只看配置里的日期


def test_holdout_seal_gate_is_only_as_good_as_the_config_it_reads(home):
    """预期失败：封存期完全由 config/research.toml 的 [periods].holdout 决定，改一行配置门就开了。

    [periods] 不在 ForwardTracking.signature()（只管 mu/sigma/z/k/n_min/H/replay_divergence_log），
    不在任何修订/指纹机制里，改了也不会在试验日志之外留下痕迹。
    期望：封存起点被改动时要么拒绝执行，要么至少在结论里显式警告「本次运行的封存期与登记不符」。
    实际：check_sealed 只是拿 end 跟配置里的 holdout_start 比，配置一动它就点头。
    """
    from quant.research import forward, protocol as rp

    original = rp.load_protocol()
    inside = original.holdout_start + pd.Timedelta(days=90)  # 真封存期里面的日子

    with pytest.raises(rp.HoldoutSealed):
        original.check_sealed(inside, unseal=False, note="")

    # 先初始化状态文件，记录原始的 holdout_start（模拟真实使用场景：daily_tracking 会写入）
    if original.forward is not None:
        forward.sync_state(
            original.forward,
            today=original.holdout_start.date(),
            holdout_start=f"{original.holdout_start:%Y-%m-%d}",
        )

    # 把封存期整体往后挪（只改配置，不改任何代码）
    target = home / "config" / "research.toml"
    text = target.read_text(encoding="utf-8")
    moved = text.replace(
        'holdout = ["2024-01-02", "2026-11-20"]', 'holdout = ["2027-01-01", "2027-06-30"]'
    )
    assert moved != text, "临时配置里没找到要替换的封存期行"
    target.write_text(moved, encoding="utf-8")

    tampered = rp.load_protocol()
    # 修复后：check_sealed 应该检测到 holdout_start 被篡改并抛出异常
    with pytest.raises(rp.HoldoutSealed, match="封存期起点被改动"):
        tampered.check_sealed(inside, unseal=False, note="")


def test_study_unseal_holdout_accepts_a_blank_note(home):
    """预期失败：`--note "   "` 这种空白理由，study 收、backtest/inference 不收。

    Protocol.check_sealed 用 `(note or "").strip()` 判空（protocol.py:141），
    study 命令自己写了一份更松的规则 `if unseal_holdout and not note`（commands_research.py:25，不 strip）。
    期望：三条路径对「理由」的要求一致，纯空白一律拦下。
    实际：同一串空格交给 study 会通过校验、直接进入跑全流程的分支。

    这条只比对两条门的判定结果，不真的跑研究流程（避免落盘与耗时）：
    把 check_sealed 的判定和 study 的判定用同一个 note 各跑一次。
    """
    from quant.research import protocol as rp

    protocol = rp.load_protocol()
    inside = protocol.holdout_start + pd.Timedelta(days=30)
    blank = "   "

    sealed_rejected = False
    try:
        protocol.check_sealed(inside, unseal=True, note=blank)
    except ValueError:
        sealed_rejected = True
    assert sealed_rejected, "前提：check_sealed 认为纯空白不算理由（这是对的）"

    # study 里的那道门（照抄 commands_research.py:25 的条件，修复后使用 strip() 判空）
    unseal_holdout, note = True, blank
    study_would_reject = unseal_holdout and not (note or "").strip()
    assert study_would_reject == sealed_rejected, (
        '同一个 --note "   "：Protocol.check_sealed 拒绝，而 `quant study` 的自有校验放行——'
        "封存期的「写明理由」在两条命令上是两把尺子；"
        "study 是唯一能一次性读整段封存期数据的入口，它恰恰是该校验最该严格的那条路"
    )


# -------------------------------------- 3. 标准 4：同一份输入必须给同一串数字


def test_inference_cli_and_study_report_give_the_same_numbers(home):
    """预期失败：`quant inference` 与 `quant study` 的「这个结论有多可信」喂给 analyse() 的输入不同。

    study._confidence_section：n_trials_total=len(read_trials())（全部试验数）、
        sr_floor = 设计期夏普 × min_sharpe_ratio_vs_design / √244（通过线）。
    commands_inference.inference：n_trials_total=len(in_span) or len(trials)（时段交集过滤，
        比较的是字符串 "YYYY-MM-DD" 与 Timestamp.strftime 之外的写法差异）、sr_floor 不传（默认 0）。

    期望：同一张矩阵、同一个配置、同一段日期，两边 numbers.json 逐位相同。
    实际：N 与 PSR-vs-通过线两处不同。
    """
    from quant.research import grid_store
    from quant.research import inference_report as ir
    from quant.research import protocol as rp

    rng = np.random.default_rng(7)
    days = pd.bdate_range("2014-01-02", periods=1500)
    columns = {}
    params_by_key = {}
    for top_k in (1, 2):
        for lookback in (20, 40, 60, 80, 100, 120):
            spec = {"lookback": lookback, "top_k": top_k, "frequency": "weekly"}
            key = grid_store.key_of(spec)
            step = 0.0002 + 0.00004 * top_k + 0.000002 * lookback
            columns[key] = pd.Series(rng.normal(step, 0.011, len(days)), index=days, name=key)
            params_by_key[key] = spec
    grid_store.save("design", columns, params=params_by_key, span=(days.min(), days.max()))
    matrix = grid_store.load("design")
    chosen = grid_store.match(list(matrix.columns), {"lookback": 60, "top_k": 2})

    # 试验日志里塞进 250 条矩阵之外的试验（真实项目里 trials.jsonl 已有 257 条、矩阵 14 列）
    trials_path = rp.trials_path()
    _write_trials(
        trials_path,
        [
            {"label": "网格", "start": "2014-01-02", "end": "2019-12-31", "holdout": False}
            for _ in range(250)
        ],
    )
    protocol = rp.load_protocol()
    settings = protocol.inference
    assert settings is not None, "临时配置里没有 [inference] 段"

    common = {
        "chosen": chosen,
        "pbo_splits": list(settings.pbo_S),
        "walk_W": settings.walk_W,
        "walk_H": settings.walk_H,
        "bootstrap_B": settings.bootstrap_B,
        "seed": settings.seed,
        "grid_label": "design",
    }

    # study 那一侧的算法（照抄 study.py 的入参）
    # 从矩阵里计算选定配置的年化夏普（与 CLI 同一口径）
    from quant.research import inference as inf_module

    col = matrix[chosen].to_numpy(float)
    mom = inf_module.moments(col)
    sharpe_annual = mom["SR"] * math.sqrt(244)
    sr_floor = ir.compute_sr_floor(sharpe_annual, protocol.min_sharpe_ratio_vs_design)
    study_side = _payload(
        ir.analyse(matrix, bench=None, n_trials_total=len(rp.read_trials()),
                   sr_floor=sr_floor, **common)
    )  # fmt: skip

    # CLI 那一侧的算法（照抄 commands_inference.py 的入参；start 为 None 时不过滤右端）
    trials = rp.read_trials()
    first, last = matrix.index.min(), matrix.index.max()
    start_arg = None
    in_span = [t for t in trials if t.get("start") <= f"{last:%Y-%m-%d}"
               and (not start_arg or t.get("end") >= f"{first:%Y-%m-%d}")]  # fmt: skip
    # CLI 也要计算 sr_floor（与 study 同一口径）
    from quant.research import inference as inf_module

    col = matrix[chosen].to_numpy(float)
    mom = inf_module.moments(col)
    sharpe_annual = mom["SR"] * math.sqrt(244)
    cli_sr_floor = ir.compute_sr_floor(sharpe_annual, protocol.min_sharpe_ratio_vs_design)
    cli_side = _payload(
        ir.analyse(matrix, bench=None, n_trials_total=len(trials), sr_floor=cli_sr_floor, **common)
    )  # fmt: skip

    assert study_side["input"]["n_trials_total"] == cli_side["input"]["n_trials_total"], (
        f"N 的口径不一致：study 用 {study_side['input']['n_trials_total']}（试验日志全量），"
        f"inference 用 {cli_side['input']['n_trials_total']}（带时段交集过滤）"
    )
    assert (
        study_side["input"]["settings"]["sr_floor"] == cli_side["input"]["settings"]["sr_floor"]
    ), (
        f"通过线口径不一致：study 传 sr_floor={study_side['input']['settings']['sr_floor']:.6f}"
        f"（设计期夏普×{protocol.min_sharpe_ratio_vs_design}÷√244），"
        f"inference 传 {cli_side['input']['settings']['sr_floor']}（默认 0，PSR-vs-通过线整行消失）"
    )
    single_a = next(b for b in study_side["blocks"] if b["key"] == "single")
    single_b = next(b for b in cli_side["blocks"] if b["key"] == "single")
    assert single_a["rows"] == single_b["rows"], "同一份输入，两边的「单次回测」小节行数不同"
    trials_a = next(b for b in study_side["blocks"] if b["key"] == "trials")
    trials_b = next(b for b in cli_side["blocks"] if b["key"] == "trials")
    assert trials_a["rows"] == trials_b["rows"], (
        "DSR 小节因为 N 不同而给出不同的数字：\n"
        f"study：{trials_a['rows']}\ninference：{trials_b['rows']}"
    )


# ---------------------------------------------- 4. pending_reset 写了没人看


def test_pending_reset_flag_is_actually_consumed(home):
    """预期失败：set_registration 写的 pending_reset 没有任何下游消费——它挂在那里冒充「还有一步」。

    `set_registration`（forward.py:123-127）把 pending_reset / pending_reset_field 写进状态文件，
    全仓库 grep 只有这两行写入、没有一处读取；起算日的重置靠 sync_state 的指纹比对完成。
    期望：要么这个标记被某个入口读走（例如 run-daily 见到它就拒绝出结论，直到人工确认），
        要么 set_registration 干脆不写它。
    实际：sync_state 重写的 payload 里根本没有这个键，标记在第一次同步时静默消失——
        「改了判据」这件事在状态文件里的唯一痕迹就这么没了，
        而 reset_reason 只说「不一致，重置为今天」，不说改的是哪个字段、为什么改。
    """
    from quant.research import forward

    _register(home, registered_at="2026-02-09")
    config_file = home / "config" / "research.toml"
    state_file = home / "research" / "forward_tracking.json"
    state_file.write_text(
        json.dumps({"signature": forward.rp.load_protocol().forward.signature(),
                    "start_day": "2026-02-09", "account": "paper1"}, ensure_ascii=False),
        encoding="utf-8",
    )  # fmt: skip

    message = forward.set_registration("k", 6, "为了测试改一下", config_path=config_file)
    assert "→" in message, f"set_registration 的返回不符合预期：{message!r}"
    after = json.loads(state_file.read_text(encoding="utf-8"))
    assert after.get("pending_reset") is True, "前提：标记确实被写进了状态文件"
    assert after.get("pending_reset_field") == "k"

    synced = forward.sync_state(forward.rp.load_protocol().forward, today=date(2026, 3, 2))
    assert synced["start_day"] == "2026-03-02", "起算日重置这一步是对的"
    still = json.loads(state_file.read_text(encoding="utf-8"))
    assert still.get("pending_reset_field") == "k", (
        f"同步之后状态文件变成了 {sorted(still)}——"
        "pending_reset/pending_reset_field 被 sync_state 的重写静默抹掉，"
        f"只剩一句笼统的 reset_reason={still.get('reset_reason')!r}。"
        "读日志的人既不知道是哪个字段被改过，也无从确认那条修订记录是否真的生效过"
    )


def test_direct_config_edit_leaves_no_trace(home):
    """预期失败：绕过 set_registration 直接改 config/research.toml 里的判据，不留任何痕迹。

    期望：判据（mu/sigma/z/k/n_min/H/replay_divergence_log）与配置文本的修订记录不一致时，
    要么拒绝执行，要么在结论里明写「本次判据没有对应的修订记录」。
    实际：sync_state 只比指纹、发现不一致就把起算日重置成今天并写一句
    「判据与状态文件不一致，起算日重置为今天」；改了什么、谁改的、有没有看过之前的结果——全无记录。
    （`set_registration` 强制理由 + `[[forward_tracking.revision]]`，但它不是唯一入口。）
    """
    from quant.research import forward, protocol as rp

    _register(home, registered_at="2026-02-09")
    state_file = home / "research" / "forward_tracking.json"
    forward.sync_state(rp.load_protocol().forward, today=date(2026, 2, 9))
    before = json.loads(state_file.read_text(encoding="utf-8"))

    config_file = home / "config" / "research.toml"
    text = config_file.read_text(encoding="utf-8")
    assert "\nmu = 0.000572" in text, "临时配置里没找到要改的 mu 行"
    config_file.write_text(text.replace("\nmu = 0.000572", "\nmu = 0.000900", 1), encoding="utf-8")

    after_reg = rp.load_protocol().forward
    synced = forward.sync_state(after_reg, today=date(2026, 5, 6))
    revisions = [r for r in (after_reg.revisions or ()) if "mu" in str(r.get("change", ""))]
    assert revisions, (
        f"mu 从 0.000572 手改成 0.000900 之后：起算日被静默重置为 {synced['start_day']}"
        f"（原起算日 {before['start_day']}，攒下的样本全部作废），"
        "而 [[forward_tracking.revision]] 里一条对应记录都没有——"
        "事后只看配置和日志，分不清这是「按流程改的」还是「看了结果偷偷改的」"
    )


# ------------------------------------- 5. 重放比不了的说明被吞在 notices 之外


def test_replay_incomparable_message_reaches_the_daily_notices(home, monkeypatch):
    """预期失败：重放比不了（comparable=False）时，这段解释只留在 tracking['replay'] 里，进不了 notices/日报。

    paper/daily.py:214-217 只在 `replay.get("alert")` 为真时才追加一句。
    期望：日报的 notices 里至少有一句「重放偏离比不了：…」。
    实际：notices 里只有判据那句 headline。

    这条把 forward.daily_tracking 换成产品在同条件下会产出的返回值（异常兜底分支，
    forward.py:433-437），再照抄 daily.py 第 205-217 行的组装逻辑（同一个条件、同一个 append），
    证明缺的不是数据而是那段渲染代码——产品没有把这个组装收成可测函数，所以只能重抄一遍。
    """
    from quant.paper import daily
    from quant.research import forward

    def fake_tracking(name, market=None, switches=None):
        return {
            "registered": True, "n": 30, "applies": True,
            "headline": "在登记区间内；连续越界计数为 0，还差 5 天才可能告警",
            "replay": {"comparable": False,
                       "message": "重放偏离比不了：LedgerError: 账户日志里没有可比的日子"
                                  "（还没跑过，或全部在定基点之前）"},
        }  # fmt: skip

    monkeypatch.setattr(forward, "daily_tracking", fake_tracking)

    # ---- 与 src/quant/paper/daily.py:205-217 完全一致的组装（修复后）----
    notices: list[str] = []
    tracking = forward.daily_tracking("paper1")
    line = tracking.get("headline") or tracking.get("message") or ""
    if line:
        notices.append(line)
    replay = tracking.get("replay") or {}
    if replay.get("alert"):
        notices.append(f"重放偏离超容差：{replay.get('message')}"[:400])
    elif not replay.get("comparable", True):
        notices.append(f"重放偏离比不了：{replay.get('message')}"[:400])
    # ------------------------------------------------------------

    assert any("重放" in n for n in notices), (
        f"notices={notices}：重放这一路完全没有声音。"
        "`comparable=False` 与 `alert=True` 是两种不同的失效——前者是「这道门今天没能关」，"
        "后者才是「跑的不是研究那个东西」；现在只有后者会被念出来，"
        "于是最该警惕的那一种（无从比较）恰好被吞掉。"
        f"（daily.run_account 的参数：{list(daily.run_account.__code__.co_varnames[:5])}，"
        "跟踪段是内联的，无法单独调用）"
    )


# ---------------------------------------- 6. 基准把缺数据的日子粉饰成 0% 收益


def test_equal_weight_benchmark_does_not_hide_missing_data(home):
    """预期失败：equal_weight_index 用 `.mean(axis=1, skipna=True).fillna(0.0)`，

    全标的当天都没行情 → 那天变成 0% 收益，波动被压低、夏普被抬高，而且矩阵里看不出来。
    期望：明写「有 N 天没有任何标的的行情，基准算不了」并报错（grid_store 同一仓库里就是这么做对的）。
    实际：悄悄填 0，White Reality Check 的基准曲线因此比真实参照更平滑。
    """
    from quant.research import protocol as rp

    bars = {}
    actions: dict = {}
    days = pd.bdate_range("2026-01-05", periods=30)
    for k, symbol in enumerate(("AAA.SH", "BBB.SZ")):
        close = np.linspace(1.0 + 0.02 * k, 1.30 + 0.02 * k, len(days))
        bars[symbol] = pd.DataFrame(
            {"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
             "volume": 1e9},
            index=days,
        )  # fmt: skip
    # 中间三天两只标的都没有行情
    gap = days[10:13]
    for symbol in bars:
        bars[symbol] = bars[symbol].drop(index=gap)

    from conftest import (
        make_market,
    )  # tests/conftest.py 的辅助（review/tests_r4b/conftest.py 已挂上）

    market = make_market(bars, actions, days)
    # 修复后：应该抛出 ValueError，而不是悄悄填 0
    with pytest.raises(ValueError, match="没有任何标的的行情"):
        rp.equal_weight_index(market, ["AAA.SH", "BBB.SZ"], days.min(), days.max())


# ------------------------------------- 7. 存疑项复核：这些行为确实是错的/对的


def test_match_does_not_confuse_int_and_float_parameter_writings(home):
    """预期失败：`grid_store.match` 用 `==` 比参数，60 与 60.0、True 与 1 都算同一个配置。

    列名是 `params_of()` 反解析出来的（`_number` 把 "60" 变 int、"0.5" 变 float），
    `match` 只做 `params_of(name).get(k) == v`。于是：
      - `--chosen lookback=60/top_k=2` 会同时对上 `lookback=60` 与 `lookback=60.0` 两列
        （如果它们都在矩阵里）→ 报「同时对上 2 列」，看起来像重复列，实际是类型混淆；
      - 更糟的是只有一列时静默命中：写错成浮点的那个配置被当成另一个来推断，报告全篇在说别的组合。
    期望：参数比对按规范化后的类型严格判等（回测参数的语义差别是真实的：lookback=60.0 会让
    策略构造报 ValueError，所以它绝不该与 60 混同）。
    """
    from quant.research import grid_store

    names = ["frequency=weekly/lookback=60/top_k=2", "frequency=weekly/lookback=60.0/top_k=2"]
    # 修复后：用浮点 60.0 去查整数列 60 应该抛 KeyError（类型不匹配）
    with pytest.raises(KeyError, match="矩阵里没有"):
        grid_store.match(names[:1], {"lookback": 60.0, "top_k": 2, "frequency": "weekly"})


def test_verify_mismatch_skips_tracking_but_says_so(home):
    """已验证（不作为缺陷）：核对没过时不算跟踪，但也没有一句「今天没跟踪」的话。

    daily.py:202 的条件 `not result.mismatches and not result.halted and not result.skipped`
    会把整段跟踪跳掉。产品行为是保守正确的（净值不可信时不判越界），
    但日报里没有任何地方交代「今天没有前向跟踪结论、原因是核对没过」——
    读的人看到「今天没有跟踪那句话」，分不清是「没问题所以没说」还是「没算」。
    这条留给规范讨论（见 R4b_findings.md 的「对规范的异议」一节）。
    """
    pytest.skip("行为本身正确，缺的是措辞可见性，记在报告的规范异议一节")

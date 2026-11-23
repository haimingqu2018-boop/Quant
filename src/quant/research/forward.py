"""事前登记的前向跟踪：判据先写死，之后只看「有没有越界」，不回头看数据调判据。

登记本身在 `config/research.toml` 的 `[forward_tracking]` 里（读法见 `protocol._load_forward`）。
这里管三件事：

1. 状态文件 `research/forward_tracking.json`：记下当前生效的判据指纹与起算日。
   起算日不是「第一次跑的那天」，而是**判据指纹最后一次变化的那天**——判据一改，之前累计的天数就作废，
   因为按旧判据数出来的「连续第 n 天」在新判据下没有意义。
2. 改判据的唯一入口 `set_registration()`：动 `mu`、`sigma`、`z`、`k` 必须给 `reason`，
   并自动追加一条修订记录（改了什么、为什么、改之前已经看到过什么）。不给理由就拒绝，不静默改。
3. `tracking_status()`：把模拟盘净值序列变成「当前越界第几天、还差几天告警、起算日是哪天」。

`inference.forward_tracking` 才是判据的实现；这里不做任何统计计算，避免两处口径不一致。
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from quant import paths
from quant.research import inference as inf
from quant.research import protocol as rp

# 动了这些就等于换了检验，之前累计的天数全部作废
SENSITIVE = ("mu", "sigma", "z", "k", "n_min", "H", "replay_divergence_log")


class RegistrationLocked(ValueError):
    """想改判据但没写理由。"""


def state_path() -> Path:
    return paths.project_root() / "research" / "forward_tracking.json"


def read_state(path: Path | None = None) -> dict:
    target = path or state_path()
    if not target.exists():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))


def write_state(payload: dict, path: Path | None = None) -> Path:
    target = path or state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _same(a: dict, b: dict) -> bool:
    return {k: a.get(k) for k in SENSITIVE} == {k: b.get(k) for k in SENSITIVE}


def sync_state(
    reg: rp.ForwardTracking | None,
    today: date | None = None,
    path: Path | None = None,
    holdout_start: str | None = None,
) -> dict:
    """让状态文件与配置文件对齐；判据变了就重置起算日并记下变更痕迹。

    返回状态字典。`reg is None`（没登记）时不写状态，返回 `{}`，调用方要明说「未登记，不做跟踪」。
    `holdout_start` 是封存期起点，存入状态文件用于防篡改校验。
    """
    if reg is None:
        return {}
    current = read_state(path)
    stamp = f"{today or date.today():%Y-%m-%d}"
    if current and _same(current.get("signature", {}), reg.signature()):
        # 即使判据没变，也要更新 holdout_start（如果传入了且与记录的不同）
        if holdout_start is not None and current.get("holdout_start") != holdout_start:
            current["holdout_start"] = holdout_start
            write_state(current, path)
        return current
    previous = current.get("signature") if current else None
    # 传入 today 时使用 today，首次生效且没传 today 时使用 registered_at，判据变更时使用 today
    if today is not None:
        start_day = stamp
    elif not current:
        start_day = reg.registered_at
    else:
        start_day = stamp
    payload = {
        "signature": reg.signature(),
        "start_day": start_day,
        "registered_at": reg.registered_at,
        "account": reg.account,
        "changed_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
        "previous_signature": previous,
        "reset_reason": "判据与状态文件不一致，起算日重置为今天" if current else "首次生效",
    }
    if holdout_start is not None:
        payload["holdout_start"] = holdout_start
    # 保留 pending_reset 标记，不被重写抹掉
    if current:
        if "pending_reset" in current:
            payload["pending_reset"] = current["pending_reset"]
        if "pending_reset_field" in current:
            payload["pending_reset_field"] = current["pending_reset_field"]
        # 保留 holdout_start，不被重写抹掉
        if "holdout_start" in current and holdout_start is None:
            payload["holdout_start"] = current["holdout_start"]
    write_state(payload, path)
    return payload


def require_reason(field: str, reason: str) -> None:
    if not (reason or "").strip():
        raise RegistrationLocked(
            f"改 {field} 必须写明理由（--reason）。这条判据是在看到模拟盘结果之前定下的，"
            "看了结果再改它，前向跟踪就不成立"
        )


def set_registration(
    field: str, value, reason: str, config_path: Path | None = None, seen_before: str = ""
) -> str:
    """改登记值：理由必填，改完自动补一条修订记录，起算日由 `sync_state` 在下次运行时重置。

    只有 `SENSITIVE` 里的字段能走这里；其他字段（account、action 之类）不算换检验。
    """
    if field not in SENSITIVE:
        raise ValueError(f"{field} 不是判据字段，不需要走登记修改流程")
    require_reason(field, reason)
    target = config_path or (paths.config_dir() / "research.toml")
    text = target.read_text(encoding="utf-8")
    old = _raw_number(text, field)
    cast = int if field in {"k", "n_min", "H"} else float
    new = cast(value)
    if new == old:
        return f"{field} 本来就是 {new}，没有改"
    text = _replace_number(text, field, new)
    block = (
        f'\n[[forward_tracking.revision]]\n'
        f'date = "{date.today():%Y-%m-%d}"\n'
        f'change = "{field} 由 {old} 改为 {new}"\n'
        f'reason = "{_escape(reason)}"\n'
        f'seen_before = "{_escape(seen_before or f"改之前已经看过模拟盘净值到 {date.today():%Y-%m-%d} 为止的表现。")}"\n'
    )  # fmt: skip
    text = _insert_revision(text, block)
    target.write_text(text, encoding="utf-8")
    # 状态文件里的起算日立刻作废：下次 run-daily 会重新写
    state = read_state()
    if state:
        state["pending_reset"] = True
        state["pending_reset_field"] = field
        write_state(state)
    return f"{field}：{old} → {new}，已写入修订记录；下一次跟踪从修改生效那天重新起算"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _raw_number(text: str, field: str):
    import tomllib

    raw = tomllib.loads(text)
    section = raw.get("forward_tracking")
    if section is None or field not in section:
        raise ValueError(f"配置里找不到 [forward_tracking] 的 {field}")
    return section[field]


def _replace_number(text: str, field: str, value) -> str:
    """只替换 [forward_tracking] 段里那一行的数值，保留行尾注释。"""
    lines = text.splitlines(keepends=True)
    section, replaced = False, 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.startswith("[forward_tracking]")
            continue
        if section and stripped.split(" #")[0].split("=")[0].strip() == field:
            head, _, tail = line.rstrip("\n").partition("=")
            comment = tail.split("#", 1)[1] if "#" in tail else None
            body = f"{head}= {value}"
            lines[i] = (body + f" # {comment.strip()}" if comment else body) + "\n"
            replaced += 1
    if replaced == 0:
        raise ValueError(f"[forward_tracking] 里没有找到 {field} 这一行")
    if replaced > 1:
        raise ValueError(f"{field} 出现了 {replaced} 次，不敢自动改，请手工核对")
    return "".join(lines)


def _insert_revision(text: str, block: str) -> str:
    marker = "# ---------------------------------------------------------------- 修订记录"
    tail = "\n# 前向跟踪登记值的修订记录（由 quant tracking-set 追加）\n"
    if marker in text:
        head, _, rest = text.partition(marker)
        return head + tail + block + marker + rest
    return text + tail + block


# --------------------------------------------------------------------- 状态计算


def daily_log_returns(nav: pd.Series) -> pd.Series:
    """净值序列 → 每日对数收益。判据是对数收益之和写的，不能拿简单收益的复利值去比。

    起点那天没有「前一天」，它不产生收益，也不计入 n：`n` 是起算日之后的交易日数。
    所以这里先算简单收益再去掉第一行，而不是把净值本身当成收益喂给 `log_returns`——
    后者会把 1.0 的净值读成「今天涨了 e−1」，判据从第一天就错。
    """
    if nav.empty:
        raise inf.NotEnoughData("没有净值序列，跟踪不了")
    if nav.isna().any():
        bad = [f"{d:%Y-%m-%d}" for d in nav.index[nav.isna()]]
        raise inf.NotEnoughData(f"净值里有空格子：{bad[:5]}")
    if (nav <= 0).any():
        raise inf.NotEnoughData("净值里有非正数，取不了对数")
    if len(nav) < 2:
        raise inf.NotEnoughData("净值不足两天，一天收益都算不出来")
    simple = daily_returns_from_nav(nav)
    return pd.Series(inf.log_returns(simple.to_numpy(float)), index=simple.index)


def nav_from_returns(returns: pd.Series) -> pd.Series:
    return (1.0 + returns.astype(float)).cumprod()


def tracking_status(
    nav: pd.Series,
    reg: rp.ForwardTracking | None,
    start_day: str | None = None,
    state: dict | None = None,
    today: date | None = None,
    holdout_start: str | None = None,
) -> dict:
    """把净值序列变成跟踪结论。未登记时返回 `registered=False`，调用方必须明写而不是跳过。

    `holdout_start` 是封存期起点，传入后存入状态文件用于防篡改校验。
    """
    if reg is None:
        message = "config/research.toml 没有 [forward_tracking] 段：未登记，不做跟踪"
        return {"registered": False, "n": 0, "headline": message, "message": message}
    # 如果没有传递 today，从 nav 的最后一个日期推断
    if today is None and not nav.empty and isinstance(nav.index, pd.DatetimeIndex):
        today = nav.index[-1].date()
    state = state if state is not None else read_state()
    if not _same(state.get("signature", {}), reg.signature()):
        # 首次生效（state 为空）时不传 today，让 sync_state 用 registered_at；
        # 判据变更时传 today，让 sync_state 用当前交易日重置起算日
        state = sync_state(reg, today=None if not state else today, holdout_start=holdout_start)
    elif holdout_start is not None:
        # 即使判据没变，也要更新 holdout_start（如果传入了且与记录的不同）
        if state.get("holdout_start") != holdout_start:
            state["holdout_start"] = holdout_start
            write_state(state)
    origin = pd.Timestamp(start_day or state.get("start_day") or reg.registered_at)
    if nav.empty:
        # 新建的账户一条净值都还没记：这不是「没越界」，是无从判断，得和后者区分开。
        return _no_sample(
            f"{origin:%Y-%m-%d}", "账户还没有一条净值记录，先跑 run-daily 把净值记上再谈跟踪"
        )
    if not isinstance(nav.index, pd.DatetimeIndex):
        raise inf.NotEnoughData(
            f"净值序列的索引不是交易日（是 {type(nav.index).__name__}），跟踪不了；"
            "跟踪的天数按交易日数，索引必须是日期"
        )
    window = nav[nav.index >= origin]
    # 净值是从起算日重新归一的相对序列；用区间起点作基准，避免把登记之前的涨跌算进来。
    # 起算日本身算第 0 天（它的收益属于登记之前），n 从它的下一个交易日开始数。
    if not window.empty:
        base = window.iloc[0]
        if not base > 0:
            raise inf.NotEnoughData(
                f"起算日 {f'{origin:%Y-%m-%d}'} 的净值是 {base}，归一化之后取不了对数；先查账本"
            )
    if len(window) < 2:
        # 净值只到起算日为止：一个可跟踪的交易日都还没有，跟完全没跑到账的那天是同一件事
        return _no_sample(
            f"{origin:%Y-%m-%d}", f"起算日 {f'{origin:%Y-%m-%d}'} 之后还没有一个交易日，无从判断"
        )
    relative = window / base
    n_days = len(daily_returns_from_nav(relative))
    if n_days < inf.MIN_OBS:
        # 少于 MIN_OBS 天，均值和下界本身就没有意义（inference 的共同下限），只把 n 记下来
        return _no_sample(
            f"{origin:%Y-%m-%d}",
            f"起算日 {f'{origin:%Y-%m-%d}'} 之后只有 {n_days} 个交易日，"
            f"不到 {inf.MIN_OBS} 天算不出界，不判",
            n=n_days,
        )
    logs = daily_log_returns(relative)
    got = inf.forward_tracking(logs.to_numpy(float), reg.mu, reg.sigma, reg.z,
                               k=reg.k, n_min=reg.n_min)  # fmt: skip
    days = list(window.index)[1:]
    alert_day = None
    if got["first_alert_day"] is not None:
        alert_day = f"{days[int(got['first_alert_day']) - 1]:%Y-%m-%d}"
    streak = int(got["streak"][-1]) if len(got["streak"]) else 0
    status = {
        "registered": True,
        "start_day": f"{origin:%Y-%m-%d}",
        "account": reg.account,
        "judged": {name: getattr(reg, name) for name in ("mu", "sigma", "z", "k", "n_min", "H")},
        "n": got["n"],
        "cum_log_return": got["cum"][-1] if got["n"] else None,
        "lower_band": got["lower"][-1] if got["n"] else None,
        "today_breach": bool(got["breach"][-1]) if got["n"] else False,
        "streak": streak,
        "days_to_alert": None if streak >= reg.k else max(reg.k - streak, 0),
        "breach_days": got["breach_days"],
        "first_breach_day": None
        if got["first_breach_day"] is None
        else f"{days[int(got['first_breach_day']) - 1]:%Y-%m-%d}",
        "first_alert_day": alert_day,
        "alert_days": [f"{days[int(d) - 1]:%Y-%m-%d}" for d in got["alert_days"]],
        "insufficient": got["n"] < reg.n_min,
        "action": reg.action,
    }
    status["headline"] = _headline(status, reg)
    return status


def _no_sample(start_day: str, message: str, n: int = 0) -> dict:
    """没有可判的样本时的结论：n、越界计数、各天日期都给成「还没有」的形状，
    而不是缺键——调用方（日报、run-daily）只读 headline 也不会漏，读别的键也不会 KeyError。"""
    return {
        "registered": True,
        "start_day": start_day,
        "n": n,
        "insufficient": True,
        "streak": 0,
        "today_breach": False,
        "breach_days": 0,
        "days_to_alert": None,
        "first_breach_day": None,
        "first_alert_day": None,
        "alert_days": [],
        "cum_log_return": None,
        "lower_band": None,
        "message": message,
        "headline": message,
    }


def _headline(status: dict, reg: rp.ForwardTracking) -> str:
    if status["insufficient"]:
        return (
            f"样本不足（起算日 {status['start_day']} 以来 {status['n']} 个交易日，"
            f"要到 {reg.n_min} 天才下结论），不判"
        )
    if status["streak"] >= reg.k:
        return (
            f"已连续 {status['streak']} 天低于登记的下界，触发了告警；"
            f"首次告警日 {status['first_alert_day'] or '—'}。按登记：{reg.action}"
        )
    if status["today_breach"]:
        return f"今日越界，连续第 {status['streak']} 天（连续 {reg.k} 天才告警）"
    if status["streak"]:
        return f"今日回到区间内之前已连累 {status['streak']} 天"
    return f"在登记区间内；连续越界计数为 0，还差 {reg.k} 天才可能告警"


def replay_alert(paper_returns: pd.Series, replay_returns: pd.Series, tolerance_log: float) -> dict:
    """模拟盘与重放的累计对数差。差异本身不是策略失效，是「跑的东西和研究的东西不是一回事」。"""
    joined = pd.concat([paper_returns.rename("paper"), replay_returns.rename("replay")], axis=1)
    missing = joined[joined.isna().any(axis=1)]
    if not missing.empty:
        return {
            "comparable": False,
            "message": f"有 {len(missing)} 天只有一边有收益，比不了："
            f"{[f'{d:%Y-%m-%d}' for d in missing.index[:5]]}",
        }
    diff = pd.Series(
        inf.log_returns(joined["paper"].to_numpy(float))
        - inf.log_returns(joined["replay"].to_numpy(float)),
        index=joined.index)  # fmt: skip
    cum = float(diff.sum())
    worst_day, worst_diff = None, None
    if len(diff):
        peak = diff.abs().idxmax()
        worst_day, worst_diff = f"{pd.Timestamp(peak):%Y-%m-%d}", float(diff.loc[peak])
    over = abs(cum) > tolerance_log
    return {
        "comparable": True,
        "days": int(len(joined)),
        "cum_log_diff": cum,
        "paper_cum_log": float(inf.log_returns(joined["paper"].to_numpy(float)).sum()),
        "replay_cum_log": float(inf.log_returns(joined["replay"].to_numpy(float)).sum()),
        "tolerance_log": tolerance_log,
        "worst_day": worst_day,
        "worst_day_diff": worst_diff,
        "alert": over,
        "message": (
            f"重放 {len(joined)} 天：模拟盘累计 {cum_headline(joined['paper'])}，"
            f"重放累计 {cum_headline(joined['replay'])}，差 {cum:+.4%}（对数）；"
            f"容差 {tolerance_log:.4%}。"
            + ("已超过容差：先查成交、行情、参数，别先改判据" if over else "在容差内")
        ),
    }


def cum_headline(returns: pd.Series) -> str:
    return f"{math.expm1(float(np.log1p(returns.to_numpy(float)).sum())):+.2%}"


def daily_returns_from_nav(nav: pd.Series) -> pd.Series:
    """净值序列 → 逐日简单收益（丢掉没有「前一天」的起点行）。

    `replay_alert` 吃的是简单收益，不是净值：直接喂净值会把起点那天当成一次暴涨。
    这个转换只在这里写一份，谁都不许再手抄一遍。
    """
    return nav.astype(float).pct_change(fill_method=None).iloc[1:]


def replay_divergence(frame: pd.DataFrame, tolerance_log: float) -> dict:
    """`ledger.replay_nav` 的两列净值 → 累计对数偏离。

    净值是水平量，判偏离要用逐日收益；先差分再取对数，起点那天不参与。
    """
    simple = daily_returns_from_nav(frame["journal"])
    return replay_alert(simple, daily_returns_from_nav(frame["replay"]), tolerance_log)


def account_nav(name: str) -> pd.Series:
    """账户日志里的逐日净值（索引是交易日）。空账户给一个空的日期索引，不给 None。"""
    from quant.paper import ledger

    entries = ledger.read_journal(name)
    return pd.Series(
        [float(e["record"]["nav"]) for e in entries],
        index=pd.DatetimeIndex([pd.Timestamp(e["date"]) for e in entries]),
        name="nav",
    )


def daily_tracking(name: str, market: object | None = None, switches: dict | None = None) -> dict:
    """`run-daily` 用的入口：把某个账户今天的日志变成一句能念出来的跟踪结论。

    对 `quant.paper` 的依赖全部放在函数体里：没有账本的环境（纯研究、单测）也能导入本模块。

    三件事分开说清，谁都不替代谁：
    - 判据有没有登记（没登记也要在日报里出现这一句，不能沉默跳过）；
    - 登记的是哪个账户——判据只对它成立，别的账户只报净值，不下「越界」的结论；
    - 重放偏离：策略赚钱与否由上面的判据管，这里管「跑的是不是研究的那个东西」，两者不可混。
    """
    protocol = rp.load_protocol()
    reg = protocol.forward
    if reg is None:
        return tracking_status(account_nav(name), None)
    nav = account_nav(name)
    # 从净值序列的最后一个日期推断"今天"的交易日
    today = nav.index[-1].date() if not nav.empty else None
    holdout_start = f"{protocol.holdout_start:%Y-%m-%d}"
    state = sync_state(reg, today=today, holdout_start=holdout_start)
    status = tracking_status(nav, reg, state=state, today=today, holdout_start=holdout_start)
    status["tracking_account"] = reg.account
    if name != reg.account:
        status["applies"] = False
        status["headline"] = (
            f"前向跟踪的判据登记在账户「{reg.account}」上，{name} 不是它——"
            f"这里只记净值，不下越界结论（要跟踪 {name} 就改 config/research.toml 的 account）"
        )
    else:
        status["applies"] = True
    if switches and (switches.get("frozen") or not switches.get("signal")):
        # 关闭期间不出信号，持仓照常估值：净值会动但不是策略选的。这段日子既不能踢出样本
        # （区间不再连续，界就没有意义），也不能当作策略表现，只能在结论里点明。
        status["idle"] = True
        status["headline"] += "；今天量化是关着的，这段净值不是策略做出来的，别拿它当越界证据"
    if market is not None and status.get("n"):
        from quant.paper import ledger

        try:
            status["replay"] = replay_divergence(
                ledger.replay_nav(name, market), reg.replay_divergence_log
            )
        except Exception as exc:  # noqa: BLE001 重放比不了不能把跟踪整段带走，单独说明
            status["replay"] = {
                "comparable": False,
                "message": f"重放偏离比不了：{type(exc).__name__}: {exc}",
            }
    return status

"""数据校验：决定当天的数据能不能用来算信号。

返回的问题分两级：error 表示当天流程必须停下，不产生信号；warning 只进日报。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.config import Universe
from quant.data import actions, adjudicate, calendar, curate, health, overrides, store


@dataclass(frozen=True)
class Problem:
    level: str  # error | warning
    subject: str
    message: str

    def __str__(self) -> str:
        return f"[{'错误' if self.level == 'error' else '提醒'}] {self.subject}：{self.message}"


def has_errors(problems: list[Problem]) -> bool:
    return any(p.level == "error" for p in problems)


def validate(
    universe: Universe,
    asof: date,
    failures: dict[str, dict[str, int | str]] | None = None,
    recent_days: int = 250,
) -> list[Problem]:
    problems: list[Problem] = []

    def add(level: str, subject: str, message: str) -> None:
        problems.append(Problem(level, subject, message))

    try:
        expected = calendar.latest_trading_day(asof)
        days = calendar.trading_days(end=expected)
    except calendar.CalendarError as exc:
        return [Problem("error", "交易日历", str(exc))]
    recent_start = days[-recent_days] if len(days) > recent_days else days[0]

    for symbol in [*universe.symbols, universe.benchmark]:
        is_benchmark = symbol == universe.benchmark
        level = "warning" if is_benchmark else "error"
        frame = curate.read_curated(symbol, only_ok=False)
        frame = frame[frame["date"] <= expected]
        if frame.empty:
            add(level, symbol, "清洗层没有数据")
            continue
        ok = frame[frame["status"] == curate.OK]
        last = frame["date"].max()
        if last < expected:
            # 缺的这几天如果 BaoStock 明确标为停牌，就不是数据问题
            gap = days[days > last]
            halted = store.read_reference("suspended", symbol)
            halted_days = set(halted["date"]) if halted is not None else set()
            if len(gap) and all(d in halted_days for d in gap):
                add(
                    "warning",
                    symbol,
                    f"{gap[0]:%Y-%m-%d} 起停牌，最后一个有行情的交易日是 {last:%Y-%m-%d}",
                )
            else:
                add(level, symbol, f"数据只到 {last:%Y-%m-%d}，应当到 {expected:%Y-%m-%d}")
        else:
            today = frame[frame["date"] == expected].iloc[0]
            if today["status"] != curate.OK:
                stamp = f"{expected:%Y-%m-%d}"
                # 第 9 轮：--set / --as-suspended 裁决已经参与今天的计算（market.py 的 keep_rescued），
                # 这里再按"未获来源确认"报 error 就等于把人工裁决这条路堵死：来源一直对不上的日子
                # 正是 override 存在的理由。降级成 warning，并写明依据哪条裁决。
                rescue = [r for r in overrides.active_overrides(symbol) if r.date == stamp]
                if rescue:
                    add(
                        "warning",
                        symbol,
                        f"{stamp} 没有多数来源确认（{today['status']}，"
                        f"{int(today['n_sources'])} 个来源），已按人工裁决计算："
                        + "、".join(overrides.describe(r) for r in rescue),
                    )
                else:
                    add(
                        level,
                        symbol,
                        f"{expected:%Y-%m-%d} 的数据未获确认（{today['status']}，"
                        f"{int(today['n_sources'])} 个来源，{int(today['n_agree'])} 个一致）",
                    )
        rescued = {
            record.day()
            for record in overrides.active_overrides(symbol)
            if record.kind == overrides.KIND_FIELD
        }
        pending = frame[
            (frame["status"] != curate.OK)
            & (frame["date"] < expected)
            & ~frame["date"].isin(rescued)
        ]
        recent_pending = pending[pending["date"] >= recent_start]
        if len(recent_pending):
            sample = "、".join(d.strftime("%Y-%m-%d") for d in recent_pending["date"].tail(3))
            add(
                "warning",
                symbol,
                f"近 {recent_days} 个交易日里有 {len(recent_pending)} 天待查：{sample}",
            )
        if len(pending) > len(recent_pending):
            add("warning", symbol, f"更早的历史里有 {len(pending) - len(recent_pending)} 天待查")

        if len(ok):
            span = days[(days >= ok["date"].min()) & (days <= expected)]
            missing = span.difference(pd.DatetimeIndex(frame["date"]))
            # BaoStock 明确标为停牌的日子不是数据问题，不必每天提醒
            halted = store.read_reference("suspended", symbol)
            if halted is not None:
                missing = missing.difference(pd.DatetimeIndex(halted["date"]))
            if len(missing):
                sample = "、".join(d.strftime("%Y-%m-%d") for d in missing[-3:])
                add(
                    "warning",
                    symbol,
                    f"上市以来有 {len(missing)} 个交易日既没有行情、也没有停牌记录：{sample}",
                )

        if is_benchmark:
            continue
        instrument = universe.instruments[symbol]
        events = actions.read_actions(symbol)
        events = events[events["ex_date"] <= expected]
        unresolved = events[events["status"] != actions.OK]
        if len(unresolved):
            sample = "、".join(d.strftime("%Y-%m-%d") for d in unresolved["ex_date"].tail(3))
            add("error", symbol, f"有 {len(unresolved)} 条除权除息记录未获确认：{sample}")
        if len(ok) >= 2 and ok["date"].iloc[-1] == expected:
            previous, current = ok.iloc[-2], ok.iloc[-1]
            # 上一根行情之后、今天及以前有除权除息时，价格变动不能按涨跌幅限制来判断
            # （除权日停牌、之后复牌的情况也算在内）
            since = events[(events["ex_date"] > previous["date"]) & (events["ex_date"] <= expected)]
            if since.empty:
                change = current["close"] / previous["close"] - 1
                limit = instrument.limit_pct(expected.date())
                if abs(change) > limit + 0.002:
                    add(
                        "error",
                        symbol,
                        f"当日涨跌幅 {change:.2%} 超过涨跌幅限制 {limit:.0%}，数据可疑",
                    )

        if failures is not None:
            failed = {k for k, v in failures.get(symbol, {}).items() if isinstance(v, str)}
            if {"tdx_xdxr", "baostock_preclose"} <= failed:
                add("error", symbol, "除权除息的两个来源今天都没取到，无法判断当天是否有除权除息")
            elif failed:
                add("warning", symbol, "配套数据来源未取到：" + "、".join(sorted(failed)))

    # 数据源健康度检查。阈值读 config/data_health.toml：能写却改了不生效，等于给了个假旋钮；
    # 原先这里硬编码 0.95 与 5 天，而 `SourceHealth.healthy`（fetch 阶段的 sources_unhealthy、
    # 驾驶舱用的）读的是同一份配置里的 0.95 与 3 天——同一个数字两套标准。
    # 检查本身出错要留一条痕：原来是光秃秃的 `pass`，坏了半年没人知道（同第 9 轮 versions.record_run）。
    try:
        thresholds = health.health_config()
        health_report = health.check_all_sources([*universe.symbols, universe.benchmark], asof)
        for source_name, source_h in health_report.items():
            if source_h.completeness < thresholds["min_completeness"]:
                add(
                    "warning",
                    source_name,
                    f"数据完整度 {source_h.completeness:.1%}"
                    f"（低于 {thresholds['min_completeness']:.0%}）",
                )
            if source_h.staleness_days > thresholds["max_staleness_days"]:
                add(
                    "warning",
                    source_name,
                    f"数据已 {source_h.staleness_days} 天未更新"
                    f"（超过 {thresholds['max_staleness_days']} 天）",
                )
    except Exception as exc:  # noqa: BLE001 健康检查失败不阻断流程，但要留下痕迹
        add("warning", "数据源健康度", f"健康检查没跑成：{type(exc).__name__}: {exc}"[:200])

    # 人工裁决检查：如果有未解决的裁决，提醒用户
    try:
        pending_adjudications = [a for a in adjudicate.list_adjudications() if not a.superseded]
        if pending_adjudications:
            sample = "、".join(a.key for a in pending_adjudications[:3])
            add(
                "warning",
                "人工裁决",
                f"有 {len(pending_adjudications)} 条未撤销的裁决：{sample}",
            )
    except Exception as exc:  # noqa: BLE001 不阻断流程，但要留痕（同上面的健康检查）
        add("warning", "人工裁决", f"裁决记录没读成：{type(exc).__name__}: {exc}"[:200])

    # 第 8 轮的 data-override：这类裁决真的参与计算，日报里必须说清今天被谁改过
    try:
        effective = overrides.active_overrides()
        expected_stamp = f"{expected:%Y-%m-%d}"
        recent = [r for r in effective if r.date >= f"{recent_start:%Y-%m-%d}"]
        if recent:
            sample = "、".join(overrides.describe(r) for r in recent[:3])
            more = f"（近 {recent_days} 个交易日共 {len(recent)} 条）" if len(recent) > 3 else ""
            add(
                "warning",
                "人工裁决（override）",
                f"这些改动已生效并参与了今天的计算：{sample}{more}",
            )
        today = [r for r in effective if r.date == expected_stamp]
        if any(r.kind == overrides.KIND_SUSPENDED for r in today):
            add(
                "warning",
                "人工裁决（override）",
                f"{expected:%Y-%m-%d} 被人工标记为停牌，该日不产生行情",
            )
    except Exception as exc:  # noqa: BLE001 不阻断流程，但坏了不能无声（同上）
        add(
            "warning",
            "人工裁决（override）",
            f"override 记录没读成：{type(exc).__name__}: {exc}"[:200],
        )

    return problems

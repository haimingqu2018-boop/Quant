"""每日数据更新：原始层 → 清洗层 → 除权除息表。

每一步都可以重复执行，结果只取决于当时各来源返回的内容。单个来源失败不会中断整体，
但会如实记在结果里，由校验环节决定当天能不能继续往下走。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from quant import paths
from quant.config import Universe
from quant.data import actions, calendar, curate, financials, store
from quant.data.sources import bao, tdx_package, tdx_xdxr, web
from quant.data.symbols import Symbol


@dataclass
class UpdateReport:
    calendar: dict | str = ""
    fetched: dict[str, dict[str, int | str]] = field(
        default_factory=dict
    )  # 证券 → 来源 → 行数或错误
    references: dict[str, dict[str, int | str]] = field(default_factory=dict)
    curated: dict[str, curate.CurateReport] = field(default_factory=dict)
    actions: dict[str, dict[str, int]] = field(default_factory=dict)
    revisions: dict[str, int] = field(default_factory=dict)  # 「证券 来源」→ 被来源改写的历史行数
    package: str = ""

    @property
    def failures(self) -> list[str]:
        out = []
        if isinstance(self.calendar, str) and self.calendar:
            out.append(f"交易日历：{self.calendar}")
        for group in (self.fetched, self.references):
            for symbol, sources in group.items():
                out += [f"{symbol} {s}：{v}" for s, v in sources.items() if isinstance(v, str)]
        return out


def securities_path():
    return paths.curated_dir() / "securities.parquet"


def _attempt(call, *args) -> int | str:
    try:
        return int(call(*args))
    except Exception as exc:  # noqa: BLE001 单个来源失败要记下来而不是中断
        return f"{type(exc).__name__}: {str(exc)[:160]}"


def _save_daily(name: str, fetch, symbol: Symbol, kind: str, revisions: dict) -> int:
    frame = fetch(symbol, kind)
    revised = store.write_daily_tracked(frame, name, str(symbol))
    if revised:
        revisions[f"{symbol} {name}"] = revised
    return len(frame)


def _save_reference(name: str, symbol: Symbol, fetch) -> int:
    frame = fetch(symbol)
    store.write_reference(name, str(symbol), frame)
    return len(frame)


def update_raw(universe: Universe, report: UpdateReport, use_package: bool = True) -> None:
    targets = [
        (Symbol.parse(s), universe.kind_of(s)) for s in [*universe.symbols, universe.benchmark]
    ]
    tradable = [(s, k) for s, k in targets if k != "index"]
    try:
        package = tdx_package.latest_package() if use_package else None
        report.package = package.name if package else "未使用"
    except FileNotFoundError:
        package, report.package = None, "本地没有日线包"

    def refs(symbol: Symbol) -> dict[str, int | str]:
        return report.references.setdefault(str(symbol), {})

    # BaoStock 登录：失败时不中断整个流程，只记 error 告警、跳过该来源，其余来源照常。
    # 参见 docs/开发状态.md W2：2026-11-24 实测两次登录失败把整次 run-daily 停在取数环节。
    bao_session_cm = bao.session()
    bao_login_error: Exception | None = None
    try:
        bs = bao_session_cm.__enter__()
    except Exception as exc:  # noqa: BLE001
        bs = None
        bao_login_error = exc
        error_msg = f"{type(exc).__name__}: {str(exc)[:160]}"
        from quant.ops.alerts import raise_alert

        raise_alert(
            level="error",
            source="data.update",
            key=f"baostock_login_failed/{exc.__class__.__name__}",
            title="BaoStock 登录失败",
            body=error_msg,
        )

    try:

        def bao_daily(symbol: Symbol, kind: str) -> pd.DataFrame:
            # 同一次查询顺带得到前收盘价序列，用来核对除权除息
            frame, preclose, suspended = bao.fetch_daily_and_preclose(symbol, kind, bs)
            if kind != "index":
                store.write_reference("preclose", str(symbol), preclose)
                store.write_reference("suspended", str(symbol), suspended)
                refs(symbol)["baostock_preclose"] = len(preclose)
            return frame

        rev = report.revisions
        for symbol, kind in targets:
            result: dict[str, int | str] = {}
            if package is not None:
                result["tdx"] = _attempt(
                    _save_daily, "tdx", tdx_package.fetch_daily, symbol, kind, rev
                )
            result["sina"] = _attempt(_save_daily, "sina", web.fetch_daily_sina, symbol, kind, rev)
            result["tencent"] = _attempt(
                _save_daily, "tencent", web.fetch_daily_tencent, symbol, kind, rev
            )
            if kind != "cbond":
                if bs is not None:
                    result["baostock"] = _attempt(
                        _save_daily, "baostock", bao_daily, symbol, kind, rev
                    )
                    if isinstance(result["baostock"], str) and kind != "index":
                        refs(symbol)["baostock_preclose"] = result["baostock"]
                else:
                    # BaoStock 登录失败：该来源本次不可用，如实记录而不是掩盖成"数据正常"。
                    error_text = (
                        f"ConnectionError: BaoStock 登录失败，本次不可用"
                        f"（{type(bao_login_error).__name__}: {str(bao_login_error)[:80]}）"
                        if bao_login_error is not None
                        else "ConnectionError: BaoStock 登录失败，本次不可用"
                    )
                    result["baostock"] = error_text
                    if kind != "index":
                        refs(symbol)["baostock_preclose"] = error_text
            report.fetched[str(symbol)] = result

        if bs is not None:
            try:
                basic = bao.fetch_basic([s for s, _ in targets], bs)
                if len(basic):
                    store.write_frame(basic, securities_path())
            except Exception as exc:  # noqa: BLE001
                report.references.setdefault("*", {})["baostock_basic"] = (
                    f"{type(exc).__name__}: {exc}"
                )
    finally:
        if bs is not None:
            with contextlib.suppress(Exception):
                bao_session_cm.__exit__(None, None, None)

    try:
        with tdx_xdxr.Client() as client:
            for symbol, _ in tradable:
                refs(symbol)["tdx_xdxr"] = _attempt(_save_reference, "xdxr", symbol, client.fetch)
    except Exception as exc:  # noqa: BLE001 连不上服务器时各证券都记一条
        for symbol, _ in tradable:
            refs(symbol)["tdx_xdxr"] = f"{type(exc).__name__}: {str(exc)[:120]}"

    for symbol, kind in tradable:
        if kind == "fund":
            refs(symbol)["sina_dividend"] = _attempt(
                _save_reference, "dividend_sina", symbol, web.fetch_fund_dividend_sina
            )


def build_curated(universe: Universe, report: UpdateReport) -> None:
    days = calendar.load()
    for symbol in [*universe.symbols, universe.benchmark]:
        report.curated[symbol] = curate.curate_symbol(symbol, days, universe.kind_of(symbol))
    for symbol in universe.symbols:
        bars = curate.read_curated(symbol)
        if bars.empty:
            continue
        frame = actions.build_actions(
            symbol,
            bars["date"].min(),
            store.read_reference("xdxr", symbol),
            store.read_reference("preclose", symbol),
            store.read_reference("dividend_sina", symbol),
            days,
            pd.DatetimeIndex(curate.read_curated(symbol, only_ok=False)["date"]),
        )
        store.write_frame(frame, actions.actions_path(symbol))
        report.actions[symbol] = {
            "ok": int((frame["status"] == actions.OK).sum()),
            "pending": int((frame["status"] == actions.PENDING).sum()),
        }

    # 更新财务数据（只更新股票，不含 ETF 和可转债）
    stock_symbols = [s for s in universe.symbols if universe.kind_of(s) == "stock"]
    if stock_symbols:
        try:
            count = financials.update_financials(stock_symbols)
            report.curated["*financials"] = curate.CurateReport(
                symbol="*financials", rows=count
            )
        except Exception as exc:  # noqa: BLE001 财务数据更新失败不影响其他数据
            report.curated["*financials"] = curate.CurateReport(
                symbol="*financials", rows=0
            )
            report.references.setdefault("*", {})["financials"] = (
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )


def update_all(universe: Universe, fetch: bool = True, use_package: bool = True) -> UpdateReport:
    report = UpdateReport()
    if fetch:
        try:
            report.calendar = calendar.refresh()
        except Exception as exc:  # noqa: BLE001 日历更新失败时沿用旧日历，由校验判断是否够用
            report.calendar = f"{type(exc).__name__}: {str(exc)[:160]}"
        update_raw(universe, report, use_package)
    build_curated(universe, report)
    return report


def securities() -> pd.DataFrame:
    target = securities_path()
    if not target.exists():
        return pd.DataFrame(columns=["symbol", "name", "list_date", "delist_date"])
    return pd.read_parquet(target)


def last_expected_bar(asof: date) -> pd.Timestamp:
    return calendar.latest_trading_day(asof)

"""调仓清单与下单前检查。

清单是给人看的：次日开盘前照着它在券商 App 或客户端里手动下单。系统不连接任何交易接口。
"""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from quant import paths
from quant.backtest import rules
from quant.backtest.account import Account, Order
from quant.config import ConfigError, Universe
from quant.data import store
from quant.market import Action, MarketData


@dataclass(frozen=True)
class RiskLimits:
    trading_enabled: bool
    max_order_amount: float
    max_orders: int
    max_drawdown_pause: float
    cash_tolerance: float
    max_order_pct: float = 1.0  # 单笔委托金额占总资产的上限；1.0 即不限制
    max_turnover_pct: float = 2.0  # 一张清单买卖金额合计占总资产的上限；2.0 即不限制


def _risk_file(path: Path | None) -> dict:
    with open(path or paths.config_dir() / "risk.toml", "rb") as handle:
        return tomllib.load(handle)


def load_overlay(path: Path | None = None) -> dict:
    """risk.toml 的 [overlay] 段：新建账户时抄进账户配置的风险覆盖层规则。没有这一段就是全部不启用。"""
    from quant.risk import overlay as risk_overlay

    raw = _risk_file(path).get("overlay", {})
    try:
        return risk_overlay.from_dict(raw).to_dict()
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"risk.toml 的 [overlay] 有错：{exc}") from None


def load_risk(path: Path | None = None) -> RiskLimits:
    raw = _risk_file(path)
    try:
        limits = RiskLimits(
            trading_enabled=raw["trading_enabled"],
            max_order_amount=float(raw["max_order_amount"]),
            max_orders=int(raw["max_orders"]),
            max_drawdown_pause=float(raw["max_drawdown_pause"]),
            cash_tolerance=float(raw["cash_tolerance"]),
            max_order_pct=float(raw.get("max_order_pct", 1.0)),
            max_turnover_pct=float(raw.get("max_turnover_pct", 2.0)),
        )
    except KeyError as exc:
        raise ConfigError(f"risk.toml 缺少 {exc}") from None
    if not isinstance(limits.trading_enabled, bool):
        raise ConfigError("trading_enabled 应是 true 或 false")
    if not 0 < limits.max_drawdown_pause < 1:
        raise ConfigError("max_drawdown_pause 应在 0 到 1 之间")
    if not 0 < limits.max_order_pct <= 1 or not 0 < limits.max_turnover_pct <= 2:
        raise ConfigError("max_order_pct 应在 0 到 1 之间，max_turnover_pct 应在 0 到 2 之间")
    return limits


@dataclass
class TicketLine:
    symbol: str
    name: str
    side: str
    quantity: int
    reference_price: float  # 信号日收盘价
    limit_price: float  # 建议的限价
    amount: float  # 按限价估算的金额
    note: str = ""


@dataclass
class Ticket:
    account: str
    signal_date: str
    trade_date: str
    lines: list[TicketLine] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)  # 不出清单的原因；非空时 lines 只供参考
    warnings: list[str] = field(default_factory=list)

    @property
    def actionable(self) -> bool:
        return bool(self.lines) and not self.blocked

    def to_dict(self) -> dict:
        return asdict(self)


def upcoming_actions(
    market: MarketData, symbol: str, signal_day: pd.Timestamp, trade_day: pd.Timestamp
) -> list[Action]:
    """执行日开盘时会生效的除权除息：除权日在最后一根行情之后、不晚于执行日的全部事件。

    包括除权日停牌、要等复牌才生效的那些。已确认的事件取自行情对象；执行日当天的事件这时还无法确认
    （要等当天的前收盘价来核对），取自通达信的原始记录。按除权日升序。
    """
    last = market.last_bar_date(symbol, signal_day)
    if last is None:
        return []
    found = {e.ex_date: e for e in market.pending_actions(symbol, signal_day, trade_day)}
    raw = store.read_reference("xdxr", symbol)
    if raw is not None:
        for event in raw[(raw["ex_date"] > last) & (raw["ex_date"] <= trade_day)].itertuples():
            ratio = float(event.split_ratio) * (1.0 + float(event.bonus_ratio))
            found.setdefault(
                pd.Timestamp(event.ex_date),
                Action(pd.Timestamp(event.ex_date), float(event.cash_per_share), ratio),
            )
    return [found[day] for day in sorted(found)]


def build_ticket(
    account_name: str,
    account: Account,
    orders: list[Order],
    market: MarketData,
    universe: Universe,
    limits: RiskLimits,
    signal_day: pd.Timestamp,
    trade_day: pd.Timestamp,
    nav_history: pd.Series,
    names: dict[str, str] | None = None,
    price_band: float = 0.02,
    sell_band: float | None = None,
    equity: float | None = None,
) -> Ticket:
    """price_band、sell_band 取账户自己的撮合设定。清单上的限价和数量与撮合用同一套算法：

    参考价按执行日生效的除权除息逐个调整，当天有份额折算时委托数量也先折算。
    """
    names = names or {}
    ticket = Ticket(account_name, f"{signal_day:%Y-%m-%d}", f"{trade_day:%Y-%m-%d}")
    sells = buys = 0.0
    for order in sorted(orders, key=lambda o: (o.side != rules.SELL, o.symbol)):
        instrument = universe.instruments[order.symbol]
        close = market.last_close(order.symbol, signal_day)
        if close is None:
            ticket.blocked.append(f"{order.symbol} 没有可用的收盘价")
            continue
        note = []
        events = upcoming_actions(market, order.symbol, signal_day, trade_day)
        reference = rules.chained_reference(close, events)
        ratio = 1.0
        for event in events:
            ratio *= event.split_ratio
        quantity, held = order.quantity, account.shares(order.symbol)
        if events:
            note.append("当天除权除息，限价已按除权后的参考价计算")
            ticket.warnings.append(
                f"{order.symbol} 在 {trade_day:%Y-%m-%d} 开盘时有除权除息生效，下单前核对持仓和价格"
            )
        if ratio != 1.0:
            lot = rules.lot_size(instrument.kind, order.symbol[:6])
            held = rules.scale_shares(held, ratio)
            quantity = (
                held if order.close_position
                else rules.scale_order_quantity(order.quantity, ratio, lot)
            )  # fmt: skip
            note.append(f"份额折算（比例 {ratio:g}），数量已折算，折算前是 {order.quantity:,}")
            if quantity <= 0:
                ticket.warnings.append(f"{order.symbol} 的委托折算后不足一手，作废")
                continue
        _, _, sell_floor, buy_cap = rules.order_limits(
            reference,
            instrument.limit_pct(trade_day.date()),
            instrument.kind,
            price_band,
            sell_band,
        )
        if order.side == rules.BUY:
            price = buy_cap
            amount = rules.round_money(quantity * price)
            buys += amount
            note.append("开盘价高于限价就不买，顺延")
        else:
            price = sell_floor
            amount = rules.round_money(quantity * reference)  # 卖出按参考价估算金额
            sells += amount
            if sell_band is None:
                note.append("按开盘价卖出，限价填的是跌停价")
            if quantity > held:
                ticket.blocked.append(f"{order.symbol} 要卖 {quantity}，账面只有 {held}")
        if order.close_position:
            note.append("清仓，含不足一手的零头")
        if order.created != ticket.signal_date:
            note.append(f"{order.created} 的委托顺延至今")
        if amount > limits.max_order_amount:
            ticket.blocked.append(
                f"{order.symbol} 的委托金额 {amount:,.0f} 元超过单笔上限 {limits.max_order_amount:,.0f} 元"
            )
        ticket.lines.append(
            TicketLine(order.symbol, names.get(order.symbol, ""), order.side, quantity,
                       close, price, amount, "；".join(note))
        )  # fmt: skip

    if not limits.trading_enabled:
        ticket.blocked.append("出清单的开关处于关闭状态（config/risk.toml 的 trading_enabled）")
    if equity:
        # 单笔和整张清单占总资产的比例。总资产取信号日收盘后的数。
        # 取默认值（1.0、2.0）时不检查：买入金额按限价估算，满仓买一只本来就会略高于总资产
        for line in ticket.lines:
            if limits.max_order_pct < 1 and line.amount > limits.max_order_pct * equity + 1e-6:
                ticket.blocked.append(
                    f"{line.symbol} 的委托金额 {line.amount:,.0f} 元超过总资产的 {limits.max_order_pct:.0%}"
                )
        turnover = sum(line.amount for line in ticket.lines)
        if limits.max_turnover_pct < 2 and turnover > limits.max_turnover_pct * equity + 1e-6:
            ticket.blocked.append(
                f"清单买卖金额合计 {turnover:,.0f} 元超过总资产的 {limits.max_turnover_pct:.0%}"
            )
    if len(ticket.lines) > limits.max_orders:
        ticket.blocked.append(f"委托笔数 {len(ticket.lines)} 超过上限 {limits.max_orders}")
    if len(nav_history) > 1:
        drawdown = float(nav_history.iloc[-1] / nav_history.max() - 1)
        if drawdown < -limits.max_drawdown_pause:
            ticket.blocked.append(
                f"净值从最高点回撤 {drawdown:.1%}，超过停止条件 {limits.max_drawdown_pause:.0%}，"
                "需要你人工决定是否继续"
            )
    # 按最不利的价格（买入都按限价成交）估算，买入金额不应超过现金加卖出所得
    if buys > account.cash + sells + 1e-6:
        ticket.warnings.append(
            f"若全部按限价成交，买入需要 {buys:,.0f} 元，现金加卖出所得约 {account.cash + sells:,.0f} 元。"
            "开盘价高于信号日收盘价时请相应减少买入数量。"
        )
    return ticket


def write_ticket(ticket: Ticket, folder: Path) -> Path:
    """写成 CSV，方便对照着下单。带 BOM 的 UTF-8，Excel 能直接打开。"""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{ticket.trade_date}.csv"
    frame = pd.DataFrame(
        [
            {
                "交易日": ticket.trade_date,
                "证券代码": line.symbol[:6],
                "证券名称": line.name,
                "方向": "买入" if line.side == rules.BUY else "卖出",
                "数量": line.quantity,
                "信号日收盘价": line.reference_price,
                "建议限价": line.limit_price,
                "估算金额": line.amount,
                "备注": line.note,
            }
            for line in ticket.lines
        ]
    )
    frame.to_csv(target, index=False, encoding="utf-8-sig")
    return target

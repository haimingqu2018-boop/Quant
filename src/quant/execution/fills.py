"""成交导入与对账。

成交来自券商客户端导出的当日成交明细，或者手工逐笔录入。各券商、各版本客户端导出的列名不一样，
这里按常见的列名别名去认；认不出来时报错并列出实际的列名，不做猜测。
平安证券客户端实际导出的格式没有拿到样本核对过，第一次使用时要对照检查。
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import pandas as pd

from quant.backtest import rules
from quant.backtest.account import Account, Fill, Order
from quant.config import CostModel, Universe
from quant.data.symbols import Symbol
from quant.market import MarketData

ALIASES = {
    "date": ("成交日期", "日期", "交易日期", "date"),
    "symbol": ("证券代码", "代码", "symbol", "code"),
    "side": ("操作", "买卖标志", "买卖方向", "委托方向", "方向", "交易类别", "side"),
    "quantity": ("成交数量", "数量", "quantity", "qty"),
    "price": ("成交均价", "成交价格", "成交价", "均价", "price"),
    "amount": ("成交金额", "金额", "amount"),
    "commission": ("手续费", "佣金", "commission"),
    "stamp_duty": ("印花税", "stamp_duty"),
    "transfer_fee": ("过户费", "transfer_fee"),
    "other_fee": ("其他杂费", "其他费用", "规费", "other_fee"),
}


class FillImportError(ValueError):
    pass


def _read_table(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in (".xls", ".xlsx"):
        return pd.read_excel(path, dtype=str)
    last: Exception | None = None
    for encoding in ("utf-8-sig", "gbk", "utf-16"):
        for separator in (",", "\t"):
            try:
                frame = pd.read_csv(path, dtype=str, encoding=encoding, sep=separator)
                if len(frame.columns) > 2:
                    return frame
            except (UnicodeError, pd.errors.ParserError) as exc:
                last = exc
    raise FillImportError(f"读不出 {path.name} 的内容：{last}")


def _column(frame: pd.DataFrame, key: str, required: bool) -> str | None:
    lookup = {str(c).strip().lower(): c for c in frame.columns}
    for alias in ALIASES[key]:
        if alias.lower() in lookup:
            return lookup[alias.lower()]
    if required:
        raise FillImportError(
            f"成交文件里找不到表示「{ALIASES[key][0]}」的列。实际的列：{list(frame.columns)}"
        )
    return None


def _side(text: str) -> str:
    """认得「买入」「证券卖出」这类中文写法，以及 buy / sell / B / S。"""
    value = str(text).strip().lower()
    selling = "卖" in value or value in ("sell", "s")
    buying = "买" in value or value in ("buy", "b")
    if selling == buying:  # 都不像，或者两个字都出现
        raise FillImportError(f"认不出买卖方向：{text!r}")
    return rules.SELL if selling else rules.BUY


def _number(value: object) -> float:
    text = str(value).replace(",", "").strip()
    return float(text) if text and text.lower() != "nan" else 0.0


def parse_fills(path: Path, day: pd.Timestamp, universe: Universe) -> list[dict]:
    """读入一个成交文件，只取 day 当天、标的池内的成交。返回逐笔明细（未合并）。"""
    frame = _read_table(path)
    columns = {key: _column(frame, key, key in ("symbol", "side", "quantity", "price"))
               for key in ALIASES}  # fmt: skip
    rows, skipped = [], []
    for _, row in frame.iterrows():
        code = str(row[columns["symbol"]]).strip().split(".")[0].zfill(6)
        if not code.isdigit():
            continue  # 合计行之类
        if columns["date"] is not None:
            when = pd.to_datetime(str(row[columns["date"]]).strip(), errors="coerce")
            if pd.isna(when) or when.normalize() != day:
                continue
        try:
            symbol = str(Symbol.parse(code))
        except ValueError:
            skipped.append(code)
            continue
        if symbol not in universe.instruments:
            skipped.append(code)
            continue
        quantity = abs(int(round(_number(row[columns["quantity"]]))))
        price = _number(row[columns["price"]])
        if quantity <= 0 or price <= 0:
            continue
        amount = abs(_number(row[columns["amount"]])) if columns["amount"] else quantity * price
        rows.append(
            {
                "symbol": symbol,
                "side": _side(row[columns["side"]]),
                "quantity": quantity,
                "price": price,
                "amount": round(amount, 2),
                "commission": abs(_number(row[columns["commission"]])) if columns["commission"] else None,
                "stamp_duty": abs(_number(row[columns["stamp_duty"]])) if columns["stamp_duty"] else 0.0,
                "transfer_fee": (abs(_number(row[columns["transfer_fee"]])) if columns["transfer_fee"] else 0.0)
                + (abs(_number(row[columns["other_fee"]])) if columns["other_fee"] else 0.0),
            }
        )  # fmt: skip
    if skipped:
        raise FillImportError(
            f"成交文件里有标的池以外的证券：{sorted(set(skipped))}。"
            "这个账户只应当用来执行本策略；确认无误后把这些行删掉再导入。"
        )
    return rows


def consolidate(
    rows: list[dict],
    day: pd.Timestamp,
    pending: list[Order],
    market: MarketData,
    universe: Universe,
    costs: CostModel,
) -> list[Fill]:
    """同一只证券同一方向的多笔成交合并成一笔（数量相加、价格按金额加权）。

    文件里没有费用列时按成本模型估算，并在 source 里标明。
    """
    reference = {(o.symbol, o.side): o.reference_price for o in pending}
    merged: dict[tuple[str, str], dict] = {}
    for row in rows:
        item = merged.setdefault(
            (row["symbol"], row["side"]),
            {"quantity": 0, "amount": 0.0, "commission": 0.0, "stamp_duty": 0.0,
             "transfer_fee": 0.0, "estimated": False},
        )  # fmt: skip
        item["quantity"] += row["quantity"]
        item["amount"] += row["amount"]
        item["stamp_duty"] += row["stamp_duty"]
        item["transfer_fee"] += row["transfer_fee"]
        if row["commission"] is None:
            item["estimated"] = True
        else:
            item["commission"] += row["commission"]
    fills = []
    for (symbol, side), item in sorted(merged.items()):
        amount = round(item["amount"], 2)
        if item["estimated"]:
            kind = universe.instruments[symbol].kind
            estimate = rules.fees(kind, side, amount, costs)
            item.update(commission=estimate.commission, stamp_duty=estimate.stamp_duty,
                        transfer_fee=estimate.transfer_fee)  # fmt: skip
        bar = market.bar(symbol, day)
        fills.append(
            Fill(
                date=f"{day:%Y-%m-%d}", symbol=symbol, side=side, quantity=item["quantity"],
                price=round(amount / item["quantity"], 6), amount=amount,
                commission=round(item["commission"], 2), stamp_duty=round(item["stamp_duty"], 2),
                transfer_fee=round(item["transfer_fee"], 2),
                reference_price=reference.get((symbol, side), 0.0),
                open_price=bar.open if bar else 0.0,
                source="broker_fee_estimated" if item["estimated"] else "broker",
            )
        )  # fmt: skip
    return fills


def check_against_account(fills: list[Fill], account: Account, universe: Universe) -> list[str]:
    """导入前的检查：按先卖后买的顺序，账面是否承受得了这些成交。返回问题列表。"""
    problems = []
    cash = account.cash
    for fill in sorted(fills, key=lambda f: (f.side != rules.SELL, f.symbol)):
        if fill.side == rules.SELL:
            # 新的一天开始时全部持仓可卖（T+1 只限制当天买入的部分）
            if fill.quantity > account.shares(fill.symbol):
                problems.append(
                    f"{fill.symbol} 卖出 {fill.quantity}，账面只持有 {account.shares(fill.symbol)}"
                )
            cash += fill.amount - fill.fees
        else:
            cash -= fill.amount + fill.fees
    if cash < -0.005:
        problems.append(f"这些成交会让账面现金变成 {cash:,.2f} 元。账面现金可能与实际不符，先对账")
    return problems


def execution_quality(fills: list[dict], orders: list[dict], costs: CostModel) -> pd.DataFrame:
    """把一天的成交与当天要执行的委托逐笔对照：成交率、相对开盘价的滑点、费用。"""
    planned = {(o["symbol"], o["side"]): o for o in orders}
    done = {(f["symbol"], f["side"]): f for f in fills}
    rows = []
    for key in sorted(set(planned) | set(done)):
        order, fill = planned.get(key), done.get(key)
        quantity = fill["quantity"] if fill else 0
        row = {
            "symbol": key[0],
            "side": key[1],
            "planned": order["quantity"] if order else 0,
            "filled": quantity,
            "fill_ratio": quantity / order["quantity"]
            if order and order["quantity"]
            else float("nan"),
            "reference_price": (order or fill).get("reference_price", 0.0),
            "open_price": fill.get("open_price", 0.0) if fill else float("nan"),
            "price": fill["price"] if fill else float("nan"),
        }
        if fill and fill.get("open_price"):
            sign = 1 if key[1] == rules.BUY else -1
            row["slippage_vs_open"] = sign * (fill["price"] / fill["open_price"] - 1)
            row["assumed_slippage"] = costs.slippage_rate
            row["fees"] = fill["commission"] + fill["stamp_duty"] + fill["transfer_fee"]
            row["fee_rate"] = row["fees"] / fill["amount"] if fill["amount"] else float("nan")
        rows.append(row)
    return pd.DataFrame(rows)


def compare_positions(
    account: Account, broker_cash: float, broker_positions: dict[str, int], tolerance: float
) -> list[dict]:
    """账面与券商实际的现金、持仓逐项比较。返回每一项的对照，差异项标出。"""
    rows = [
        {
            "item": "现金",
            "book": round(account.cash, 2),
            "broker": round(broker_cash, 2),
            "diff": round(broker_cash - account.cash, 2),
            "ok": abs(broker_cash - account.cash) <= tolerance,
        }
    ]
    for symbol in sorted(set(account.positions) | set(broker_positions)):
        book, actual = account.shares(symbol), int(broker_positions.get(symbol, 0))
        rows.append({"item": symbol, "book": book, "broker": actual, "diff": actual - book,
                     "ok": book == actual})  # fmt: skip
    return rows


def fills_to_dicts(fills: list[Fill]) -> list[dict]:
    return [asdict(f) for f in fills]

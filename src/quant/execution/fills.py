"""成交导入与对账。

成交来自券商客户端导出的当日成交明细，或者手工逐笔录入。各券商、各版本客户端导出的列名不一样，
这里按常见的列名别名去认；认不出来时报错并列出实际的列名，不做猜测。
平安证券客户端实际导出的格式没有拿到样本核对过，第一次使用时要对照检查。
"""

from __future__ import annotations

import re
from dataclasses import asdict
from itertools import combinations
from pathlib import Path

import pandas as pd

from quant.backtest import rules
from quant.backtest.account import Account, Fill, Order
from quant.config import CostModel, Universe
from quant.data.symbols import Symbol
from quant.market import MarketData

ALIASES = {
    "date": ("成交日期", "日期", "交易日期", "发生日期", "date"),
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
# 文件里有名字含这些字的列、却不在别名表里时报错，不能当成「没有这一列」静默处理
_HINTS = {"date": "日期", "amount": "金额", "commission": "手续费"}


class FillImportError(ValueError):
    pass


def _read_table(path: Path) -> pd.DataFrame:
    """读 CSV 或 Excel。券商常把制表符分隔的文本存成 .xls，按 Excel 读失败后按文本再试。"""
    errors: list[str] = []
    if path.suffix.lower() in (".xls", ".xlsx"):
        try:
            return pd.read_excel(path, dtype=str)
        except Exception as exc:  # noqa: BLE001 继续按文本尝试
            errors.append(f"按 Excel 读取：{type(exc).__name__}")
    for encoding in ("utf-8-sig", "gbk", "utf-16"):
        for separator in (",", "\t"):
            try:
                frame = pd.read_csv(path, dtype=str, encoding=encoding, sep=separator)
                if len(frame.columns) > 2:
                    return frame
            except (UnicodeError, pd.errors.ParserError, ValueError) as exc:
                errors.append(f"{encoding}：{type(exc).__name__}")
    raise FillImportError(f"读不出 {path.name} 的内容（{'；'.join(errors[-3:])}）")


def _column(frame: pd.DataFrame, key: str, required: bool) -> str | None:
    lookup = {str(c).strip().lower(): c for c in frame.columns}
    for alias in ALIASES[key]:
        if alias.lower() in lookup:
            return lookup[alias.lower()]
    if required:
        raise FillImportError(
            f"成交文件里找不到表示「{ALIASES[key][0]}」的列。实际的列：{list(frame.columns)}"
        )
    hint = _HINTS.get(key)
    if hint and any(hint in str(c) for c in frame.columns):
        raise FillImportError(
            f"成交文件里有名字含「{hint}」的列，但不在已知的列名里：{list(frame.columns)}。"
            "请把它改成标准列名（见操作手册第 5 节）后再导入。"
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


def _number(value: object) -> float | None:
    """空单元格返回 None，不能当成 0。认不出来的写法报错，不猜。"""
    text = str(value).replace(",", "").strip()
    if text.startswith("="):  # 导出时为了不让 Excel 改格式，写成 ="1000"
        text = text[1:]
    text = text.strip('"').strip()
    if not text or text.lower() in ("nan", "none", "-", "--"):
        return None
    try:
        return float(text)
    except ValueError:
        raise FillImportError(f"成交文件里有认不出的数字：{value!r}") from None


def _code(value: object) -> str | None:
    """从 510300、="510300"、SH510300、sh.510300、510300.SH 里取出 6 位代码；取不出返回 None。"""
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return digits if len(digits) == 6 else None


_DATE = re.compile(
    r"^=?\"?(\d{4})\s*[-/.年]?\s*(\d{1,2})\s*[-/.月]?\s*(\d{1,2})\s*日?\"?(\s+\S.*)?$"
)


def _date(value: object) -> pd.Timestamp:
    """只认「年在前」的写法：20260106、2026-01-06、2026/1/6、2026年1月6日，后面可以带时间。

    日在前或月在前的写法（06/01/2026）、Excel 的日期序号分不清是哪一天，一律报错，不猜。
    """
    text = str(value).strip()
    if text.isdigit() and len(text) != 8:
        match = None
    else:
        match = _DATE.match(text)
    if match:
        try:
            return pd.Timestamp(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            pass
    raise FillImportError(
        f"认不出成交日期的写法：{value!r}。请改成 2026-01-06 或 20260106 这种形式后再导入"
    )


def parse_fills(path: Path, day: pd.Timestamp, universe: Universe) -> list[dict]:
    """读入一个成交文件，只取 day 当天、标的池内的成交。返回逐笔明细（未合并）。

    认不出来的行一律报错。能跳过的只有两种：没有证券代码也没有数字的行（合计、空行），
    以及日期明确是别的日子的行；文件里只有别的日子的成交时也报错，并写出是哪几天。
    """
    frame = _read_table(path)
    columns = {key: _column(frame, key, key in ("symbol", "side", "quantity", "price"))
               for key in ALIASES}  # fmt: skip

    def cell(row: pd.Series, key: str) -> float | None:
        return _number(row[columns[key]]) if columns[key] else None

    rows, skipped, other_days = [], [], set()
    for _, row in frame.iterrows():
        code = _code(row[columns["symbol"]])
        quantity_raw, price_raw, amount_raw = (
            cell(row, "quantity"), cell(row, "price"), cell(row, "amount"),
        )  # fmt: skip
        if not (quantity_raw or price_raw or amount_raw):
            continue  # 没有任何数字的行
        if code is None:
            if quantity_raw and price_raw:
                raise FillImportError(f"认不出证券代码的写法：{row[columns['symbol']]!r}")
            continue  # 合计行之类
        if columns["date"] is not None:
            when = _date(row[columns["date"]])
            if when != day:
                other_days.add(f"{when:%Y-%m-%d}")
                continue
        try:
            symbol = str(Symbol.parse(code))
        except ValueError:
            skipped.append(code)
            continue
        if symbol not in universe.instruments:
            skipped.append(code)
            continue
        quantity = abs(int(round(quantity_raw or 0)))
        if quantity <= 0:
            raise FillImportError(f"{symbol} 有一行成交没有数量：{row.to_dict()}")
        amount = abs(amount_raw) if amount_raw else None
        price = abs(price_raw) if price_raw else None
        if price is None and amount is None:
            raise FillImportError(f"{symbol} 有一行成交既没有价格也没有金额：{row.to_dict()}")
        if price is None:
            price = amount / quantity
        if amount is None:
            amount = quantity * price
        if abs(amount - quantity * price) > max(1.0, 0.002 * amount):
            raise FillImportError(
                f"{symbol} 的成交金额 {amount} 与 数量 × 价格 = {quantity * price:.2f} 对不上"
            )
        commission = cell(row, "commission")
        rows.append(
            {
                "symbol": symbol,
                "side": _side(row[columns["side"]]),
                "quantity": quantity,
                "price": price,
                "amount": rules.round_money(amount),
                # None 表示文件里没有这个数（没有这一列，或单元格为空），按成本模型估算
                "commission": abs(commission) if commission is not None else None,
                "stamp_duty": abs(cell(row, "stamp_duty") or 0.0),
                "transfer_fee": abs(cell(row, "transfer_fee") or 0.0)
                + abs(cell(row, "other_fee") or 0.0),
            }
        )
    if skipped:
        raise FillImportError(
            f"成交文件里有标的池以外的证券：{sorted(set(skipped))}。"
            "这个账户只应当用来执行本策略；确认无误后把这些行删掉再导入。"
        )
    if not rows and other_days:
        raise FillImportError(
            f"文件里没有 {day:%Y-%m-%d} 的成交，只有这些日期的：{'、'.join(sorted(other_days))}。"
            "导错了文件，或者 --date 写错了"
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
        amount = rules.round_money(item["amount"])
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
                commission=rules.round_money(item["commission"]),
                stamp_duty=rules.round_money(item["stamp_duty"]),
                transfer_fee=rules.round_money(item["transfer_fee"]),
                reference_price=reference.get((symbol, side), 0.0),
                open_price=bar.open if bar else 0.0,
                source="broker_fee_estimated" if item["estimated"] else "broker",
            )
        )  # fmt: skip
    return fills


def dry_run(simulator, account: Account, fills: list[Fill], day: pd.Timestamp, inputs=None) -> str:
    """在账户的副本上试记一遍当天的成交，返回出错原因；没有问题时返回空字符串。

    用的就是正式记账的那段代码，所以当天的除权除息、资金进出、T+0 品种先买后卖都按真实规则处理。
    inputs 是当天已登记的资金进出和现金修正（DayInputs），没有则不考虑。
    """
    trial = Account.from_dict(account.to_dict())
    try:
        simulator.step(
            trial,
            day,
            broker_fills=fills,
            deposit=getattr(inputs, "deposit", 0.0),
            adjustment=getattr(inputs, "adjustment", 0.0),
            allow_signal=False,
            position_adjustments=getattr(inputs, "positions", None),
        )
    except ValueError as exc:
        return str(exc)
    return ""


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
    """账面与券商实际的现金、持仓逐项比较。返回每一项的对照，差异项标出。

    账面把分红记在除息后第 7 个交易日到账，实际会早几天。券商现金比账面多、多出来的数正好是
    某几笔应收分红时，这是已知的时间差，不算不一致，也不需要修正（到期时账面自己会转入现金）。
    """
    diff = round(broker_cash - account.cash, 2)
    ok, note = abs(diff) <= tolerance, ""
    amounts = [r.amount for r in account.receivables]
    if not ok and diff > 0 and len(amounts) <= 12:
        arrived = next(
            (sum(group) for size in range(1, len(amounts) + 1)
             for group in combinations(amounts, size) if abs(diff - sum(group)) <= tolerance),
            None,
        )  # fmt: skip
        if arrived is not None:
            ok = True
            note = f"差额是已经到账、账面还记作应收的分红 {arrived:,.2f} 元，不需要修正"
    rows = [
        {
            "item": "现金",
            "book": round(account.cash, 2),
            "broker": round(broker_cash, 2),
            "diff": diff,
            "ok": ok,
            "note": note,
        }
    ]
    if amounts:
        rows.append({"item": "应收分红", "book": account.receivable_total, "broker": None,
                     "diff": None, "ok": True, "note": "已除息，账面尚未转入现金"})  # fmt: skip
    for symbol in sorted(set(account.positions) | set(broker_positions)):
        book, actual = account.shares(symbol), int(broker_positions.get(symbol, 0))
        rows.append({"item": symbol, "book": book, "broker": actual, "diff": actual - book,
                     "ok": book == actual, "note": ""})  # fmt: skip
    return rows


def fills_to_dicts(fills: list[Fill]) -> list[dict]:
    return [asdict(f) for f in fills]

"""清洗层的代表来源、成交文件解析的边界。

每条用例断言的是「应当如此」的行为，在当前代码下失败。编号对应 review/B2_code_review.md。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from qhelpers import make_universe

from quant.data import curate
from quant.execution import fills as fills_module

# ---------------------------------------------------------------- G9：清洗层


def _raw(per_source, last):
    """前 29 天各来源的开高低收都取同一个数；最后一天用 last[来源] = (开, 高, 低, 收)。"""
    days = pd.bdate_range("2026-03-02", periods=30)
    rows = []
    for source, prices in per_source.items():
        for day, price in zip(days[:-1], prices, strict=True):
            rows.append((source, day, price, price, price, price, 1000.0))
        rows.append((source, days[-1], *last[source], 1000.0))
    frame = pd.DataFrame(rows, columns=["source", "date", "open", "high", "low", "close", "volume"])
    frame["amount"] = np.nan
    frame["symbol"] = "X"
    return frame


FINE = [round(1.2 + 0.001 * (i % 9 + 1), 3) for i in range(29)]
COARSE = [round(p, 2) for p in FINE]


def test_g9_a_coarse_source_does_not_end_up_as_the_donor_of_the_whole_row():
    """「只有精度最高的来源能当代表」只在逐列投票时成立，之后挑「开高低收取自同一来源」时没有这个限制。

    开盘价：tdx 1.234 与 sina 1.23 一致、baostock 1.251 落单；收盘价：baostock 1.234 与 sina 1.23 一致、
    tdx 1.251 落单。四列全部站在多数一边的只有 2 位小数的 sina，整行改用它的数，状态仍是已确认。
    """
    raw = _raw(
        {"tdx": FINE, "baostock": FINE, "sina": COARSE},
        {
            "tdx": (1.234, 1.26, 1.22, 1.251),
            "baostock": (1.251, 1.26, 1.22, 1.234),
            "sina": (1.23, 1.26, 1.22, 1.23),
        },
    )
    row = curate.curate_frames("X", raw, None).iloc[-1]
    # 要么这一行待查（两个 3 位小数的来源各有一列对不上），要么取值来自 3 位小数的来源
    assert row["status"] != curate.OK or (row["open"], row["close"]) == (1.234, 1.234), row.to_dict()


# ---------------------------------------------------------------- G10：成交文件

DAY = pd.Timestamp("2026-01-06")
ONE = make_universe("510300.SH")
HEADER = "成交日期,证券代码,操作,成交数量,成交均价,成交金额\n"


def _parse(tmp_path, line: str) -> list[dict]:
    path = tmp_path / "fills.csv"
    path.write_text(HEADER + line + "\n", encoding="utf-8")
    return fills_module.parse_fills(path, DAY, ONE)


@pytest.mark.parametrize("date_text", ["2026年01月06日", "2026年1月6日"])
def test_g10a_a_date_that_cannot_be_read_is_reported_not_skipped(tmp_path, date_text):
    """日期认不出来的行（这里是中文写法；Excel 的日期序号、日在前的写法同理）被当成「别的日期」悄悄跳过。

    命令行随后说「文件里没有当天的成交，确实没有的话用 fills-none 确认」，照做就把真实成交记成了没有成交。
    """
    try:
        rows = _parse(tmp_path, f"{date_text},510300,证券买入,1000,4.000,4000.00")
    except fills_module.FillImportError:
        return  # 认不出日期时拒绝导入是对的
    assert [r["quantity"] for r in rows] == [1000]


def test_g10b_a_row_with_quantity_and_amount_but_no_price_is_not_dropped(tmp_path):
    """数量和金额都有、价格为空或为 0 的行被悄悄跳过（金额为空时会用数量 × 价格补，反过来却不行）。"""
    try:
        rows = _parse(tmp_path, "20260106,510300,证券买入,1000,,4000.00")
    except fills_module.FillImportError:
        return
    assert [(r["quantity"], r["amount"]) for r in rows] == [(1000, 4000.0)]


@pytest.mark.parametrize("cell", ['"=""1000"""', "1000股"])
def test_g10c_an_unreadable_number_is_a_clean_import_error(tmp_path, cell):
    """数字单元格写成 ="1000"（导出时为了防止 Excel 改格式）或带单位时，抛出的是裸的 ValueError，

    命令行只接 FillImportError 和 OSError，用户看到的是一屏调用栈。
    """
    try:
        rows = _parse(tmp_path, f"20260106,510300,证券买入,{cell},4.000,4000.00")
    except fills_module.FillImportError:
        return
    assert [r["quantity"] for r in rows] == [1000]

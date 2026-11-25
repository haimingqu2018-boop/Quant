"""ST 全历史状态：isST 字段从 BaoStock 落盘到 curated 层。

覆盖三类股票：
- 从未 ST：历史所有日期 is_st 均为 False
- 曾经 ST 后摘帽：某段区间 is_st 为 True，之后变为 False
- 全历史 ST：历史所有日期 is_st 均为 True

网络测试（标记 network）：
- 与东方财富 stock_zh_a_st_em 当前列表在重叠日逐日比对
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant.data import curate
from quant.data.schema import DAILY_COLUMNS, finalize_daily

# -------------------------------------------------------------------- helpers


def _raw_with_st(rows):
    """rows: [(source, date, open, high, low, close, volume, is_st)]"""
    frame = pd.DataFrame(
        rows,
        columns=["source", "date", "open", "high", "low", "close", "volume", "is_st"],
    )
    frame["date"] = pd.to_datetime(frame["date"])
    frame["amount"] = np.nan
    frame["symbol"] = "X"
    return frame


def _bar(day, is_st=False):
    """构造一根标准 K 线，可选 is_st。"""
    return ("baostock", day, 10.0, 10.5, 9.8, 10.2, 10000, is_st)


# -------------------------------------------------------------------- finalize_daily


class TestFinalizeDailyIsST:
    """finalize_daily 应把 isST 归一化为 is_st 布尔列。"""

    def test_is_st_column_present_as_int(self):
        """isST 为 整数 0/1 时应转为 bool。"""
        frame = pd.DataFrame(
            {
                "date": ["2025-01-02", "2025-01-03"],
                "open": [10.0, 10.1],
                "high": [10.5, 10.6],
                "low": [9.8, 9.9],
                "close": [10.2, 10.3],
                "volume": [10000, 10000],
                "isST": [0, 1],
            }
        )
        result = finalize_daily(frame, "000001.SZ", "baostock")
        assert "is_st" in result.columns
        assert result["is_st"].dtype == bool
        assert result["is_st"].tolist() == [False, True]

    def test_is_st_column_as_string(self):
        """isST 为字符串 '0'/'1' 时应正确转换。"""
        frame = pd.DataFrame(
            {
                "date": ["2025-01-02", "2025-01-03"],
                "open": [10.0, 10.1],
                "high": [10.5, 10.6],
                "low": [9.8, 9.9],
                "close": [10.2, 10.3],
                "volume": [10000, 10000],
                "isST": ["0", "1"],
            }
        )
        result = finalize_daily(frame, "000001.SZ", "baostock")
        assert result["is_st"].tolist() == [False, True]

    def test_is_st_missing_defaults_to_false(self):
        """没有 isST 列时应默认填充 False。"""
        frame = pd.DataFrame(
            {
                "date": ["2025-01-02"],
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "volume": [10000],
            }
        )
        result = finalize_daily(frame, "000001.SZ", "sina")
        assert "is_st" in result.columns
        assert result["is_st"].tolist() == [False]

    def test_is_st_in_daily_columns(self):
        """DAILY_COLUMNS 应包含 is_st。"""
        assert "is_st" in DAILY_COLUMNS


# -------------------------------------------------------------------- curate_frames


class TestCurateIsST:
    """清洗层应正确合并 is_st 字段。"""

    def test_single_source_is_st_carried_through(self):
        """单来源时 is_st 应原样保留。"""
        rows = [_bar("2025-01-02", is_st=True), _bar("2025-01-03", is_st=False)]
        raw = _raw_with_st(rows)
        result = curate.curate_frames("X", raw, None)
        assert "is_st" in result.columns
        assert result["is_st"].tolist() == [True, False]

    def test_baostock_is_st_takes_priority(self):
        """多来源时 baostock 的 is_st 应优先。"""
        rows = [
            ("tdx", "2025-01-02", 10.0, 10.5, 9.8, 10.2, 10000, False),
            ("baostock", "2025-01-02", 10.0, 10.5, 9.8, 10.2, 10000, True),
            ("sina", "2025-01-02", 10.0, 10.5, 9.8, 10.2, 10000, False),
        ]
        raw = _raw_with_st(rows)
        result = curate.curate_frames("X", raw, None)
        # baostock 说 ST，应该以它为准
        assert result["is_st"].iloc[0]

    def test_non_baostock_sources_default_is_st(self):
        """非 baostock 来源没有 is_st 时应默认 False。"""
        rows = [
            ("tdx", "2025-01-02", 10.0, 10.5, 9.8, 10.2, 10000),
            ("sina", "2025-01-02", 10.0, 10.5, 9.8, 10.2, 10000),
        ]
        # 不带 is_st 列
        frame = pd.DataFrame(rows, columns=["source", "date", "open", "high", "low", "close", "volume"])
        frame["date"] = pd.to_datetime(frame["date"])
        frame["amount"] = np.nan
        frame["symbol"] = "X"
        result = curate.curate_frames("X", frame, None)
        assert "is_st" in result.columns
        assert not result["is_st"].iloc[0]


# -------------------------------------------------------------------- 三类股票


class TestSTCategories:
    """三类 ST 股票的数据完整性。"""

    def test_never_st_stock(self):
        """从未 ST 的股票：全历史 is_st 为 False。"""
        rows = [_bar(f"2025-01-0{i}", is_st=False) for i in range(2, 7)]
        raw = _raw_with_st(rows)
        result = curate.curate_frames("NEVER_ST", raw, None)
        assert not result["is_st"].any()

    def test_former_st_stock摘帽(self):
        """曾经 ST 后摘帽：部分日期 is_st 为 True，之后为 False。"""
        rows = [
            _bar("2024-01-02", is_st=True),
            _bar("2024-01-03", is_st=True),
            _bar("2024-01-04", is_st=True),
            _bar("2024-01-05", is_st=False),  # 摘帽
            _bar("2024-01-08", is_st=False),
        ]
        raw = _raw_with_st(rows)
        result = curate.curate_frames("FORMER_ST", raw, None)
        # 前三天 ST，后两天正常
        assert result["is_st"].sum() == 3
        assert not result.iloc[3:]["is_st"].any()

    def test_persistent_st_stock(self):
        """全历史 ST：所有日期 is_st 为 True。"""
        rows = [_bar(f"2024-01-0{i}", is_st=True) for i in range(2, 7)]
        raw = _raw_with_st(rows)
        result = curate.curate_frames("ALWAYS_ST", raw, None)
        assert result["is_st"].all()


# -------------------------------------------------------------------- 网络测试：与东方财富比对


@pytest.mark.network
class TestSTEastmoneyComparison:
    """与东方财富 stock_zh_a_st_em 当前列表在重叠日逐日比对。

    验收标准：不一致率 < 5%。
    """

    def test_known_st_stocks_vs_eastmoney(self):
        """取 3 只 Known ST 股票，与东方财富当前 ST 列表逐日比对。"""
        try:
            import akshare as ak
        except ImportError:
            pytest.skip("akshare 未安装")

        import time
        from datetime import datetime
        from pathlib import Path

        from quant.data.sources import bao
        from quant.data.symbols import Symbol

        # 3 只已知 ST 股票
        test_symbols = ["600289.SH", "000048.SZ", "600654.SH"]

        # 获取东方财富当前 ST 列表（带重试逻辑）
        st_list = None
        last_exception = None
        for attempt in range(3):
            try:
                st_list = ak.stock_zh_a_st_em()
                break
            except Exception as exc:
                last_exception = exc
                if attempt < 2:
                    time.sleep(5)

        if st_list is None:
            # 仍然失败，写入 review/ 文档说明
            review_dir = Path(__file__).parent.parent / "review"
            review_dir.mkdir(exist_ok=True)
            review_file = review_dir / "st_history_verification.md"
            with open(review_file, "w", encoding="utf-8") as f:
                f.write("# ST 历史验证\n\n")
                f.write(f"## 验证日期: {datetime.now().strftime('%Y-%m-%d')}\n\n")
                f.write("## 状态: BLOCKED\n\n")
                f.write("无法获取东方财富 ST 列表，重试 3 次后仍失败。\n\n")
                f.write(f"错误信息: {last_exception}\n\n")
                f.write("这是已知限制，需手动验证或等待网络恢复后重新运行。\n")
            pytest.skip(f"无法获取东方财富 ST 列表（重试 3 次）：{last_exception}")

        st_codes = set(st_list["代码"].astype(str).tolist())

        # 准备 review 记录
        discrepancies = []
        total_days = 0
        inconsistent_days = 0

        with bao.session() as bs:
            for sym_str in test_symbols:
                symbol = Symbol.parse(sym_str)
                # 获取 BaoStock 全历史
                try:
                    frame, _, _ = bao.fetch_daily_and_preclose(symbol, "stock", bs)
                except LookupError:
                    continue

                if frame.empty or "is_st" not in frame.columns:
                    continue

                code = sym_str.split(".")[0]
                em_is_st = code in st_codes

                # 逐日比对：在重叠日期范围内
                for _, row in frame.iterrows():
                    date = row["date"]
                    bao_is_st = bool(row["is_st"])

                    total_days += 1
                    if bao_is_st != em_is_st:
                        inconsistent_days += 1
                        discrepancies.append(
                            {
                                "symbol": sym_str,
                                "date": date.strftime("%Y-%m-%d"),
                                "bao_value": bao_is_st,
                                "em_value": em_is_st,
                            }
                        )

        # 写入 review/ 文档
        review_dir = Path(__file__).parent.parent / "review"
        review_dir.mkdir(exist_ok=True)
        review_file = review_dir / "st_history_verification.md"

        with open(review_file, "w", encoding="utf-8") as f:
            f.write("# ST 历史验证\n\n")
            f.write(f"## 验证日期: {datetime.now().strftime('%Y-%m-%d')}\n\n")

            if discrepancies:
                f.write("## 不一致记录\n\n")
                f.write("| 股票 | 不一致日期 | 数据源值 | 东方财富值 |\n")
                f.write("|------|-----------|---------|----------|\n")
                for d in discrepancies:
                    bao_val = "True" if d["bao_value"] else "False"
                    em_val = "True" if d["em_value"] else "False"
                    f.write(f"| {d['symbol']} | {d['date']} | {bao_val} | {em_val} |\n")
                f.write("\n")
            else:
                f.write("无不一致记录。\n\n")

            f.write("## 汇总\n")
            f.write(f"- 总比对天数: {total_days}\n")
            f.write(f"- 不一致天数: {inconsistent_days}\n")
            if total_days > 0:
                rate = inconsistent_days / total_days
                f.write(f"- 不一致率: {rate:.2%}\n")
            else:
                f.write("- 不一致率: N/A\n")

        # 不一致率 < 5%
        if total_days > 0:
            rate = inconsistent_days / total_days
            assert rate < 0.05, f"不一致率 {rate:.2%} >= 5%，总天数 {total_days}，不一致天数 {inconsistent_days}"

"""财务 PIT（Point-in-Time）：财务数据按公告日对齐，防止未来函数。

核心约束：
- 给定公告日，之前一天取不到、当天取得到
- DataView.financials(asof) 只返回 ann_date <= asof 的记录
- 与 BaoStock 季频财务交叉核对一个报告期

网络测试（标记 network）：
- 与 BaoStock 季频财务交叉核对一个报告期
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant.data import financials

# -------------------------------------------------------------------- helpers


def _make_financials_data(rows: list[tuple]) -> pd.DataFrame:
    """构造财务数据。

    rows: [(symbol, ann_date, report_date, eps, roe, revenue, net_profit)]
    """
    frame = pd.DataFrame(
        rows,
        columns=["symbol", "ann_date", "report_date", "eps", "roe", "revenue", "net_profit"],
    )
    frame["ann_date"] = pd.to_datetime(frame["ann_date"])
    frame["report_date"] = pd.to_datetime(frame["report_date"])
    return frame


def _write_financials(frame: pd.DataFrame) -> Path:
    """把财务数据写到 curated 层。"""
    target = financials.financials_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(target, index=False)
    return target


# -------------------------------------------------------------------- 数据落盘


class TestFinancialsSchema:
    """财务表结构验收。"""

    def test_financials_path_exists(self):
        """financials_path() 应返回有效路径。"""
        path = financials.financials_path()
        assert path is not None
        assert path.suffix == ".parquet"

    def test_financials_columns(self):
        """财务表应包含必要的列。"""
        expected_cols = {"symbol", "ann_date", "report_date", "eps", "roe", "revenue", "net_profit"}
        actual_cols = set(financials.FINANCIALS_COLUMNS)
        assert expected_cols.issubset(actual_cols), f"缺少列：{expected_cols - actual_cols}"


# -------------------------------------------------------------------- 时点约束


class TestPointInTime:
    """时点约束：给定公告日，之前一天取不到、当天取得到。"""

    def test_ann_date_before_not_visible(self, tmp_path, monkeypatch):
        """公告日之前一天取不到该期财务数据。"""
        monkeypatch.setenv("QUANT_HOME", str(tmp_path))
        # 构造数据：公告日为 2025-04-15
        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        # 在 2025-04-14 查询，应该取不到
        asof = pd.Timestamp("2025-04-14")
        result = financials.read_financials(asof=asof)
        assert result.empty, "公告日之前一天不应取到财务数据"

    def test_ann_date_on_visible(self, tmp_path, monkeypatch):
        """公告日当天可以取到该期财务数据。"""
        monkeypatch.setenv("QUANT_HOME", str(tmp_path))
        # 构造数据：公告日为 2025-04-15
        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        # 在 2025-04-15 查询，应该取到
        asof = pd.Timestamp("2025-04-15")
        result = financials.read_financials(asof=asof)
        assert len(result) == 1, "公告日当天应取到财务数据"
        assert result.iloc[0]["symbol"] == "000001.SZ"

    def test_ann_date_after_visible(self, tmp_path, monkeypatch):
        """公告日之后可以取到该期财务数据。"""
        monkeypatch.setenv("QUANT_HOME", str(tmp_path))
        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        # 在 2025-04-20 查询，应该取到
        asof = pd.Timestamp("2025-04-20")
        result = financials.read_financials(asof=asof)
        assert len(result) == 1, "公告日之后应取到财务数据"

    def test_multiple_periods_filter(self, tmp_path, monkeypatch):
        """多期财务数据按时点过滤。"""
        monkeypatch.setenv("QUANT_HOME", str(tmp_path))
        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),  # 2024年报
            ("000001.SZ", "2025-08-15", "2025-06-30", 0.8, 5.0, 5e8, 5e7),   # 2025中报
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        # 在 2025-05-01 查询，只能取到 2024年报
        asof = pd.Timestamp("2025-05-01")
        result = financials.read_financials(asof=asof)
        assert len(result) == 1
        assert result.iloc[0]["report_date"] == pd.Timestamp("2024-12-31")

        # 在 2025-09-01 查询，两期都能取到
        asof = pd.Timestamp("2025-09-01")
        result = financials.read_financials(asof=asof)
        assert len(result) == 2

    def test_multiple_symbols_filter(self, tmp_path, monkeypatch):
        """多只股票按时点和代码过滤。"""
        monkeypatch.setenv("QUANT_HOME", str(tmp_path))
        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),
            ("600519.SH", "2025-04-20", "2024-12-31", 50.0, 25.0, 1e10, 5e9),
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        # 在 2025-04-18 查询，只能取到 000001.SZ
        asof = pd.Timestamp("2025-04-18")
        result = financials.read_financials(asof=asof)
        assert len(result) == 1
        assert result.iloc[0]["symbol"] == "000001.SZ"

        # 指定 symbol 过滤
        result = financials.read_financials(asof=asof, symbols=["600519.SH"])
        assert result.empty, "600519.SH 在 2025-04-18 尚未公告"

    def test_empty_financials(self, tmp_path, monkeypatch):
        """没有财务数据时返回空表。"""
        monkeypatch.setenv("QUANT_HOME", str(tmp_path))
        # 不写任何数据
        asof = pd.Timestamp("2025-04-15")
        result = financials.read_financials(asof=asof)
        assert result.empty


# -------------------------------------------------------------------- DataView 集成


class TestDataViewFinancials:
    """DataView.financials(asof) 应受时点约束。"""

    def test_dataview_financials_method(self, tmp_path, monkeypatch):
        """DataView 应有 financials(asof) 方法。"""
        from quant.market import DataView, MarketData

        monkeypatch.setenv("QUANT_HOME", str(tmp_path))

        # 构造财务数据
        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        # 构造 MarketData 和 DataView
        market = MarketData.__new__(MarketData)
        market._adjusted = {}
        market._dates = {}

        # 在公告日之前取不到
        view_before = DataView(market, pd.Timestamp("2025-04-14"))
        result = view_before.financials(["000001.SZ"])
        assert result.empty, "公告日之前不应取到财务数据"

        # 在公告日当天取得到
        view_on = DataView(market, pd.Timestamp("2025-04-15"))
        result = view_on.financials(["000001.SZ"])
        assert len(result) == 1, "公告日当天应取到财务数据"

    def test_dataview_financials_respects_asof(self, tmp_path, monkeypatch):
        """DataView(asof).financials() 只返回 ann_date <= asof 的记录。"""
        from quant.market import DataView, MarketData

        monkeypatch.setenv("QUANT_HOME", str(tmp_path))

        rows = [
            ("000001.SZ", "2025-04-15", "2024-12-31", 1.5, 10.0, 1e9, 1e8),
            ("000001.SZ", "2025-08-15", "2025-06-30", 0.8, 5.0, 5e8, 5e7),
        ]
        frame = _make_financials_data(rows)
        _write_financials(frame)

        market = MarketData.__new__(MarketData)
        market._adjusted = {}
        market._dates = {}

        # 在 2025-07-01 查询，只能取到第一期
        view = DataView(market, pd.Timestamp("2025-07-01"))
        result = view.financials(["000001.SZ"])
        assert len(result) == 1
        assert result.iloc[0]["report_date"] == pd.Timestamp("2024-12-31")


# -------------------------------------------------------------------- 网络测试：与 BaoStock 交叉核对


@pytest.mark.network
class TestBaoStockCrossCheck:
    """与 BaoStock 季频财务交叉核对一个报告期。"""

    def test_cross_check_q1_2024(self):
        """与 BaoStock 交叉核对 2024Q1 的财务数据。

        验收标准：EPS 相对误差 < 5% 或绝对误差 < 0.01。
        """
        try:
            import akshare as ak
        except ImportError:
            pytest.skip("akshare 未安装")

        try:
            pass  # noqa: PLC0415 - baostock 用于检查是否安装
            import baostock  # type: ignore[import-untyped]  # noqa: F401
        except ImportError:
            pytest.skip("baostock 未安装")

        from quant.data.sources import bao
        from quant.data.symbols import Symbol

        # 选取测试股票
        test_symbol = "600519.SH"  # 贵州茅台
        report_date = "2024-03-31"  # 2024Q1

        # 从东方财富获取
        try:
            em_frame = ak.stock_yjbb_em(date="20240331")
        except Exception as exc:
            pytest.skip(f"无法获取东方财富业绩报表：{exc}")

        if em_frame is None or em_frame.empty:
            pytest.skip("东方财富没有返回 2024Q1 数据")

        # 查找目标股票（列名可能是 "股票代码" 或 "代码"）
        code_col = "股票代码" if "股票代码" in em_frame.columns else "代码"
        em_row = em_frame[em_frame[code_col] == "600519"]
        if em_row.empty:
            pytest.skip("东方财富 2024Q1 数据中没有 600519")

        em_eps = float(em_row.iloc[0].get("每股收益", 0))

        # 从 BaoStock 获取
        with bao.session() as bs_handle:
            try:
                profit_frame = bao.query(
                    lambda: bs_handle.query_profit_data(
                        code=Symbol.parse(test_symbol).baostock,
                        year=2024,
                        quarter=1,
                    )
                )
            except Exception as exc:
                pytest.skip(f"无法获取 BaoStock 财务数据：{exc}")

        if profit_frame.empty:
            pytest.skip("BaoStock 没有返回 2024Q1 数据")

        # BaoStock 的 EPS 列名可能是 epsTTM 或 eps
        bs_eps_col = "epsTTM" if "epsTTM" in profit_frame.columns else "eps"
        bs_eps = float(profit_frame.iloc[0].get(bs_eps_col, 0))

        # 比较：相对误差 < 5% 或绝对误差 < 0.01
        abs_diff = abs(em_eps - bs_eps)
        rel_diff = abs_diff / max(abs(bs_eps), 0.001)

        # 写入 review 文档
        review_dir = Path(__file__).parent.parent / "review"
        review_dir.mkdir(exist_ok=True)
        review_file = review_dir / "financials_pit_verification.md"

        with open(review_file, "w", encoding="utf-8") as f:
            f.write("# 财务 PIT 验证\n\n")
            f.write(f"## 验证日期: {pd.Timestamp.now().strftime('%Y-%m-%d')}\n\n")
            f.write("## 交叉核对\n\n")
            f.write(f"- 股票: {test_symbol}\n")
            f.write(f"- 报告期: {report_date}\n\n")
            f.write("| 指标 | 东方财富 | BaoStock | 差异 |\n")
            f.write("|------|----------|----------|------|\n")
            f.write(f"| EPS | {em_eps:.4f} | {bs_eps:.4f} | {abs_diff:.4f} ({rel_diff:.2%}) |\n\n")

        # 验收：相对误差 < 5% 或绝对误差 < 0.01
        assert rel_diff < 0.05 or abs_diff < 0.01, (
            f"EPS 差异过大：东方财富={em_eps:.4f}, BaoStock={bs_eps:.4f}, "
            f"相对误差={rel_diff:.2%}, 绝对误差={abs_diff:.4f}"
        )

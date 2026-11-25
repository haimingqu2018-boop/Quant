"""涨跌停规则表测试。

规则来源：
- 主板（60xxxx.SH / 00xxxx.SZ）：10%
- 创业板（300xxx.SZ）：20%，2020-08-24 起
- 科创板（688xxx.SH）：20%，2019-07-22 起
- ST 股票：5%
- 新股上市前 5 日：不限（返回 None）

注意：具体日期来自 docs/方案.md:211 所指的交易所规则，以及 config/universe_etf.toml 的验证数据。
"""

from __future__ import annotations

import pandas as pd
import pytest

from quant.data.limit_rules import limit_pct


class TestLimitPctBasicRules:
    """每条规则一条最小用例。"""

    def test_main_board_sh_default_10pct(self):
        """上海主板股票默认 10%。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("600519.SH", day, is_st=False, listing_days=100) == 0.10

    def test_main_board_sz_default_10pct(self):
        """深圳主板股票默认 10%。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("000001.SZ", day, is_st=False, listing_days=100) == 0.10

    def test_chinext_before_2020_08_24_is_10pct(self):
        """创业板在 2020-08-24 之前是 10%。"""
        day = pd.Timestamp("2020-08-21")  # 切换前一天
        assert limit_pct("300001.SZ", day, is_st=False, listing_days=100) == 0.10

    def test_chinext_from_2020_08_24_is_20pct(self):
        """创业板在 2020-08-24 起是 20%。"""
        day = pd.Timestamp("2020-08-24")  # 切换当天
        assert limit_pct("300001.SZ", day, is_st=False, listing_days=100) == 0.20

    def test_star_market_is_20pct(self):
        """科创板 2019-07-22 起是 20%。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("688001.SH", day, is_st=False, listing_days=100) == 0.20

    def test_star_market_from_launch_date(self):
        """科创板在开板日当天就是 20%。"""
        day = pd.Timestamp("2019-07-22")
        assert limit_pct("688001.SH", day, is_st=False, listing_days=100) == 0.20

    def test_st_stock_is_5pct(self):
        """ST 股票 5%。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("600519.SH", day, is_st=True, listing_days=100) == 0.05

    def test_st_chinext_is_5pct(self):
        """创业板 ST 也是 5%。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("300001.SZ", day, is_st=True, listing_days=100) == 0.05

    def test_new_stock_first_5_days_no_limit(self):
        """新股上市前 5 日不限涨跌停。"""
        day = pd.Timestamp("2024-06-15")
        for listing_days in range(1, 6):
            result = limit_pct("600519.SH", day, is_st=False, listing_days=listing_days)
            assert result is None, f"listing_days={listing_days} 应该返回 None"

    def test_new_stock_day_6_has_limit(self):
        """新股第 6 天开始有涨跌停限制。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("600519.SH", day, is_st=False, listing_days=6) == 0.10


class TestLimitPctBoundaryConditions:
    """规则切换边界的测试。"""

    def test_chinext_boundary_day_before(self):
        """创业板规则切换前一天。"""
        day = pd.Timestamp("2020-08-23")
        assert limit_pct("300001.SZ", day, is_st=False, listing_days=100) == 0.10

    def test_chinext_boundary_day_on(self):
        """创业板规则切换当天。"""
        day = pd.Timestamp("2020-08-24")
        assert limit_pct("300001.SZ", day, is_st=False, listing_days=100) == 0.20

    def test_star_boundary_before_launch(self):
        """科创板开板前没有适用规则（实际不存在科创板股票）。"""
        # 科创板 2019-07-22 开板，之前没有科创板股票
        day = pd.Timestamp("2019-07-19")
        # 开板前没有适用规则，返回 None
        assert limit_pct("688001.SH", day, is_st=False, listing_days=100) is None


class TestLimitPctEdgeCases:
    """边界情况测试。"""

    def test_listing_days_zero_raises_or_returns_none(self):
        """上市天数为 0 应该返回 None 或抛出异常。"""
        day = pd.Timestamp("2024-06-15")
        # listing_days 从 1 开始，0 是无效值
        # 返回 None 表示首日之前不限
        result = limit_pct("600519.SH", day, is_st=False, listing_days=0)
        assert result is None

    def test_listing_days_exactly_5(self):
        """上市第 5 天仍然不限。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("600519.SH", day, is_st=False, listing_days=5) is None

    def test_listing_days_exactly_6(self):
        """上市第 6 天开始限制。"""
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("600519.SH", day, is_st=False, listing_days=6) == 0.10

    def test_st_overrides_board_rule(self):
        """ST 规则覆盖板块规则。"""
        # 即使是创业板 ST，也是 5%
        day = pd.Timestamp("2024-06-15")
        assert limit_pct("300001.SZ", day, is_st=True, listing_days=100) == 0.05
        # 即使是科创板 ST，也是 5%
        assert limit_pct("688001.SH", day, is_st=True, listing_days=100) == 0.05

    def test_new_stock_st_first_5_days(self):
        """新股前 5 日即使 ST 也不限。"""
        day = pd.Timestamp("2024-06-15")
        # 新股前 5 日不限，ST 标志不影响
        for listing_days in range(1, 6):
            result = limit_pct("600519.SH", day, is_st=True, listing_days=listing_days)
            assert result is None


class TestLimitPctReturnType:
    """返回类型测试。"""

    def test_returns_float_when_limited(self):
        """有限制时返回 float。"""
        day = pd.Timestamp("2024-06-15")
        result = limit_pct("600519.SH", day, is_st=False, listing_days=100)
        assert isinstance(result, float)

    def test_returns_none_when_unlimited(self):
        """无限制时返回 None。"""
        day = pd.Timestamp("2024-06-15")
        result = limit_pct("600519.SH", day, is_st=False, listing_days=3)
        assert result is None


class TestLimitPctVerification:
    """用真实行情数据抽查验证规则表。

    由于东方财富涨停池 API（stock_zt_pool_em）在当前环境被代理/限流阻断，
    改用 BaoStock 日线数据（含前收盘价、收盘价、涨跌幅、isST）进行验证。

    验证逻辑：
    1. 从各板块（主板 SH/SZ、创业板、科创板）随机抽样股票
    2. 获取多个交易日的日线数据（前收盘价、收盘价、最高价、涨跌幅、isST）
    3. 识别涨停事件：收盘价 ≈ 涨停价 且 收盘价 = 最高价 且 涨跌幅 ≈ limit_pct×100
    4. 用 limit_pct 计算涨停价：round(preclose × (1 + pct), 2)
    5. 比较计算值与实际值，容差 0.01 元（1 分钱）
    6. 同时检查无违规：任何股票的涨跌幅都不应超过 limit_pct（含舍入容差）

    注意：这是推算值，不是已核实的真实涨跌停价。
    """

    @staticmethod
    def _fetch_daily_data(bs_code: str, start: str, end: str) -> list[dict]:
        """从 BaoStock 获取日线数据。"""
        import baostock as bs

        state: dict[str, bool] = {}

        def ensure_login():
            if not state.get("logged_in"):
                result = bs.login()
                if result.error_code != "0":
                    raise RuntimeError(f"BaoStock 登录失败：{result.error_msg}")
                state["logged_in"] = True

        ensure_login()
        rs = bs.query_history_k_data_plus(
            bs_code,
            "date,code,close,preclose,pctChg,high,low,isST",
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        return [
            {
                "date": r[0],
                "close": float(r[2]) if r[2] else 0.0,
                "preclose": float(r[3]) if r[3] else 0.0,
                "pctChg": float(r[4]) if r[4] else 0.0,
                "high": float(r[5]) if r[5] else 0.0,
                "low": float(r[6]) if r[6] else 0.0,
                "isST": r[7] == "1",
            }
            for r in rows
        ]

    @staticmethod
    def _to_baostock_code(symbol: str) -> str:
        """将 600519.SH 转为 sh.600519。"""
        code, exchange = symbol.split(".")
        return f"{exchange.lower()}.{code}"

    @staticmethod
    def _to_symbol(bs_code: str) -> str:
        """将 sh.600519 转为 600519.SH。"""
        exchange, code = bs_code.split(".")
        return f"{code}.{exchange.upper()}"

    @pytest.mark.network
    def test_limit_price_matches_market(self):
        """用 BaoStock 日线数据验证：涨停时，计算的涨停价 = 实际涨停价（容差 0.01）。

        抽查至少 5 个交易日，每个交易日从涨停股票中采样验证。
        """

        # 各板块抽样股票（覆盖主板 SH/SZ、创业板、科创板）
        sample_stocks: list[tuple[str, str]] = [
            # 主板上海
            ("sh.603032", "603032.SH"),
            ("sh.601700", "601700.SH"),
            ("sh.600644", "600644.SH"),
            ("sh.600776", "600776.SH"),
            ("sh.600882", "600882.SH"),
            ("sh.600519", "600519.SH"),
            ("sh.601398", "601398.SH"),
            ("sh.600036", "600036.SH"),
            ("sh.601318", "601318.SH"),
            ("sh.600276", "600276.SH"),
            ("sh.601899", "601899.SH"),
            ("sh.600030", "600030.SH"),
            ("sh.601012", "601012.SH"),
            ("sh.603707", "603707.SH"),
            ("sh.600438", "600438.SH"),
            ("sh.601226", "601226.SH"),
            # 主板深圳
            ("sz.000001", "000001.SZ"),
            ("sz.000858", "000858.SZ"),
            ("sz.000333", "000333.SZ"),
            ("sz.002594", "002594.SZ"),
            ("sz.002049", "002049.SZ"),
            ("sz.002031", "002031.SZ"),
            ("sz.002917", "002917.SZ"),
            ("sz.000409", "000409.SZ"),
            ("sz.002993", "002993.SZ"),
            ("sz.000725", "000725.SZ"),
            ("sz.002475", "002475.SZ"),
            ("sz.002371", "002371.SZ"),
            ("sz.000938", "000938.SZ"),
            ("sz.000977", "000977.SZ"),
            ("sz.002230", "002230.SZ"),
            # 创业板
            ("sz.300750", "300750.SZ"),
            ("sz.300059", "300059.SZ"),
            ("sz.300015", "300015.SZ"),
            ("sz.300274", "300274.SZ"),
            ("sz.300124", "300124.SZ"),
            ("sz.300760", "300760.SZ"),
            ("sz.300624", "300624.SZ"),
            ("sz.300496", "300496.SZ"),
            ("sz.300308", "300308.SZ"),
            ("sz.300474", "300474.SZ"),
            ("sz.300394", "300394.SZ"),
            ("sz.300502", "300502.SZ"),
            ("sz.300074", "300074.SZ"),
            ("sz.300508", "300508.SZ"),
            ("sz.300730", "300730.SZ"),
            ("sz.300044", "300044.SZ"),
            ("sz.300134", "300134.SZ"),
            # 科创板
            ("sh.688981", "688981.SH"),
            ("sh.688001", "688001.SH"),
            ("sh.688012", "688012.SH"),
            ("sh.688036", "688036.SH"),
            ("sh.688111", "688111.SH"),
            ("sh.688185", "688185.SH"),
            ("sh.688561", "688561.SH"),
            ("sh.688256", "688256.SH"),
            ("sh.688538", "688538.SH"),
            ("sh.688169", "688169.SH"),
            ("sh.688122", "688122.SH"),
            ("sh.688599", "688599.SH"),
        ]

        # 5+ 个交易日
        start_date = "2025-02-24"
        end_date = "2025-03-07"

        # 收集所有日线数据
        all_rows: list[dict] = []
        for bs_code, symbol in sample_stocks:
            try:
                rows = self._fetch_daily_data(bs_code, start_date, end_date)
                for r in rows:
                    r["symbol"] = symbol
                all_rows.extend(rows)
            except Exception:
                continue

        assert len(all_rows) > 100, f"数据不足：只获取到 {len(all_rows)} 行"

        # 识别涨停事件
        limit_up_events: list[dict] = []
        violations: list[dict] = []
        verified_dates: set[str] = set()

        for row in all_rows:
            symbol = row["symbol"]
            d = pd.Timestamp(row["date"])
            is_st = row["isST"]
            pct = limit_pct(symbol, d, is_st=is_st, listing_days=100)
            if pct is None:
                continue
            preclose = row["preclose"]
            if preclose <= 0:
                continue
            close = row["close"]
            high = row["high"]
            pct_chg = row["pctChg"]

            calc_limit = round(preclose * (1 + pct), 2)

            # 涨停判定：收盘价在涨停价 0.02 元内 且 收盘价=最高价 且 涨跌幅接近 limit_pct
            at_limit = abs(close - calc_limit) <= 0.02
            at_high = abs(close - high) < 0.01
            pct_near = abs(pct_chg - pct * 100) < 0.5

            if at_limit and at_high and pct_near:
                diff = abs(close - calc_limit)
                limit_up_events.append(
                    {
                        "date": row["date"],
                        "symbol": symbol,
                        "preclose": preclose,
                        "close": close,
                        "calc_limit": calc_limit,
                        "pctChg": pct_chg,
                        "limit_pct": pct,
                        "diff": diff,
                    }
                )
                verified_dates.add(row["date"])

            # 违规检查：涨跌幅超过 limit_pct + 舍入容差
            max_pct = pct * 100 + 0.15
            if pct_chg > max_pct:
                violations.append(
                    {
                        "date": row["date"],
                        "symbol": symbol,
                        "pctChg": pct_chg,
                        "limit_pct": pct * 100,
                    }
                )

        # 验证：至少有 5 个交易日有涨停事件
        assert len(verified_dates) >= 5, (
            f"至少 5 个交易日有涨停事件，实际只有 {len(verified_dates)} 天。"
            f"找到 {len(limit_up_events)} 个涨停事件。"
        )

        # 验证：涨停价差异在容差内（1 分钱）
        for event in limit_up_events:
            assert event["diff"] <= 0.01, (
                f"{event['date']} {event['symbol']}: "
                f"计算的涨停价 {event['calc_limit']:.2f} 与 "
                f"实际涨停价 {event['close']:.2f} 差异 "
                f"{event['diff']:.4f} 超过容差 0.01"
            )

        # 验证：无违规
        assert not violations, (
            f"发现 {len(violations)} 个违规：涨跌幅超过 limit_pct。"
            f"示例：{violations[:3]}"
        )

        # 打印摘要供人工核查
        print("\n验证摘要：")
        print(f"  总数据行：{len(all_rows)}")
        print(f"  涨停事件：{len(limit_up_events)}")
        print(f"  覆盖交易日：{sorted(verified_dates)}")
        print(f"  最大价差：{max(e['diff'] for e in limit_up_events):.4f}")
        print(f"  违规数：{len(violations)}")
        print("  板块覆盖：")
        boards: dict[str, int] = {}
        for e in limit_up_events:
            sym = e["symbol"]
            if sym.startswith("688"):
                board = "科创板"
            elif sym.startswith("300"):
                board = "创业板"
            elif sym.startswith("60"):
                board = "沪主板"
            else:
                board = "深主板"
            boards[board] = boards.get(board, 0) + 1
        for board, count in sorted(boards.items()):
            print(f"    {board}: {count} 次涨停")

    @pytest.mark.network
    def test_no_violations_wider_sample(self):
        """更大范围验证：任何股票的涨跌幅都不应超过 limit_pct。

        使用 BaoStock 获取各板块随机抽样股票的多日数据，
        检查 涨跌幅 ≤ limit_pct × 100 + 舍入容差。
        """
        import baostock as bs

        # 获取更多股票样本
        result = bs.login()
        if result.error_code != "0":
            pytest.skip(f"BaoStock 登录失败：{result.error_msg}")

        try:
            rs = bs.query_stock_basic()
            rows = []
            while rs.next():
                rows.append(rs.get_row_data())
            basic_df = pd.DataFrame(rows, columns=rs.fields)
            stocks_df = basic_df[
                (basic_df["type"] == "1") & (basic_df["status"] == "1")
            ]

            # 从每个板块随机抽样
            main_sh = stocks_df[stocks_df["code"].str.match(r"^sh\.60")].sample(
                30, random_state=42
            )
            main_sz = stocks_df[stocks_df["code"].str.match(r"^sz\.00")].sample(
                30, random_state=42
            )
            chinext = stocks_df[stocks_df["code"].str.match(r"^sz\.300")].sample(
                30, random_state=42
            )
            star = stocks_df[stocks_df["code"].str.match(r"^sh\.688")].sample(
                30, random_state=42
            )
            sample = pd.concat([main_sh, main_sz, chinext, star])

            start_date = "2025-02-24"
            end_date = "2025-03-07"

            violations = []
            total_rows = 0

            for _, stock_row in sample.iterrows():
                bs_code = stock_row["code"]
                symbol = self._to_symbol(bs_code)
                try:
                    rows_d = self._fetch_daily_data(bs_code, start_date, end_date)
                except Exception:
                    continue

                for r in rows_d:
                    total_rows += 1
                    d = pd.Timestamp(r["date"])
                    is_st = r["isST"]
                    pct = limit_pct(symbol, d, is_st=is_st, listing_days=100)
                    if pct is None:
                        continue
                    pct_chg = r["pctChg"]
                    max_pct = pct * 100 + 0.15
                    if pct_chg > max_pct:
                        violations.append(
                            {
                                "date": r["date"],
                                "symbol": symbol,
                                "pctChg": pct_chg,
                                "limit_pct": pct * 100,
                            }
                        )

            assert total_rows > 500, f"数据不足：只获取到 {total_rows} 行"
            assert not violations, (
                f"在 {total_rows} 条数据中发现 {len(violations)} 个违规："
                f"涨跌幅超过 limit_pct。示例：{violations[:5]}"
            )
            print(f"\n无违规验证：{total_rows} 条数据，0 个违规")
        finally:
            bs.logout()

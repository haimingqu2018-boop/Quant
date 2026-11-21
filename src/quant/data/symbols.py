"""证券代码的统一写法，以及到各数据源写法的转换。

项目内部一律使用 "600519.SH" 这种形式（6 位代码 + 交易所后缀）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

EXCHANGES = ("SH", "SZ", "BJ")

_TDX_MARKET = {"SZ": 0, "SH": 1, "BJ": 2}
_EM_MARKET = {"SZ": 0, "SH": 1, "BJ": 0}


@dataclass(frozen=True)
class Symbol:
    code: str
    exchange: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"\d{6}", self.code):
            raise ValueError(f"证券代码必须是 6 位数字：{self.code!r}")
        if self.exchange not in EXCHANGES:
            raise ValueError(f"未知交易所：{self.exchange!r}")

    @classmethod
    def parse(cls, text: str) -> Symbol:
        """接受 600519.SH、sh600519、sh.600519，以及不带交易所的 600519（按代码段推断）。"""
        s = text.strip().upper()
        if m := re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", s):
            return cls(m.group(1), m.group(2))
        if m := re.fullmatch(r"(SH|SZ|BJ)\.?(\d{6})", s):
            return cls(m.group(2), m.group(1))
        if re.fullmatch(r"\d{6}", s):
            return cls(s, infer_exchange(s))
        raise ValueError(f"无法识别的证券代码：{text!r}")

    def __str__(self) -> str:
        return f"{self.code}.{self.exchange}"

    @property
    def prefixed(self) -> str:
        """新浪、腾讯的写法：sh600519"""
        return f"{self.exchange.lower()}{self.code}"

    @property
    def baostock(self) -> str:
        """BaoStock 的写法：sh.600519"""
        return f"{self.exchange.lower()}.{self.code}"

    @property
    def em_secid(self) -> str:
        """东方财富的写法：1.600519"""
        return f"{_EM_MARKET[self.exchange]}.{self.code}"

    @property
    def tdx_market(self) -> int:
        """通达信的市场编号：深 0、沪 1、北 2"""
        return _TDX_MARKET[self.exchange]

    @property
    def kind(self) -> str:
        """按代码段判断品种：stock、fund（含 ETF、LOF）、cbond（可转债）。

        指数代码与股票代码段重叠（例如 000300），无法从代码判断，不在此列。
        """
        return classify(self.code, self.exchange)


def infer_exchange(code: str) -> str:
    """只对股票、场内基金、可转债的代码段做推断；其余要求显式写明交易所。"""
    if code.startswith(("60", "68", "50", "51", "52", "53", "55", "56", "58", "11")):
        return "SH"
    if code.startswith(("00", "30", "15", "16", "18", "12")):
        return "SZ"
    if code.startswith(("43", "83", "87", "88", "92")):
        return "BJ"
    raise ValueError(f"无法从代码段推断交易所，请写成 {code}.SH 这种形式")


def classify(code: str, exchange: str) -> str:
    if exchange == "BJ":
        return "stock"
    if exchange == "SH":
        if code.startswith(("60", "68")):
            return "stock"
        if code.startswith("5"):
            return "fund"
        if code.startswith("11"):
            return "cbond"
    if exchange == "SZ":
        if code.startswith(("00", "30")):
            return "stock"
        if code.startswith(("15", "16", "18")):
            return "fund"
        if code.startswith("12"):
            return "cbond"
    raise ValueError(f"无法判断品种：{code}.{exchange}")

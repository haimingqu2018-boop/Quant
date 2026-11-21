"""通达信行情服务器的除权除息记录。

这是找到的唯一能给出精确事件内容的免费来源：现金分红给到每 10 份的金额，份额拆分与合并给到精确比例。
同一批服务器的 K 线请求在本机被拒绝，但除权除息请求可用（2026-11-21 实测）。
"""

from __future__ import annotations

import socket

import pandas as pd

from quant.data.symbols import Symbol

NAME = "tdx_xdxr"

# 2026-11-21 实测能连上的服务器。全部失效时可在调用处传入新的列表。
HOSTS: tuple[tuple[str, int], ...] = (
    ("124.70.199.56", 7709),
    ("110.41.147.114", 7709),
    ("121.36.225.169", 7709),
    ("123.60.70.228", 7709),
    ("123.60.73.44", 7709),
    ("124.70.133.119", 7709),
    ("124.71.187.72", 7709),
    ("124.71.187.122", 7709),
    ("119.97.185.59", 7709),
    ("124.71.9.153", 7709),
    ("123.60.84.66", 7709),
    ("116.205.163.254", 7709),
    ("116.205.171.132", 7709),
    ("116.205.183.150", 7709),
)

COLUMNS = ["ex_date", "category", "cash_per_share", "bonus_ratio", "rights_ratio", "split_ratio"]
_DIVIDEND, _SPLIT = 1, 11
_MARKET = {"SZ": 0, "SH": 1, "BJ": 2}


class Client:
    """一次连接取多只证券。用完调用 close，或用 with。"""

    def __init__(self, hosts: tuple[tuple[str, int], ...] = HOSTS, timeout: float = 8.0) -> None:
        from tdxpy.hq import TdxHq_API

        self._api = None
        errors = []
        for host, port in hosts:
            try:
                socket.create_connection((host, port), timeout=2).close()
                api = TdxHq_API(raise_exception=True)
                if api.connect(host, port, time_out=timeout):
                    self._api, self.host = api, f"{host}:{port}"
                    return
            except Exception as exc:  # noqa: BLE001 逐个尝试，记录原因
                errors.append(f"{host}: {type(exc).__name__}")
        raise ConnectionError("通达信行情服务器全部连不上：" + "，".join(errors[:5]))

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._api is not None:
            try:
                self._api.disconnect()
            finally:
                self._api = None

    def fetch(self, symbol: Symbol) -> pd.DataFrame:
        rows = self._api.get_xdxr_info(_MARKET[symbol.exchange], symbol.code)
        return parse(rows)


def parse(rows: list[dict] | None) -> pd.DataFrame:
    """只保留会改变价格的两类记录：除权除息（1）和扩缩股（11）。股本变化等记录不影响价格。"""
    if not rows:
        return pd.DataFrame(columns=COLUMNS)
    out = []
    for row in rows:
        category = row.get("category")
        if category not in (_DIVIDEND, _SPLIT):
            continue
        ex_date = pd.Timestamp(year=row["year"], month=row["month"], day=row["day"])

        def number(key: str, r: dict = row) -> float:
            value = r.get(key)
            return float(value) if value is not None and value == value else 0.0

        if category == _DIVIDEND:
            out.append(
                {
                    "ex_date": ex_date,
                    "category": "dividend",
                    "cash_per_share": number("fenhong") / 10,
                    "bonus_ratio": number("songzhuangu") / 10,  # 每股送转
                    "rights_ratio": number("peigu") / 10,  # 每股配股
                    "split_ratio": 1.0,
                }
            )
        else:
            ratio = number("suogu")
            out.append(
                {
                    "ex_date": ex_date,
                    "category": "split",
                    "cash_per_share": 0.0,
                    "bonus_ratio": 0.0,
                    "rights_ratio": 0.0,
                    "split_ratio": ratio,  # 拆分后份额 = 拆分前份额 × ratio
                }
            )
    return pd.DataFrame(out, columns=COLUMNS).sort_values("ex_date").reset_index(drop=True)

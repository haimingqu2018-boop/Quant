"""日线数据源登记表。新增来源时在这里登记即可被命令行和比对工具使用。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pandas as pd

from quant.data.sources import bao, tdx_package, web
from quant.data.symbols import Symbol

DailyFetcher = Callable[[Symbol, str, date | None, date | None], pd.DataFrame]

DAILY_SOURCES: dict[str, DailyFetcher] = {
    tdx_package.NAME: tdx_package.fetch_daily,
    web.SINA: web.fetch_daily_sina,
    web.TENCENT: web.fetch_daily_tencent,
    bao.NAME: bao.fetch_daily,
}

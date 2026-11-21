"""数据源体检：逐个调用各免费数据源，记录是否可用、数据范围和耗时。

免费数据源大多抓取自公开网站，接口随时可能改名、限流或下线，所以体检要能随时重跑。
每一项都在独立线程里限时执行，单项失败或超时不影响其余项。
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

_DATE_COLUMNS = (
    "date",
    "日期",
    "trade_date",
    "calendar_date",
    "datetime",
    "净值日期",
    "dividOperateDate",
    "pubDate",
)


@dataclass
class Probe:
    source: str  # 数据的实际来源，例如 baostock、东方财富、新浪
    via: str  # 调用途径，例如 baostock、akshare、mootdx、http
    dataset: str  # 数据内容
    target: str  # 调用对象，便于复现
    run: Callable[[], Any]


@dataclass
class ProbeResult:
    source: str
    via: str
    dataset: str
    target: str
    ok: bool
    rows: int | None = None
    first: str | None = None
    last: str | None = None
    columns: str | None = None
    seconds: float = 0.0
    note: str = ""


def _summarize(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {"rows": None, "note": json.dumps(value, ensure_ascii=False)[:200]}
    if not isinstance(value, pd.DataFrame):
        raise TypeError(f"返回值不是表格：{type(value).__name__}")
    out: dict[str, Any] = {"rows": len(value), "columns": ",".join(map(str, value.columns))[:300]}
    if value.empty:
        return out
    series = None
    for name in _DATE_COLUMNS:
        if name in value.columns:
            series = value[name]
            break
    if series is None and isinstance(value.index, pd.DatetimeIndex):
        series = value.index.to_series()
    if series is not None:
        parsed = pd.to_datetime(series, errors="coerce").dropna()
        if len(parsed):
            out["first"] = parsed.min().strftime("%Y-%m-%d")
            out["last"] = parsed.max().strftime("%Y-%m-%d")
    return out


def run_probe(probe: Probe, timeout: float) -> ProbeResult:
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["value"] = probe.run()
        except BaseException as exc:  # noqa: BLE001 体检要记录任何失败原因
            box["error"] = f"{type(exc).__name__}: {exc}"

    started = time.perf_counter()
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    elapsed = round(time.perf_counter() - started, 2)
    base = {
        "source": probe.source,
        "via": probe.via,
        "dataset": probe.dataset,
        "target": probe.target,
        "seconds": elapsed,
    }
    if thread.is_alive():
        return ProbeResult(**base, ok=False, note=f"超时（>{timeout:.0f}s）")
    if "error" in box:
        return ProbeResult(**base, ok=False, note=box["error"][:300])
    try:
        summary = _summarize(box["value"])
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(**base, ok=False, note=f"{type(exc).__name__}: {exc}"[:300])
    if summary.get("rows") == 0:
        return ProbeResult(**base, ok=False, note="返回 0 行", columns=summary.get("columns"))
    return ProbeResult(**base, ok=True, **summary)


# ---------------------------------------------------------------- 各数据源的体检项

STOCK = ("600519", "SH")  # 贵州茅台
DELISTED = ("600432", "SH")  # 退市吉恩，2018 年退市，用来检查是否保留退市股历史
ETF = ("510300", "SH")  # 沪深300ETF
CBOND = ("113052", "SH")  # 兴业转债
CBOND_GONE = ("110059", "SH")  # 浦发转债，已到期摘牌，用来检查是否保留已摘牌转债历史


def _window(days: int = 45) -> tuple[date, date]:
    today = date.today()
    return today - timedelta(days=days), today


def _last_weekday_before(day: date) -> date:
    """今天之前最近的一个工作日（不考虑节假日，体检用足够）。"""
    day -= timedelta(days=1)
    while day.weekday() > 4:
        day -= timedelta(days=1)
    return day


def _baostock_probes() -> list[Probe]:
    import baostock as bs

    state = {"login": False}

    def query(method: str, *args: Any, **kwargs: Any) -> pd.DataFrame:
        if not state["login"]:
            result = bs.login()
            if result.error_code != "0":
                raise RuntimeError(f"登录失败：{result.error_msg}")
            state["login"] = True
        rs = getattr(bs, method)(*args, **kwargs)
        if rs.error_code != "0":
            raise RuntimeError(f"{rs.error_code} {rs.error_msg}")
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        return pd.DataFrame(rows, columns=rs.fields)

    start, end = _window()
    s, e = start.isoformat(), end.isoformat()
    fields = "date,code,open,high,low,close,preclose,volume,amount,turn,tradestatus,pctChg,isST"

    def bars(code: str, a: str, b: str) -> Callable[[], pd.DataFrame]:
        return lambda: query(
            "query_history_k_data_plus", code, fields, start_date=a, end_date=b,
            frequency="d", adjustflag="3",
        )  # fmt: skip

    def p(dataset: str, target: str, run: Callable[[], Any]) -> Probe:
        return Probe("BaoStock", "baostock", dataset, target, run)

    return [
        p("股票日线 未复权 近期", "sh.600519", bars("sh.600519", s, e)),
        p("股票日线 最早可得", "sh.600519", bars("sh.600519", "1990-01-01", "2002-12-31")),
        p("退市股日线", "sh.600432 2017", bars("sh.600432", "2017-01-01", "2017-12-31")),
        p("ETF 日线", "sh.510300", bars("sh.510300", s, e)),
        p("可转债日线", "sh.113052", bars("sh.113052", s, e)),
        p("指数日线", "sh.000300", bars("sh.000300", s, e)),
        p("交易日历", "近 45 天", lambda: query("query_trade_dates", start_date=s, end_date=e)),
        p(
            "复权因子（除权除息日）",
            "sh.600519",
            lambda: query(
                "query_adjust_factor", code="sh.600519", start_date="2015-01-01", end_date=e
            ),
        ),
        p("证券基础信息（含退市日期）", "全部", lambda: query("query_stock_basic")),
        p(
            "沪深300 历史时点成分",
            "2018-01-02",
            lambda: query("query_hs300_stocks", date="2018-01-02"),
        ),
        p("行业分类", "全部", lambda: query("query_stock_industry")),
        p(
            "季频财务（含公告日）",
            "sh.600519 2025Q4",
            lambda: query("query_profit_data", code="sh.600519", year=2025, quarter=4),
        ),
    ]


def _akshare_probes() -> list[Probe]:
    import akshare as ak

    start, end = _window()
    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    day = _last_weekday_before(end).strftime("%Y%m%d")

    def p(source: str, dataset: str, target: str, run: Callable[[], Any]) -> Probe:
        return Probe(source, "akshare", dataset, target, run)

    def call(name: str, **kwargs: Any) -> Callable[[], Any]:
        return lambda: getattr(ak, name)(**kwargs)

    return [
        # 东方财富
        p("东方财富", "股票日线 未复权 近期", "stock_zh_a_hist_em 600519",
          call("stock_zh_a_hist_em", symbol="600519", start_date=s, end_date=e, adjust="")),
        p("东方财富", "退市股日线", "stock_zh_a_hist_em 600432 2017",
          call("stock_zh_a_hist_em", symbol="600432", start_date="20170101", end_date="20171231")),
        p("东方财富", "ETF 日线", "fund_etf_hist_em 510300",
          call("fund_etf_hist_em", symbol="510300", start_date=s, end_date=e, adjust="")),
        p("东方财富", "ETF 列表与实时行情", "fund_etf_spot_em", call("fund_etf_spot_em")),
        p("东方财富", "指数日线", "index_zh_hist_em 000300",
          call("index_zh_hist_em", symbol="000300", start_date=s, end_date=e)),
        p("东方财富", "可转债列表与条款", "bond_cb_list_em", call("bond_cb_list_em")),
        p("东方财富", "可转债价值分析（溢价率历史）", "bond_cb_value_analysis_em 113052",
          call("bond_cb_value_analysis_em", symbol="113052")),
        p("东方财富", "可转债比价表", "bond_cb_comparison_em", call("bond_cb_comparison_em")),
        p("东方财富", "当前 ST 列表", "stock_zh_a_st_em", call("stock_zh_a_st_em")),
        p("东方财富", "停复牌", f"stock_tfp_em {day}", call("stock_tfp_em", date=day)),
        p("东方财富", "涨停池", f"stock_zt_pool_em {day}", call("stock_zt_pool_em", date=day)),
        p("东方财富", "分红送配明细", "stock_fhps_detail_em 600519",
          call("stock_fhps_detail_em", symbol="600519")),
        p("东方财富", "业绩报表（含公告日）", "stock_yjbb_em 20260930",
          call("stock_yjbb_em", date="20260930")),
        # 新浪
        p("新浪", "股票日线 未复权 近期", "stock_zh_a_hist_sina sh600519",
          call("stock_zh_a_hist_sina", symbol="sh600519", start_date=s, end_date=e, adjust="")),
        p("新浪", "退市股日线", "stock_zh_a_hist_sina sh600432 2017",
          call("stock_zh_a_hist_sina", symbol="sh600432", start_date="20170101",
               end_date="20171231", adjust="")),
        p("新浪", "ETF 日线（全历史）", "fund_etf_hist_sina sh510300",
          call("fund_etf_hist_sina", symbol="sh510300")),
        p("新浪", "ETF 分红", "fund_etf_dividend_sina sh510300",
          call("fund_etf_dividend_sina", symbol="sh510300")),
        p("新浪", "可转债日线（全历史）", "bond_cb_daily_sina sh113052",
          call("bond_cb_daily_sina", symbol="sh113052")),
        p("新浪", "已摘牌转债日线", "bond_cb_daily_sina sh110059",
          call("bond_cb_daily_sina", symbol="sh110059")),
        p("新浪", "指数日线（全历史）", "index_zh_daily_sina sh000300",
          call("index_zh_daily_sina", symbol="sh000300")),
        p("新浪", "交易日历（全历史）", "calendar_trade_date_hist_sina",
          call("calendar_trade_date_hist_sina")),
        # 腾讯
        p("腾讯", "股票日线 未复权 近期", "stock_zh_a_hist_tx sh600519",
          call("stock_zh_a_hist_tx", symbol="sh600519", start_date=s, end_date=e, adjust="")),
        p("腾讯", "ETF 日线", "stock_zh_a_hist_tx sh510300",
          call("stock_zh_a_hist_tx", symbol="sh510300", start_date=s, end_date=e, adjust="")),
        p("腾讯", "指数日线", "index_zh_daily_tx sh000300",
          call("index_zh_daily_tx", symbol="sh000300", start_date=s, end_date=e)),
        # 交易所官网
        p("上交所", "股票列表", "stock_info_sh_name_code", call("stock_info_sh_name_code")),
        p("深交所", "股票列表", "stock_info_sz_name_code", call("stock_info_sz_name_code")),
        p("上交所", "退市股票列表", "stock_info_sh_delist", call("stock_info_sh_delist")),
        p("深交所", "退市股票列表", "stock_info_sz_delist", call("stock_info_sz_delist")),
        p("深交所", "ETF 规模", "fund_etf_scale_szse", call("fund_etf_scale_szse")),
        # 中证指数、申万、巨潮、集思录
        p("中证指数", "指数成分与权重（当前）", "index_stock_cons_weight_csindex 000300",
          call("index_stock_cons_weight_csindex", symbol="000300")),
        p("中证指数", "指数日线", "index_hist_csindex 000300",
          call("index_hist_csindex", symbol="000300", start_date=s, end_date=e)),
        p("申万", "行业分类历史", "stock_industry_clf_hist_sw", call("stock_industry_clf_hist_sw")),
        p("巨潮资讯", "分红历史", "stock_dividend_cninfo 600519",
          call("stock_dividend_cninfo", symbol="600519")),
        p("集思录", "可转债强赎", "bond_cb_redeem_jsl", call("bond_cb_redeem_jsl")),
        p("集思录", "可转债实时（未登录）", "bond_cb_jsl", call("bond_cb_jsl")),
    ]  # fmt: skip


def _tdx_server_probes() -> list[Probe]:
    """通达信行情服务器（mootdx、pytdx 等库背后的协议）。tdxpy 没装就跳过。

    直接用 tdxpy 连接，不经 mootdx 的工厂方法，因为后者会在用户目录下生成配置文件。
    """
    try:
        from mootdx.consts import HQ_HOSTS
        from tdxpy.hq import TdxHq_API
    except ImportError:
        return []

    import socket

    state: dict[str, Any] = {}

    def api() -> Any:
        if "api" in state:
            return state["api"]
        for _, host, port in HQ_HOSTS:
            try:
                socket.create_connection((host, port), timeout=2).close()
            except OSError:
                continue
            client = TdxHq_API(raise_exception=True)
            if client.connect(host, port, time_out=8):
                state["api"] = client
                state["host"] = f"{host}:{port}"
                return client
        raise ConnectionError("候选服务器全部连不上")

    def frame(rows: Any) -> pd.DataFrame:
        if rows is None:
            raise RuntimeError("服务器返回空")
        return pd.DataFrame(rows)

    def p(dataset: str, target: str, run: Callable[[], Any]) -> Probe:
        return Probe("通达信行情服务器", "tdxpy", dataset, target, run)

    return [
        p("股票日线", "get_security_bars 600519",
          lambda: frame(api().get_security_bars(9, 1, "600519", 0, 30))),
        p("ETF 日线", "get_security_bars 510300",
          lambda: frame(api().get_security_bars(9, 1, "510300", 0, 30))),
        p("可转债日线", "get_security_bars 113052",
          lambda: frame(api().get_security_bars(9, 1, "113052", 0, 30))),
        p("指数日线", "get_index_bars 000300",
          lambda: frame(api().get_index_bars(9, 1, "000300", 0, 30))),
        p("除权除息记录（股票）", "get_xdxr_info 600519",
          lambda: frame(api().get_xdxr_info(1, "600519"))),
        p("除权除息记录（ETF）", "get_xdxr_info 510300",
          lambda: frame(api().get_xdxr_info(1, "510300"))),
        p("沪市证券列表", "get_security_list",
          lambda: frame(api().get_security_list(1, 0))),
    ]  # fmt: skip


def _http_probes() -> list[Probe]:
    import requests

    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}

    def get(url: str, **params: Any) -> requests.Response:
        response = requests.get(url, params=params or None, headers=headers, timeout=20)
        response.raise_for_status()
        return response

    def tencent() -> pd.DataFrame:
        payload = get(
            "https://web.ifzq.gtimg.cn/appstock/app/kline/kline", param="sh510300,day,,,30"
        ).json()
        rows = payload["data"]["sh510300"]["day"]
        return pd.DataFrame([r[:6] for r in rows], columns=["date", "o", "c", "h", "l", "v"])

    def sina() -> pd.DataFrame:
        rows = get(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "CN_MarketData.getKLineData",
            symbol="sh510300", scale=240, ma="no", datalen=30,
        ).json()  # fmt: skip
        return pd.DataFrame(rows).rename(columns={"day": "date"})

    def eastmoney() -> pd.DataFrame:
        payload = get(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            secid="1.510300", klt=101, fqt=0, lmt=30, end="20500101",
            fields1="f1,f2,f3", fields2="f51,f52,f53,f54,f55,f56,f57",
        ).json()  # fmt: skip
        rows = [line.split(",") for line in payload["data"]["klines"]]
        return pd.DataFrame(rows, columns=["date", "o", "c", "h", "l", "v", "amount"])

    def tdx_package() -> dict[str, Any]:
        # 只取第一个字节来读文件大小和更新时间。带上别的网站的 Referer 会被这台服务器拒绝（567）
        response = requests.get(
            "https://data.tdx.com.cn/vipdoc/hsjday.zip",
            headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"}, timeout=20,
        )  # fmt: skip
        response.raise_for_status()
        size = int(response.headers.get("Content-Range", "/0").rsplit("/", 1)[-1])
        return {
            "大小MB": round(size / 1e6, 1),
            "更新时间": response.headers.get("Last-Modified", ""),
        }

    def qlib_dump() -> dict[str, Any]:
        release = get(
            "https://api.github.com/repos/chenditc/investment_data/releases/latest"
        ).json()
        asset = max(release.get("assets") or [{}], key=lambda item: item.get("size", 0))
        return {
            "版本": release.get("tag_name"),
            "文件": asset.get("name"),
            "大小MB": round(asset.get("size", 0) / 1e6, 1),
        }

    def p(source: str, dataset: str, target: str, run: Callable[[], Any]) -> Probe:
        return Probe(source, "http", dataset, target, run)

    return [
        p("腾讯", "ETF 日线（直连接口）", "web.ifzq.gtimg.cn sh510300", tencent),
        p("新浪", "ETF 日线（直连接口）", "money.finance.sina.com.cn sh510300", sina),
        p("东方财富", "ETF 日线（直连接口）", "push2his.eastmoney.com 1.510300", eastmoney),
        p("通达信官网", "沪深京日线完整包（离线下载）", "data.tdx.com.cn hsjday.zip", tdx_package),
        p("GitHub chenditc/investment_data", "Qlib 格式日线数据包", "releases/latest", qlib_dump),
    ]


def _optional_probes() -> list[Probe]:
    """efinance、adata、tdxpy 不是项目依赖；装了就测，没装就跳过。"""
    probes: list[Probe] = []
    start, end = _window()
    try:
        import efinance as ef

        probes += [
            Probe("东方财富", "efinance", "股票日线", "stock.get_quote_history 600519",
                  lambda: ef.stock.get_quote_history(
                      "600519", beg=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"), fqt=0)),
            Probe("东方财富", "efinance", "ETF 日线", "stock.get_quote_history 510300",
                  lambda: ef.stock.get_quote_history(
                      "510300", beg=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"), fqt=0)),
            Probe("东方财富", "efinance", "可转债日线", "bond.get_quote_history 113052",
                  lambda: ef.bond.get_quote_history("113052")),
        ]  # fmt: skip
    except ImportError:
        pass
    try:
        import adata

        multi = "同花顺/百度/东财（多源）"
        probes += [
            Probe(multi, "adata", "股票日线", "stock.market.get_market 600519",
                  lambda: adata.stock.market.get_market(
                      stock_code="600519", k_type=1, start_date=start.isoformat(), adjust_type=0)),
            Probe(multi, "adata", "ETF 日线", "fund.market.get_market_etf 510300",
                  lambda: adata.fund.market.get_market_etf(
                      fund_code="510300", k_type=1, start_date=start.isoformat())),
            Probe(multi, "adata", "交易日历", "stock.info.trade_calendar 2026",
                  lambda: adata.stock.info.trade_calendar(year=2026)),
            Probe(multi, "adata", "可转债列表", "bond.info.all_convert_code",
                  lambda: adata.bond.info.all_convert_code()),
        ]  # fmt: skip
    except ImportError:
        pass
    return probes + _tdx_server_probes()


GROUPS: dict[str, Callable[[], list[Probe]]] = {
    "baostock": _baostock_probes,
    "akshare": _akshare_probes,
    "http": _http_probes,
    "optional": _optional_probes,
}


def run_all(
    groups: list[str] | None = None,
    timeout: float = 90.0,
    pause: float = 0.5,
    on_result: Callable[[ProbeResult], None] | None = None,
) -> list[ProbeResult]:
    results: list[ProbeResult] = []
    for name in groups or list(GROUPS):
        try:
            probes = GROUPS[name]()
        except Exception as exc:  # noqa: BLE001 库本身导入失败也要记下来
            result = ProbeResult(
                name, name, "加载", "-", ok=False, note=f"{type(exc).__name__}: {exc}"
            )
            results.append(result)
            if on_result:
                on_result(result)
            continue
        for probe in probes:
            result = run_probe(probe, timeout)
            results.append(result)
            if on_result:
                on_result(result)
            time.sleep(pause)  # 抓取类接口有访问频率限制
    return results


def save(results: list[ProbeResult], folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"probe_{datetime.now():%Y%m%d_%H%M%S}.json"
    payload = {
        "run_at": datetime.now().isoformat(timespec="seconds"),
        "ok": sum(r.ok for r in results),
        "total": len(results),
        "results": [asdict(r) for r in results],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

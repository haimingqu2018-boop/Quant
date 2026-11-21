"""数据获取层里不联网也能验证的部分：日线包下载的各个分支、BaoStock 的重试、导入是否正常。"""

import io
import zipfile

import pandas as pd
import pytest

from quant.data.sources import bao, tdx_package


class _Response:
    def __init__(self, body: bytes, modified: str) -> None:
        self.body = body
        self.headers = {"Last-Modified": modified}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start : start + chunk_size]


def _zip_bytes(names=("sh/lday/sh510300.day",)) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"\x00" * 32)
    return buffer.getvalue()


def _serve(monkeypatch, body: bytes, modified: str) -> list:
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(body, modified)

    monkeypatch.setattr(tdx_package.requests, "get", fake_get)
    return calls


def test_package_is_saved_under_the_servers_date_in_beijing_time(quant_home, monkeypatch):
    # 服务器时间 07:58 GMT 即北京时间 15:58，日期不变
    _serve(monkeypatch, _zip_bytes(), "Fri, 20 Nov 2026 07:58:50 GMT")
    path = tdx_package.download()
    assert path.name == "hsjday_20261120.zip"
    assert zipfile.ZipFile(path).namelist() == ["sh/lday/sh510300.day"]
    assert not list(path.parent.glob("*.part"))


def test_same_version_is_not_saved_twice(quant_home, monkeypatch):
    _serve(monkeypatch, _zip_bytes(), "Fri, 20 Nov 2026 07:58:50 GMT")
    first = tdx_package.download()
    stamp = first.stat().st_mtime_ns
    assert tdx_package.download() == first
    assert first.stat().st_mtime_ns == stamp


def test_new_version_is_downloaded_and_becomes_the_latest(quant_home, monkeypatch):
    # 阶段 0 没能验证的分支：服务器换了新版本
    _serve(monkeypatch, _zip_bytes(), "Fri, 20 Nov 2026 07:58:50 GMT")
    old = tdx_package.download()
    _serve(monkeypatch, _zip_bytes(("sh/lday/sh510300.day", "sz/lday/sz159915.day")),
           "Mon, 23 Nov 2026 08:01:00 GMT")  # fmt: skip
    new = tdx_package.download()
    assert new.name == "hsjday_20261123.zip" and old.exists()
    assert tdx_package.latest_package() == new


def test_late_evening_utc_rolls_over_to_the_next_day_in_beijing(quant_home, monkeypatch):
    _serve(monkeypatch, _zip_bytes(), "Fri, 20 Nov 2026 16:30:00 GMT")  # 北京时间 21 日 00:30
    assert tdx_package.download().name == "hsjday_20261121.zip"


def test_corrupt_download_leaves_no_package(quant_home, monkeypatch):
    _serve(monkeypatch, b"this is not a zip file", "Fri, 20 Nov 2026 07:58:50 GMT")
    with pytest.raises(zipfile.BadZipFile):
        tdx_package.download()
    assert not list(tdx_package.package_dir().glob("hsjday_*.zip"))
    with pytest.raises(FileNotFoundError):
        tdx_package.latest_package()


def test_suspended_placeholder_rows_are_dropped(quant_home, monkeypatch):
    import struct

    from quant.data.symbols import Symbol

    def record(day, o, h, low, c, volume):
        return struct.pack("<IIIIIfII", day, o, h, low, c, 1.0, volume, 65536)

    data = (
        record(20220901, 983, 996, 978, 982, 1938057899)
        + record(20220902, 982, 982, 982, 982, 0)  # 停牌日的占位记录
        + record(20220905, 2715, 2730, 2700, 2713, 500000)
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("sh/lday/sh512100.day", data)
    _serve(monkeypatch, buffer.getvalue(), "Fri, 20 Nov 2026 07:58:50 GMT")
    tdx_package.download()
    frame = tdx_package.fetch_daily(Symbol.parse("512100.SH"), "fund")
    assert frame["date"].dt.strftime("%Y-%m-%d").tolist() == ["2022-09-01", "2022-09-05"]


# ---- BaoStock


class _Result:
    def __init__(self, rows, error_code="0", fail_after=None):
        self.error_code, self.error_msg = error_code, "网络接收错误" if error_code != "0" else ""
        self.fields = ["a", "b"]
        self._rows, self._i, self._fail_after = rows, 0, fail_after

    def next(self):
        if self._fail_after is not None and self._i >= self._fail_after:
            self.error_code, self.error_msg = "10002007", "网络接收错误"
            return False
        self._i += 1
        return self._i <= len(self._rows)

    def get_row_data(self):
        return self._rows[self._i - 1]


def test_query_retries_then_succeeds():
    attempts = [_Result([], "10002007"), _Result([["1", "2"]])]
    frame = bao.query(lambda: attempts.pop(0), pause=0)
    assert frame.to_dict("records") == [{"a": "1", "b": "2"}]


def test_query_gives_up_after_retries():
    with pytest.raises(RuntimeError, match="重试 2 次后仍失败"):
        bao.query(lambda: _Result([], "10002007"), retries=2, pause=0)


def test_truncated_result_is_an_error_not_a_short_table():
    # 翻页中途断开时，已经取到的行不完整，不能当成完整结果返回
    with pytest.raises(RuntimeError, match="取数中断"):
        bao.read_all(_Result([["1", "2"], ["3", "4"], ["5", "6"]], fail_after=2))


def test_data_source_libraries_import():
    # 阶段 0 交付时 akshare 因为依赖被误删而无法导入，当时没有任何测试能发现
    import akshare
    import baostock  # noqa: F401
    import tdxpy  # noqa: F401

    assert hasattr(akshare, "fund_etf_dividend_sina")
    assert hasattr(akshare, "calendar_trade_date_hist_sina")


def test_calendar_reconcile_rejects_disagreement():
    from quant.data import calendar

    a = pd.DatetimeIndex(["2026-11-18", "2026-11-19", "2026-11-20"])
    b = pd.DatetimeIndex(["2026-11-18", "2026-11-20", "2026-11-23"])
    with pytest.raises(calendar.CalendarError, match="不一致"):
        calendar.reconcile(a, b)
    longer = pd.DatetimeIndex(["2026-11-19", "2026-11-20", "2026-11-23"])
    merged = calendar.reconcile(a, longer)  # 重叠部分一致，取并集
    assert len(merged) == 4

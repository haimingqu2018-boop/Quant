"""数据域 API 测试。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.api


class TestDataHealthAPI:
    """数据健康度 API 测试。"""

    async def test_health_returns_200(self, api_client):
        """GET /api/data/health 返回 200。"""
        resp = await api_client.get("/api/data/health")
        assert resp.status_code == 200

    async def test_health_has_sources(self, api_client):
        """返回结果包含 sources 字段。"""
        resp = await api_client.get("/api/data/health")
        data = resp.json()
        assert "sources" in data
        assert isinstance(data["sources"], list)

    async def test_health_has_date(self, api_client):
        """返回结果包含 date 字段。"""
        resp = await api_client.get("/api/data/health")
        data = resp.json()
        assert "date" in data


class TestDataUpdateAPI:
    """数据更新 API 测试。"""

    async def test_update_creates_task(self, api_client):
        """POST /api/data/update 创建任务。"""
        resp = await api_client.post("/api/data/update")
        assert resp.status_code == 200
        data = resp.json()
        assert "task_id" in data
        assert len(data["task_id"]) > 0

    async def test_update_task_status_not_found(self, api_client):
        """GET /api/data/update/{task_id} 查询不存在的任务返回错误。"""
        resp = await api_client.get("/api/data/update/nonexistent")
        assert resp.status_code == 200
        data = resp.json()
        assert "error" in data or "status" in data


class TestDataSymbolsAPI:
    """标的管理 API 测试。"""

    async def test_symbols_returns_200(self, api_client):
        """GET /api/data/symbols 返回 200。"""
        resp = await api_client.get("/api/data/symbols")
        assert resp.status_code == 200

    async def test_symbols_has_symbols_list(self, api_client):
        """返回结果包含 symbols 列表。"""
        resp = await api_client.get("/api/data/symbols")
        data = resp.json()
        assert "symbols" in data
        assert isinstance(data["symbols"], list)

    async def test_symbols_has_benchmark(self, api_client):
        """返回结果包含 benchmark。"""
        resp = await api_client.get("/api/data/symbols")
        data = resp.json()
        assert "benchmark" in data

    async def test_symbols_filter_stock(self, api_client):
        """GET /api/data/symbols?kind=stock 过滤股票。"""
        resp = await api_client.get("/api/data/symbols?kind=stock")
        assert resp.status_code == 200
        data = resp.json()
        assert "symbols" in data

    async def test_symbols_filter_etf(self, api_client):
        """GET /api/data/symbols?kind=etf 过滤 ETF。"""
        resp = await api_client.get("/api/data/symbols?kind=etf")
        assert resp.status_code == 200
        data = resp.json()
        assert "symbols" in data

    async def test_symbol_detail_not_found(self, api_client):
        """GET /api/data/symbols/{symbol} 不存在的标的返回错误。"""
        resp = await api_client.get("/api/data/symbols/NONEXISTENT999")
        assert resp.status_code == 200
        data = resp.json()
        # 可能返回 error 或空数据
        assert "error" in data or "symbol" in data


class TestDataCalendarAPI:
    """交易日历 API 测试。"""

    async def test_calendar_returns_200(self, api_client):
        """GET /api/data/calendar 返回 200。"""
        resp = await api_client.get("/api/data/calendar")
        assert resp.status_code == 200

    async def test_calendar_has_trading_days(self, api_client):
        """返回结果包含 trading_days。"""
        resp = await api_client.get("/api/data/calendar")
        data = resp.json()
        assert "trading_days" in data
        assert isinstance(data["trading_days"], list)

    async def test_calendar_has_signal_days(self, api_client):
        """返回结果包含 signal_days。"""
        resp = await api_client.get("/api/data/calendar")
        data = resp.json()
        assert "signal_days" in data
        assert isinstance(data["signal_days"], list)

    async def test_calendar_has_year_month(self, api_client):
        """返回结果包含 year 和 month。"""
        resp = await api_client.get("/api/data/calendar")
        data = resp.json()
        assert "year" in data
        assert "month" in data

"""研究域 API 测试。

覆盖研究域的所有 API 端点：
- POST /api/research/backtest — 启动回测
- GET /api/research/backtest/{task_id} — 查询回测状态
- GET /api/research/backtests — 回测列表
- GET /api/research/backtests/{task_id} — 回测详情
- GET /api/research/trials — 试验列表
- GET /api/research/protocol — 协议
- GET /api/research/universes — 标的池列表
- GET /api/research/strategies — 策略列表
- GET /api/research/schedule — 排程
- POST /api/research/factor-ic — 因子分析
"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.api


@pytest.mark.api
class TestBacktestAPI:
    """回测相关 API 测试。"""

    async def test_backtests_list_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/research/backtests 返回 200。"""
        resp = await api_client.get("/api/research/backtests")
        assert resp.status_code == 200

    async def test_backtests_list_structure(self, api_client: httpx.AsyncClient):
        """回测列表响应结构正确。"""
        resp = await api_client.get("/api/research/backtests")
        data = resp.json()
        assert "backtests" in data
        assert "count" in data
        assert isinstance(data["backtests"], list)

    async def test_backtest_detail_nonexistent(self, api_client: httpx.AsyncClient):
        """GET /api/research/backtests/{task_id} 不存在的任务返回错误信息。"""
        resp = await api_client.get("/api/research/backtests/nonexistent123")
        assert resp.status_code == 200
        data = resp.json()
        assert "error" in data or data.get("status") == "not_found"

    async def test_backtest_progress_nonexistent(self, api_client: httpx.AsyncClient):
        """GET /api/research/backtest/{task_id} 不存在的任务返回错误信息。"""
        resp = await api_client.get("/api/research/backtest/nonexistent123")
        assert resp.status_code == 200
        data = resp.json()
        assert "error" in data or data.get("status") == "not_found"

    async def test_backtest_create_missing_params(self, api_client: httpx.AsyncClient):
        """POST /api/research/backtest 缺少参数应能处理（返回 task_id 或错误）。"""
        resp = await api_client.post("/api/research/backtest", json={})
        assert resp.status_code == 200
        data = resp.json()
        # 可能返回 task_id 或者 error
        assert "task_id" in data or "error" in data


@pytest.mark.api
class TestTrialsAPI:
    """试验列表 API 测试。"""

    async def test_trials_list_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/research/trials 返回 200。"""
        resp = await api_client.get("/api/research/trials")
        assert resp.status_code == 200

    async def test_trials_list_structure(self, api_client: httpx.AsyncClient):
        """试验列表响应结构正确。"""
        resp = await api_client.get("/api/research/trials")
        data = resp.json()
        assert "trials" in data
        assert "count" in data
        assert isinstance(data["trials"], list)


@pytest.mark.api
class TestProtocolAPI:
    """研究协议 API 测试。"""

    async def test_protocol_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/research/protocol 返回 200。"""
        resp = await api_client.get("/api/research/protocol")
        assert resp.status_code == 200

    async def test_protocol_structure(self, api_client: httpx.AsyncClient):
        """协议响应结构正确。"""
        resp = await api_client.get("/api/research/protocol")
        data = resp.json()
        # 可能返回协议内容或错误
        assert "periods" in data or "error" in data
        if "periods" in data:
            assert "holdout_start" in data or "grid" in data


@pytest.mark.api
class TestUniversesAPI:
    """标的池列表 API 测试。"""

    async def test_universes_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/research/universes 返回 200。"""
        resp = await api_client.get("/api/research/universes")
        assert resp.status_code == 200

    async def test_universes_structure(self, api_client: httpx.AsyncClient):
        """标的池列表响应结构正确。"""
        resp = await api_client.get("/api/research/universes")
        data = resp.json()
        assert "universes" in data
        assert isinstance(data["universes"], list)
        assert len(data["universes"]) > 0
        # 验证每个标的池有 id 和 name
        for universe in data["universes"]:
            assert "id" in universe
            assert "name" in universe


@pytest.mark.api
class TestStrategiesAPI:
    """策略列表 API 测试。"""

    async def test_strategies_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/research/strategies 返回 200。"""
        resp = await api_client.get("/api/research/strategies")
        assert resp.status_code == 200

    async def test_strategies_structure(self, api_client: httpx.AsyncClient):
        """策略列表响应结构正确。"""
        resp = await api_client.get("/api/research/strategies")
        data = resp.json()
        assert "strategies" in data or "error" in data
        if "strategies" in data:
            assert isinstance(data["strategies"], list)
            for strategy in data["strategies"]:
                assert "type" in strategy
                assert "name" in strategy


@pytest.mark.api
class TestScheduleAPI:
    """排程 API 测试。"""

    async def test_schedule_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/research/schedule 返回 200。"""
        resp = await api_client.get("/api/research/schedule")
        assert resp.status_code == 200

    async def test_schedule_structure(self, api_client: httpx.AsyncClient):
        """排程响应结构正确。"""
        resp = await api_client.get("/api/research/schedule")
        data = resp.json()
        assert "frequency" in data or "error" in data
        if "frequency" in data:
            assert "signal_days" in data
            assert "count" in data
            assert isinstance(data["signal_days"], list)


@pytest.mark.api
class TestFactorICAPI:
    """因子分析 API 测试。"""

    async def test_factor_ic_demo_returns_200(self, api_client: httpx.AsyncClient):
        """POST /api/research/factor-ic demo 因子返回 200。"""
        resp = await api_client.post("/api/research/factor-ic", json={"factor": "demo"})
        assert resp.status_code == 200

    async def test_factor_ic_demo_structure(self, api_client: httpx.AsyncClient):
        """因子分析响应结构正确。"""
        resp = await api_client.post("/api/research/factor-ic", json={"factor": "demo"})
        data = resp.json()
        assert "ic_stats" in data or "error" in data
        if "ic_stats" in data:
            assert "ic_series" in data
            assert "quantile_returns" in data

    async def test_factor_ic_unsupported_factor(self, api_client: httpx.AsyncClient):
        """POST /api/research/factor-ic 不支持的因子返回错误。"""
        resp = await api_client.post("/api/research/factor-ic", json={"factor": "unknown"})
        assert resp.status_code == 200
        data = resp.json()
        assert "error" in data

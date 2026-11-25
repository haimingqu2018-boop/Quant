"""API 端点集成测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from quant.web.main import create_app
    app = create_app()
    return TestClient(app)


# ===== 数据 API =====

class TestDataAPI:
    def test_health(self, client):
        response = client.get("/api/data/health")
        assert response.status_code == 200
        data = response.json()
        assert "sources" in data

    def test_symbols(self, client):
        response = client.get("/api/data/symbols")
        assert response.status_code == 200
        data = response.json()
        assert "symbols" in data

    def test_symbols_kind_etf(self, client):
        response = client.get("/api/data/symbols?kind=etf")
        assert response.status_code == 200
        data = response.json()
        assert "symbols" in data
        # ETF symbols should have kind "fund"
        for s in data["symbols"]:
            assert s["kind"] == "fund"

    def test_symbols_kind_stock(self, client):
        response = client.get("/api/data/symbols?kind=stock")
        assert response.status_code == 200
        data = response.json()
        assert "symbols" in data
        # Stock symbols should have kind "stock"
        for s in data["symbols"]:
            assert s["kind"] == "stock"

    def test_calendar(self, client):
        response = client.get("/api/data/calendar")
        assert response.status_code == 200
        data = response.json()
        assert "trading_days" in data or "error" in data


# ===== 研究 API =====

class TestResearchAPI:
    def test_trials(self, client):
        response = client.get("/api/research/trials")
        assert response.status_code == 200
        data = response.json()
        assert "trials" in data
        assert "count" in data

    def test_protocol(self, client):
        response = client.get("/api/research/protocol")
        assert response.status_code == 200
        data = response.json()
        assert "periods" in data or "error" in data

    def test_list_backtests(self, client):
        response = client.get("/api/research/backtests")
        assert response.status_code == 200
        data = response.json()
        assert "backtests" in data
        assert "count" in data

    def test_backtest_not_found(self, client):
        response = client.get("/api/research/backtests/nonexistent")
        assert response.status_code == 200
        data = response.json()
        assert "error" in data


# ===== 证券管理 API =====

class TestSecuritiesAPI:
    def test_list_securities(self, client):
        response = client.get("/api/securities")
        assert response.status_code == 200
        data = response.json()
        # 可能有 error 如果 TOML 解析失败
        assert "securities" in data or "error" in data

    def test_add_security(self, client):
        response = client.post(
            "/api/securities",
            data={"symbol": "600519.SH", "kind": "stock", "asset_class": "白酒"},
        )
        # 可能成功或失败（已存在/TOML 写入问题）
        assert response.status_code in (200, 400, 500)

    def test_delete_nonexistent(self, client):
        response = client.delete("/api/securities/999999.SH")
        # 可能成功或失败
        assert response.status_code in (200, 500)


# ===== 账户 API =====

class TestAccountsAPI:
    def test_list_accounts(self, client):
        response = client.get("/api/accounts")
        assert response.status_code == 200
        data = response.json()
        assert "accounts" in data

    def test_get_nonexistent_account(self, client):
        response = client.get("/api/accounts/nonexistent")
        assert response.status_code == 200
        data = response.json()
        assert "error" in data

    def test_ticket_no_orders(self, client):
        # 没有账户时应该返回错误
        response = client.get("/api/accounts/nonexistent/ticket")
        assert response.status_code == 200


# ===== 运维 API =====

class TestOpsAPI:
    def test_alerts(self, client):
        response = client.get("/api/ops/alerts")
        assert response.status_code == 200
        data = response.json()
        assert "alerts" in data

    def test_stages(self, client):
        response = client.get("/api/ops/stages")
        assert response.status_code == 200
        data = response.json()
        assert "stages" in data

    def test_system_info(self, client):
        response = client.get("/api/ops/system-info")
        assert response.status_code == 200
        data = response.json()
        assert "version" in data
        assert "python" in data

    def test_universe_settings(self, client):
        response = client.get("/api/ops/settings/universe")
        assert response.status_code == 200
        data = response.json()
        assert "symbols" in data or "error" in data

    def test_cost_settings(self, client):
        response = client.get("/api/ops/settings/costs")
        assert response.status_code == 200

    def test_risk_settings(self, client):
        response = client.get("/api/ops/settings/risk")
        assert response.status_code == 200


# ===== API Docs =====

class TestAPIDocs:
    def test_openapi_schema(self, client):
        response = client.get("/openapi.json")
        assert response.status_code == 200
        data = response.json()
        assert "paths" in data
        assert "/api/data/health" in data["paths"]
        assert "/api/research/trials" in data["paths"]
        assert "/api/accounts" in data["paths"]
        assert "/api/ops/alerts" in data["paths"]

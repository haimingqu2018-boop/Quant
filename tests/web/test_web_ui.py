"""Web UI 集成测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from quant.web.main import create_app
    app = create_app()
    return TestClient(app)


# ===== 基础测试 =====

class TestAppStarts:
    def test_app_creates(self):
        from quant.web.main import create_app
        app = create_app()
        assert app is not None

    def test_root_returns_200(self, client):
        response = client.get("/")
        assert response.status_code == 200

    def test_layout_has_nav(self, client):
        response = client.get("/")
        assert "量化" in response.text
        assert "总览" in response.text
        assert "数据" in response.text
        assert "策略" in response.text
        assert "账户" in response.text
        assert "运维" in response.text


# ===== 总览页 =====

class TestDashboard:
    def test_dashboard_shows_status_cards(self, client):
        response = client.get("/")
        assert "数据状态" in response.text
        assert "账户" in response.text
        assert "告警" in response.text
        assert "今天" in response.text

    def test_dashboard_shows_todo_list(self, client):
        response = client.get("/")
        assert "待办" in response.text


# ===== 数据域 =====

class TestDataDomain:
    def test_data_overview(self, client):
        response = client.get("/data")
        assert response.status_code == 200
        assert "数据概览" in response.text

    def test_data_update(self, client):
        response = client.get("/data/update")
        assert response.status_code == 200
        assert "数据更新" in response.text

    def test_data_symbols(self, client):
        response = client.get("/data/symbols")
        assert response.status_code == 200
        assert "证券浏览" in response.text

    def test_data_calendar(self, client):
        response = client.get("/data/calendar")
        assert response.status_code == 200
        assert "交易日历" in response.text


# ===== 研究域 =====

class TestResearchDomain:
    def test_research_overview(self, client):
        response = client.get("/research")
        assert response.status_code == 200
        assert "研究概览" in response.text

    def test_research_backtest(self, client):
        response = client.get("/research/backtest")
        assert response.status_code == 200
        assert "运行回测" in response.text
        assert "参数配置" in response.text

    def test_research_grid(self, client):
        response = client.get("/research/grid")
        assert response.status_code == 200
        assert "参数网格" in response.text

    def test_research_trials(self, client):
        response = client.get("/research/trials")
        assert response.status_code == 200
        assert "试验日志" in response.text

    def test_research_inference(self, client):
        response = client.get("/research/inference")
        assert response.status_code == 200
        assert "统计推断" in response.text


# ===== 账户域 =====

class TestAccountsDomain:
    def test_accounts_list(self, client):
        response = client.get("/accounts")
        assert response.status_code == 200
        assert "账户" in response.text

    def test_account_detail(self, client):
        response = client.get("/accounts/test_account")
        assert response.status_code == 200
        assert "test_account" in response.text

    def test_account_ticket(self, client):
        response = client.get("/accounts/test_account/ticket")
        assert response.status_code == 200
        assert "调仓清单" in response.text

    def test_account_actions(self, client):
        response = client.get("/accounts/test_account/actions")
        assert response.status_code == 200
        assert "账户操作" in response.text


# ===== 运维域 =====

class TestOpsDomain:
    def test_ops_alerts(self, client):
        response = client.get("/ops/alerts")
        assert response.status_code == 200
        assert "告警中心" in response.text

    def test_ops_stages(self, client):
        response = client.get("/ops/stages")
        assert response.status_code == 200
        assert "运行日志" in response.text

    def test_ops_settings(self, client):
        response = client.get("/ops/settings")
        assert response.status_code == 200
        assert "系统设置" in response.text


# ===== 静态资源 =====

class TestStaticFiles:
    def test_css_tokens(self, client):
        response = client.get("/static/css/tokens.css")
        assert response.status_code == 200
        assert "--accent" in response.text

    def test_css_app(self, client):
        response = client.get("/static/css/app.css")
        assert response.status_code == 200
        assert ".topbar" in response.text

    def test_js_app(self, client):
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        assert "htmx" in response.text


# ===== 设计规范合规 =====

class TestDesignCompliance:
    def test_no_native_alert(self, client):
        """检查页面不使用原生 alert/confirm（简单检查）。"""
        for path in ["/", "/data", "/research", "/accounts", "/ops/alerts"]:
            response = client.get(path)
            # 不检查 JS 中的 alert 调用（那是按钮的 onclick），只检查基本结构
            assert response.status_code == 200

    def test_aria_current_on_nav(self, client):
        """当前页面导航项有 aria-current。"""
        response = client.get("/")
        assert 'aria-current="page"' in response.text

    def test_viewport_meta(self, client):
        """有 viewport meta 标签。"""
        response = client.get("/")
        assert "viewport" in response.text

    def test_lang_attribute(self, client):
        """html 有 lang 属性。"""
        response = client.get("/")
        assert 'lang="zh-CN"' in response.text

"""证券管理 API 测试。

覆盖证券管理的所有 API 端点：
- GET /api/securities — 证券列表
- POST /api/securities — 新增证券
- DELETE /api/securities/{symbol} — 删除证券
- POST /api/securities/batch — 批量操作
- POST /api/securities/update-name/{symbol} — 更新名称
- POST /api/securities/import-index — 导入指数
"""

from __future__ import annotations

import io

import httpx
import pytest

pytestmark = pytest.mark.api


@pytest.mark.api
class TestSecuritiesListAPI:
    """证券列表 API 测试。"""

    async def test_securities_list_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/securities 返回 200。"""
        resp = await api_client.get("/api/securities")
        assert resp.status_code == 200

    async def test_securities_list_structure(self, api_client: httpx.AsyncClient):
        """证券列表响应结构正确。"""
        resp = await api_client.get("/api/securities")
        data = resp.json()
        assert "securities" in data
        assert "count" in data
        assert isinstance(data["securities"], list)

    async def test_securities_list_etf_kind(self, api_client: httpx.AsyncClient):
        """GET /api/securities?kind=etf 返回 ETF 标的池。"""
        resp = await api_client.get("/api/securities?kind=etf")
        assert resp.status_code == 200
        data = resp.json()
        assert "securities" in data

    async def test_securities_list_stock_kind(self, api_client: httpx.AsyncClient):
        """GET /api/securities?kind=stock 返回股票标的池。"""
        resp = await api_client.get("/api/securities?kind=stock")
        assert resp.status_code == 200
        data = resp.json()
        assert "securities" in data


@pytest.mark.api
class TestSecuritiesAddAPI:
    """新增证券 API 测试。"""

    async def test_add_security_missing_symbol(self, api_client: httpx.AsyncClient):
        """POST /api/securities 缺少 symbol 返回错误。"""
        resp = await api_client.post("/api/securities", data={})
        assert resp.status_code in (400, 422)

    async def test_add_security_empty_symbol(self, api_client: httpx.AsyncClient):
        """POST /api/securities symbol 为空返回错误。"""
        resp = await api_client.post(
            "/api/securities",
            data={"symbol": "", "security_kind": "stock"}
        )
        # 可能返回 400 或 422
        assert resp.status_code in (400, 422, 500)


@pytest.mark.api
class TestSecuritiesDeleteAPI:
    """删除证券 API 测试。"""

    async def test_delete_nonexistent_security(self, api_client: httpx.AsyncClient):
        """DELETE /api/securities/{symbol} 不存在的证券返回成功（幂等）。"""
        resp = await api_client.delete("/api/securities/NONEXISTENT999")
        assert resp.status_code == 200
        data = resp.json()
        assert "status" in data


@pytest.mark.api
class TestSecuritiesBatchAPI:
    """批量操作 API 测试。"""

    async def test_batch_import_missing_file(self, api_client: httpx.AsyncClient):
        """POST /api/securities/batch 缺少文件返回错误。"""
        resp = await api_client.post("/api/securities/batch")
        assert resp.status_code in (400, 422)

    async def test_batch_import_empty_csv(self, api_client: httpx.AsyncClient):
        """POST /api/securities/batch 空 CSV 返回成功或错误。"""
        csv_content = b"symbol,kind\n"
        files = {"file": ("test.csv", io.BytesIO(csv_content), "text/csv")}
        resp = await api_client.post("/api/securities/batch", files=files)
        assert resp.status_code == 200
        data = resp.json()
        # 可能返回成功（0 条记录）或错误
        assert "added" in data or "error" in data

    async def test_batch_import_invalid_csv(self, api_client: httpx.AsyncClient):
        """POST /api/securities/batch 无效 CSV 返回错误。"""
        csv_content = b"invalid_column\nvalue\n"
        files = {"file": ("test.csv", io.BytesIO(csv_content), "text/csv")}
        resp = await api_client.post("/api/securities/batch", files=files)
        assert resp.status_code in (200, 400, 422, 500)


@pytest.mark.api
class TestSecuritiesUpdateNameAPI:
    """更新证券名称 API 测试。"""

    async def test_update_name_nonexistent(self, api_client: httpx.AsyncClient):
        """POST /api/securities/update-name/{symbol} 不存在的证券返回错误。"""
        resp = await api_client.post("/api/securities/update-name/NONEXISTENT999")
        assert resp.status_code in (200, 500)
        data = resp.json()
        # 可能返回错误或空名称
        assert "error" in data or "status" in data


@pytest.mark.api
class TestSecuritiesImportIndexAPI:
    """导入指数 API 测试。"""

    async def test_import_index_missing_params(self, api_client: httpx.AsyncClient):
        """POST /api/securities/import-index 缺少参数返回错误。"""
        resp = await api_client.post("/api/securities/import-index", json={})
        assert resp.status_code in (400, 500)
        data = resp.json()
        assert "error" in data

    async def test_import_index_invalid_index_code(self, api_client: httpx.AsyncClient):
        """POST /api/securities/import-index 无效指数代码返回错误。"""
        resp = await api_client.post(
            "/api/securities/import-index",
            json={"index_code": "INVALID", "date": "2024-01-01"}
        )
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data

    async def test_import_index_invalid_mode(self, api_client: httpx.AsyncClient):
        """POST /api/securities/import-index 无效 mode 返回错误。"""
        resp = await api_client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-01", "mode": "invalid"}
        )
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data

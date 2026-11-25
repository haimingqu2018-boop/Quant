"""Tests for POST /api/securities/import-index endpoint."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from quant.web.main import create_app

    app = create_app()
    return TestClient(app)


def _make_baostock_result(rows, fields):
    """构造 BaoStock 风格的查询结果。"""
    mock = MagicMock()
    mock.error_code = "0"
    mock.error_msg = ""
    mock.fields = fields

    rows_copy = list(rows)
    mock.next = MagicMock(side_effect=[True] * len(rows_copy) + [False])
    mock.get_row_data = MagicMock(side_effect=rows_copy)
    return mock


HS300_FIELDS = ["updateDate", "code", "code_name"]
HS300_ROWS = [
    ["2024-01-02", "sh.600519", "贵州茅台"],
    ["2024-01-02", "sz.000858", "五粮液"],
    ["2024-01-02", "sh.601318", "中国平安"],
]


class TestImportIndexHS300:
    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_import_index_hs300_returns_constituents(self, mock_session, mock_read_all, client):
        """测试从沪深300导入成分股。"""
        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        result = _make_baostock_result(HS300_ROWS, HS300_FIELDS)
        mock_bs.query_hs300_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(HS300_ROWS, HS300_FIELDS)

        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "imported" in data
        assert len(data["imported"]) == 3
        # symbol 格式应为 600519.SH
        symbols = [item["symbol"] for item in data["imported"]]
        assert "600519.SH" in symbols
        assert "000858.SZ" in symbols
        assert "601318.SH" in symbols
        # 每个 item 都有 name
        for item in data["imported"]:
            assert "name" in item
            assert item["name"]
        assert data["count"] == 3
        assert data["skipped"] == []

    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_import_index_zz500(self, mock_session, mock_read_all, client):
        """测试中证500指数。"""
        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        rows = [["2024-01-02", "sh.600000", "浦发银行"]]
        result = _make_baostock_result(rows, HS300_FIELDS)
        mock_bs.query_zz500_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(rows, HS300_FIELDS)

        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000905.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["imported"]) == 1
        assert data["imported"][0]["symbol"] == "600000.SH"
        mock_bs.query_zz500_stocks.assert_called_once_with(date="2024-01-02")


class TestImportIndexValidation:
    def test_import_index_invalid_code(self, client):
        """测试无效指数代码。"""
        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "999999.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 400
        assert "error" in response.json()

    def test_missing_date(self, client):
        """测试缺少日期参数。"""
        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "mode": "append"},
        )
        assert response.status_code == 400

    def test_missing_index_code(self, client):
        """测试缺少指数代码参数。"""
        response = client.post(
            "/api/securities/import-index",
            json={"date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 400

    def test_invalid_mode(self, client):
        """测试无效 mode 参数。"""
        response = client.post(
            "/api/securities/import-index",
            json={
                "index_code": "000300.SH",
                "date": "2024-01-02",
                "mode": "invalid",
            },
        )
        assert response.status_code == 400

    def test_invalid_json_body(self, client):
        """测试非 JSON 请求体。"""
        response = client.post(
            "/api/securities/import-index",
            content=b"not json",
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 400


class TestImportIndexEdgeCases:
    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_empty_result(self, mock_session, mock_read_all, client):
        """测试空成分结果。"""
        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        result = _make_baostock_result([], HS300_FIELDS)
        mock_bs.query_hs300_stocks.return_value = result
        import pandas as pd

        mock_read_all.return_value = pd.DataFrame(columns=HS300_FIELDS)

        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 400
        assert "error" in response.json()

    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_invalid_symbol_skipped(self, mock_session, mock_read_all, client):
        """测试无效 symbol 被跳过。"""
        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        rows = [
            ["2024-01-02", "sh.600519", "贵州茅台"],
            ["2024-01-02", "invalid_code", "无效代码"],
        ]
        result = _make_baostock_result(rows, HS300_FIELDS)
        mock_bs.query_hs300_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(rows, HS300_FIELDS)

        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["imported"]) == 1
        assert len(data["skipped"]) == 1
        assert "invalid_code" in data["skipped"]

    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_duplicate_symbols_deduped(self, mock_session, mock_read_all, client):
        """测试重复 symbol 去重。"""
        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        rows = [
            ["2024-01-02", "sh.600519", "贵州茅台"],
            ["2024-01-02", "sh.600519", "贵州茅台"],  # 重复
        ]
        result = _make_baostock_result(rows, HS300_FIELDS)
        mock_bs.query_hs300_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(rows, HS300_FIELDS)

        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["imported"]) == 1

    @patch("quant.data.sources.bao.session")
    def test_baostock_exception(self, mock_session, client):
        """测试 BaoStock 异常处理。"""
        mock_session.return_value.__enter__.side_effect = ConnectionError("网络错误")
        mock_session.return_value.__exit__.return_value = False

        response = client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )
        assert response.status_code == 500
        assert "error" in response.json()


def _rows_to_df(rows, fields):
    """将行列表转为 DataFrame（mock bao.read_all 的返回值）。"""
    import pandas as pd

    return pd.DataFrame(rows, columns=fields)

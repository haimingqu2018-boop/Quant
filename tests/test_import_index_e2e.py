"""端到端测试：指数成分导入完整流程。

验证从 API 调用 -> BaoStock 查询 -> 写入 universe_stock.toml -> 读取验证的完整链路。
"""

from __future__ import annotations

import shutil
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path):
    """创建测试客户端，将配置目录指向临时目录以免污染真实配置。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    # 复制真实的 universe_stock.toml 到临时目录
    src = "config/universe_stock.toml"
    import pathlib
    src_path = pathlib.Path(src)
    if src_path.exists():
        shutil.copy(src_path, config_dir / "universe_stock.toml")

    from quant.web.main import create_app

    app = create_app()
    with patch("quant.paths.config_dir", return_value=config_dir):
        yield TestClient(app), config_dir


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


def _rows_to_df(rows, fields):
    """将行列表转为 DataFrame（mock bao.read_all 的返回值）。"""
    import pandas as pd

    return pd.DataFrame(rows, columns=fields)


HS300_FIELDS = ["updateDate", "code", "code_name"]
HS300_ROWS = [
    ["2024-01-02", "sh.600519", "贵州茅台"],
    ["2024-01-02", "sz.000858", "五粮液"],
    ["2024-01-02", "sh.601318", "中国平安"],
]


class TestImportIndexEndToEnd:
    """端到端集成测试：验证完整流程。"""

    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_import_index_end_to_end(self, mock_session, mock_read_all, client):
        """端到端测试：API 调用 -> 获取成分 -> 写入文件 -> 验证文件内容。"""
        test_client, config_dir = client

        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        result = _make_baostock_result(HS300_ROWS, HS300_FIELDS)
        mock_bs.query_hs300_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(HS300_ROWS, HS300_FIELDS)

        # 1. 调用导入 API
        response = test_client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )

        # 2. 验证 API 响应
        assert response.status_code == 200
        data = response.json()
        assert "imported" in data
        assert "skipped" in data
        assert "count" in data
        assert "added_count" in data
        assert "message" in data
        assert data["count"] == 3
        assert len(data["imported"]) == 3

        # 验证 symbol 格式正确（600519.SH 而不是 sh.600519）
        symbols = [item["symbol"] for item in data["imported"]]
        assert "600519.SH" in symbols
        assert "000858.SZ" in symbols
        assert "601318.SH" in symbols

        # 3. 验证文件被更新
        import tomllib

        universe_path = config_dir / "universe_stock.toml"
        assert universe_path.exists()

        with open(universe_path, "rb") as f:
            config = tomllib.load(f)

        # 4. 验证文件结构正确
        assert "stock" in config
        assert "benchmark" in config  # benchmark 应被保留

        # 5. 验证股票条目包含所有必需字段
        stock_symbols = [s["symbol"] for s in config["stock"]]
        assert "000858.SZ" in stock_symbols
        assert "601318.SH" in stock_symbols

        # 验证新增条目的字段完整性
        new_stock = next(s for s in config["stock"] if s["symbol"] == "000858.SZ")
        assert "symbol" in new_stock
        assert "name" in new_stock
        assert new_stock["name"] == "五粮液"
        assert "kind" in new_stock
        assert "asset_class" in new_stock
        assert "t0" in new_stock
        assert "limit" in new_stock

        # 验证字段值正确
        assert new_stock["kind"] == "stock"
        assert new_stock["asset_class"] == "沪深300成分"
        assert new_stock["t0"] is False
        assert isinstance(new_stock["limit"], list)
        assert len(new_stock["limit"]) > 0
        assert "from" in new_stock["limit"][0]
        assert "pct" in new_stock["limit"][0]

    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_import_index_replace_mode_end_to_end(
        self, mock_session, mock_read_all, client
    ):
        """端到端测试：replace 模式清除现有 stock 段再写入。"""
        test_client, config_dir = client

        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        rows = [["2024-01-02", "sh.600000", "浦发银行"]]
        result = _make_baostock_result(rows, HS300_FIELDS)
        mock_bs.query_zz500_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(rows, HS300_FIELDS)

        # 调用 API（replace 模式）
        response = test_client.post(
            "/api/securities/import-index",
            json={"index_code": "000905.SH", "date": "2024-01-02", "mode": "replace"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["added_count"] == 1

        # 验证文件被正确更新
        import tomllib

        with open(config_dir / "universe_stock.toml", "rb") as f:
            config = tomllib.load(f)

        # replace 模式：stock 段应只包含新导入的股票
        assert len(config["stock"]) == 1
        assert config["stock"][0]["symbol"] == "600000.SH"
        assert config["stock"][0]["name"] == "浦发银行"
        assert config["stock"][0]["asset_class"] == "中证500成分"

        # benchmark 段应被保留
        assert "benchmark" in config

    @patch("quant.data.sources.bao.read_all")
    @patch("quant.data.sources.bao.session")
    def test_import_index_duplicate_handling_end_to_end(
        self, mock_session, mock_read_all, client
    ):
        """端到端测试：验证去重逻辑（已存在的股票不重复添加）。"""
        test_client, config_dir = client

        mock_bs = MagicMock()
        mock_session.return_value.__enter__.return_value = mock_bs
        mock_session.return_value.__exit__.return_value = False

        # 600519.SH 已在 universe_stock.toml 中
        rows = [["2024-01-02", "sh.600519", "贵州茅台"]]
        result = _make_baostock_result(rows, HS300_FIELDS)
        mock_bs.query_hs300_stocks.return_value = result
        mock_read_all.return_value = _rows_to_df(rows, HS300_FIELDS)

        response = test_client.post(
            "/api/securities/import-index",
            json={"index_code": "000300.SH", "date": "2024-01-02", "mode": "append"},
        )

        assert response.status_code == 200
        data = response.json()
        # imported 里有 1 条（从 BaoStock 查询到的），但 added_count 应为 0（已存在）
        assert data["count"] == 1
        assert data["added_count"] == 0

        # 验证文件中没有重复
        import tomllib

        with open(config_dir / "universe_stock.toml", "rb") as f:
            config = tomllib.load(f)

        symbols = [s["symbol"] for s in config["stock"]]
        assert symbols.count("600519.SH") == 1

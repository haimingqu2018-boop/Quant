"""证券管理 API。"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from fastapi import APIRouter, UploadFile, File, Form
from fastapi.responses import JSONResponse

from quant import paths
from quant.web.logging_config import get_logger

logger = get_logger("api.securities")
router = APIRouter(prefix="/api/securities", tags=["securities"])


def _read_universe() -> dict:
    """读取当前标的池配置。"""
    config_path = paths.config_dir() / "universe_etf.toml"
    if not config_path.exists():
        return {"benchmark": {}, "etf": []}
    with open(config_path, "rb") as f:
        return tomllib.load(f)


def _write_universe(data: dict) -> None:
    """写入标的池配置。"""
    try:
        import tomli_w
        config_path = paths.config_dir() / "universe_etf.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "wb") as f:
            tomli_w.dump(data, f)
    except ImportError:
        # 简化的 TOML 写入（当 tomli_w 不可用时）
        _write_universe_simple(data)


def _write_universe_simple(data: dict) -> None:
    """简化的 TOML 写入（备用方案）。"""
    import tomli_w
    config_path = paths.config_dir() / "universe_etf.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)

    # 使用 tomllib 读取后重新写入（保持格式）
    try:
        with open(config_path, "rb") as f:
            import tomllib
            current = tomllib.load(f)

        # 合并数据
        current.update(data)

        with open(config_path, "wb") as f:
            tomli_w.dump(current, f)
    except Exception:
        # 如果 tomli_w 不可用，回退到简单写入
        config_path.write_text(
            "# 标的池配置\n# 请使用 tomli_w 库进行编辑\n",
            encoding="utf-8"
        )


@router.get("")
async def list_securities():
    """获取标的池列表。"""
    try:
        data = _read_universe()
        securities = []

        # benchmark
        if data.get("benchmark"):
            securities.append({
                "symbol": data["benchmark"].get("symbol", ""),
                "name": "基准指数",
                "kind": data["benchmark"].get("kind", "index"),
                "asset_class": "benchmark",
                "t0": False,
                "is_benchmark": True,
            })

        # other securities
        for sec in data.get("etf", []):
            securities.append({
                "symbol": sec.get("symbol", ""),
                "name": sec.get("name", ""),
                "kind": sec.get("kind", "fund"),
                "asset_class": sec.get("asset_class", ""),
                "t0": sec.get("t0", False),
                "t0_from": sec.get("t0_from"),
                "limit": sec.get("limit", []),
                "is_benchmark": False,
            })

        return {"securities": securities, "count": len(securities)}
    except Exception as e:
        logger.error(f"获取标的池失败：{e}")
        return {"securities": [], "error": str(e)}


@router.post("")
async def add_security(
    symbol: str = Form(...),
    kind: str = Form("stock"),
    asset_class: str = Form(""),
    t0: bool = Form(False),
    limit_pct: float = Form(0.10),
):
    """添加单个证券。"""
    try:
        data = _read_universe()

        # 检查是否已存在
        for sec in data.get("etf", []):
            if sec.get("symbol") == symbol:
                return JSONResponse(status_code=400, content={"error": f"{symbol} 已存在"})

        # 获取证券名称（从 BaoStock）
        name = ""
        try:
            from quant.data.sources import bao
            from quant.data.symbols import Symbol
            sym = Symbol.parse(symbol)
            with bao.session() as bs:
                basic = bao.fetch_basic([sym], bs)
                if not basic.empty:
                    name = basic.iloc[0]["name"]
        except Exception as e:
            logger.warning(f"获取 {symbol} 名称失败：{e}")

        # 添加到列表
        new_sec = {
            "symbol": symbol,
            "name": name,
            "kind": kind,
            "asset_class": asset_class,
            "t0": t0,
            "limit": [{"from": "1990-01-01", "pct": limit_pct}],
        }
        data.setdefault("etf", []).append(new_sec)
        _write_universe(data)

        logger.info(f"添加证券：{symbol} ({name})")
        return {"status": "ok", "symbol": symbol, "name": name}
    except Exception as e:
        logger.error(f"添加证券失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.delete("/{symbol}")
async def delete_security(symbol: str):
    """删除证券。"""
    try:
        data = _read_universe()
        data["etf"] = [s for s in data.get("etf", []) if s.get("symbol") != symbol]
        _write_universe(data)
        logger.info(f"删除证券：{symbol}")
        return {"status": "ok", "symbol": symbol}
    except Exception as e:
        logger.error(f"删除证券失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/batch")
async def batch_import(file: UploadFile = File(...)):
    """批量导入证券（CSV 格式）。"""
    try:
        import pandas as pd

        content = await file.read()
        df = pd.read_csv(pd.io.common.BytesIO(content), dtype=str)

        # 期望的列：symbol, kind, asset_class, t0
        required_cols = ["symbol"]
        if not all(col in df.columns for col in required_cols):
            return JSONResponse(
                status_code=400,
                content={"error": f"CSV 必须包含列：{required_cols}"}
            )

        data = _read_universe()
        existing = {s.get("symbol") for s in data.get("etf", [])}
        added = []
        skipped = []

        for _, row in df.iterrows():
            symbol = row["symbol"].strip()
            if not symbol:
                continue

            if symbol in existing:
                skipped.append(symbol)
                continue

            kind = row.get("kind", "stock") or "stock"
            asset_class = row.get("asset_class", "") or ""
            t0 = row.get("t0", "false").lower() in ("true", "1", "yes")

            new_sec = {
                "symbol": symbol,
                "kind": kind,
                "asset_class": asset_class,
                "t0": t0,
                "limit": [{"from": "1990-01-01", "pct": 0.10}],
            }
            data.setdefault("etf", []).append(new_sec)
            added.append(symbol)
            existing.add(symbol)

        _write_universe(data)
        logger.info(f"批量导入：{len(added)} 添加，{len(skipped)} 跳过")

        return {
            "status": "ok",
            "added": added,
            "skipped": skipped,
            "added_count": len(added),
            "skipped_count": len(skipped),
        }
    except Exception as e:
        logger.error(f"批量导入失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/update-name/{symbol}")
async def update_security_name(symbol: str):
    """更新证券名称（从 BaoStock 获取）。"""
    try:
        from quant.data.sources import bao
        from quant.data.symbols import Symbol

        sym = Symbol.parse(symbol)
        with bao.session() as bs:
            basic = bao.fetch_basic([sym], bs)
            if basic.empty:
                return {"error": f"未找到 {symbol} 的信息"}
            name = basic.iloc[0]["name"]

        # 更新配置文件中的名称
        data = _read_universe()
        for sec in data.get("etf", []):
            if sec.get("symbol") == symbol:
                sec["name"] = name
                break
        _write_universe(data)

        logger.info(f"更新 {symbol} 名称：{name}")
        return {"status": "ok", "symbol": symbol, "name": name}
    except Exception as e:
        logger.error(f"更新名称失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})

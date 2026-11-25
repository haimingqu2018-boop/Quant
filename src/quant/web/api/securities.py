"""证券管理 API。"""

from __future__ import annotations

import tomllib
from pathlib import Path

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from quant import paths
from quant.web.logging_config import get_logger

logger = get_logger("api.securities")
router = APIRouter(prefix="/api/securities", tags=["securities"])


def _universe_path(kind: str = "etf") -> Path:
    """返回标的池配置文件路径。"""
    name = "universe_stock.toml" if kind == "stock" else "universe_etf.toml"
    return paths.config_dir() / name


def _universe_key(kind: str = "etf") -> str:
    """返回标的池在 TOML 中的键名。"""
    return "stock" if kind == "stock" else "etf"


def _read_universe(kind: str = "etf") -> dict:
    """读取当前标的池配置。"""
    config_path = _universe_path(kind)
    if not config_path.exists():
        return {"benchmark": {}, _universe_key(kind): []}
    with open(config_path, "rb") as f:
        return tomllib.load(f)


def _write_universe(data: dict, kind: str = "etf") -> None:
    """写入标的池配置。"""
    try:
        import tomli_w
        config_path = _universe_path(kind)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "wb") as f:
            tomli_w.dump(data, f)
    except ImportError:
        # 简化的 TOML 写入（当 tomli_w 不可用时）
        _write_universe_simple(data, kind)


def _write_universe_simple(data: dict, kind: str = "etf") -> None:
    """简化的 TOML 写入（备用方案）。"""
    import tomli_w
    config_path = _universe_path(kind)
    config_path.parent.mkdir(parents=True, exist_ok=True)

    # 使用 tomllib 读取后重新写入（保持格式）
    try:
        with open(config_path, "rb") as f:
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
async def list_securities(kind: str = Query("etf")):
    """获取标的池列表。"""
    try:
        data = _read_universe(kind)
        sec_key = _universe_key(kind)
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
        for sec in data.get(sec_key, []):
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
    security_kind: str = Form("stock"),
    asset_class: str = Form(""),
    t0: bool = Form(False),
    limit_pct: float = Form(0.10),
    kind: str = Query("etf"),
):
    """添加单个证券。"""
    try:
        data = _read_universe(kind)
        sec_key = _universe_key(kind)

        # 检查是否已存在
        for sec in data.get(sec_key, []):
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
            "kind": security_kind,
            "asset_class": asset_class,
            "t0": t0,
            "limit": [{"from": "1990-01-01", "pct": limit_pct}],
        }
        data.setdefault(sec_key, []).append(new_sec)
        _write_universe(data, kind)

        logger.info(f"添加证券：{symbol} ({name})")
        return {"status": "ok", "symbol": symbol, "name": name}
    except Exception as e:
        logger.error(f"添加证券失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.delete("/{symbol}")
async def delete_security(symbol: str, kind: str = Query("etf")):
    """删除证券。"""
    try:
        data = _read_universe(kind)
        sec_key = _universe_key(kind)
        data[sec_key] = [s for s in data.get(sec_key, []) if s.get("symbol") != symbol]
        _write_universe(data, kind)
        logger.info(f"删除证券：{symbol}")
        return {"status": "ok", "symbol": symbol}
    except Exception as e:
        logger.error(f"删除证券失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/batch")
async def batch_import(
    file: UploadFile = File(...),
    kind: str = Query("etf"),
):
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

        data = _read_universe(kind)
        sec_key = _universe_key(kind)
        existing = {s.get("symbol") for s in data.get(sec_key, [])}
        added = []
        skipped = []
        invalid = []

        VALID_KINDS = {"stock", "fund", "cbond", "index", "etf"}

        for _, row in df.iterrows():
            symbol = str(row["symbol"]).strip()
            if not symbol:
                continue

            # 输入校验：symbol 长度和格式
            if len(symbol) > 20:
                invalid.append(f"{symbol}（过长）")
                continue

            # 输入校验：kind 值合法性
            sec_kind = str(row.get("kind", "stock") or "stock").strip().lower()
            if sec_kind not in VALID_KINDS:
                invalid.append(f"{symbol}（无效 kind: {sec_kind}）")
                sec_kind = "stock"  # 回退默认值

            if symbol in existing:
                skipped.append(symbol)
                continue

            asset_class = str(row.get("asset_class", "") or "").strip()
            t0 = str(row.get("t0", "false")).lower() in ("true", "1", "yes")

            new_sec = {
                "symbol": symbol,
                "kind": sec_kind,
                "asset_class": asset_class,
                "t0": t0,
                "limit": [{"from": "1990-01-01", "pct": 0.10}],
            }
            data.setdefault(sec_key, []).append(new_sec)
            added.append(symbol)
            existing.add(symbol)

        _write_universe(data, kind)
        logger.info(f"批量导入：{len(added)} 添加，{len(skipped)} 跳过，{len(invalid)} 无效")

        return {
            "status": "ok",
            "added": added,
            "skipped": skipped,
            "invalid": invalid,
            "added_count": len(added),
            "skipped_count": len(skipped),
            "invalid_count": len(invalid),
        }
    except Exception as e:
        logger.error(f"批量导入失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/update-name/{symbol}")
async def update_security_name(symbol: str, kind: str = Query("etf")):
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
        data = _read_universe(kind)
        sec_key = _universe_key(kind)
        for sec in data.get(sec_key, []):
            if sec.get("symbol") == symbol:
                sec["name"] = name
                break
        _write_universe(data, kind)

        logger.info(f"更新 {symbol} 名称：{name}")
        return {"status": "ok", "symbol": symbol, "name": name}
    except Exception as e:
        logger.error(f"更新名称失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


# 支持的指数代码 → BaoStock 查询函数名 + 中文名称
_INDEX_QUERY_MAP = {
    "000300.SH": {"query_fn": "query_hs300_stocks", "name": "沪深300"},
    "000905.SH": {"query_fn": "query_zz500_stocks", "name": "中证500"},
}


@router.post("/import-index")
async def import_from_index(request: Request):
    """从指数成分导入标的池。

    Body:
        index_code: 指数代码，如 000300.SH（沪深300）、000905.SH（中证500）
        date: 查询日期，如 2024-01-02
        mode: append（追加）或 replace（覆盖现有标的段，保留 benchmark 等其他配置）
        kind: 标的池类型，stock 或 etf，默认 stock
    """
    from quant.data.sources import bao
    from quant.data.symbols import Symbol

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "请求体必须是 JSON"})

    index_code = (body.get("index_code") or "").strip()
    query_date = (body.get("date") or "").strip()
    mode = (body.get("mode") or "append").strip()
    kind = (body.get("kind") or "stock").strip()

    if not index_code or not query_date:
        return JSONResponse(
            status_code=400,
            content={"error": "缺少 index_code 或 date 参数"},
        )

    if mode not in ("append", "replace"):
        return JSONResponse(
            status_code=400,
            content={"error": "mode 必须是 append 或 replace"},
        )

    if index_code not in _INDEX_QUERY_MAP:
        return JSONResponse(
            status_code=400,
            content={
                "error": f"不支持的指数 {index_code}，可选：{list(_INDEX_QUERY_MAP.keys())}"
            },
        )

    index_info = _INDEX_QUERY_MAP[index_code]
    query_fn_name = index_info["query_fn"]
    index_name = index_info["name"]

    # 调用 BaoStock 获取成分
    try:
        with bao.session() as bs:
            query_fn = getattr(bs, query_fn_name)
            frame = bao.query(lambda: query_fn(date=query_date))
    except Exception as e:
        logger.error(f"获取指数成分失败：{e}")
        return JSONResponse(
            status_code=500,
            content={"error": f"获取指数成分失败：{e}"},
        )

    if frame.empty:
        return JSONResponse(
            status_code=400,
            content={"error": f"{query_date} 没有查到 {index_code} 的成分"},
        )

    # 转换 symbol 格式：BaoStock 的 sh.600519 → 标准的 600519.SH
    imported: list[dict] = []
    skipped: list[str] = []
    seen: set[str] = set()

    for _, row in frame.iterrows():
        bs_code = row.get("code") or ""
        name = row.get("code_name") or ""
        try:
            sym = Symbol.parse(bs_code)
            standard = str(sym)
            if standard in seen:
                continue
            seen.add(standard)
            imported.append({"symbol": standard, "name": name})
        except Exception:
            skipped.append(bs_code)

    # 写入标的池配置
    added = _write_imported_stocks(imported, index_name, mode, kind)

    return {
        "imported": imported,
        "skipped": skipped,
        "count": len(imported),
        "added_count": added,
        "message": f"已导入 {added} 只股票到标的池",
    }


def _write_imported_stocks(imported: list[dict], index_name: str, mode: str, kind: str = "stock") -> int:
    """将导入的股票写入标的池配置，返回实际新增条数。"""
    import tomli_w

    universe_path = _universe_path(kind)
    sec_key = _universe_key(kind)

    # 读取现有配置
    if universe_path.exists():
        with open(universe_path, "rb") as f:
            config = tomllib.load(f)
    else:
        config = {"benchmark": {"symbol": "000300.SH", "kind": "index"}}

    if sec_key not in config:
        config[sec_key] = []

    if mode == "replace":
        config[sec_key] = []

    existing_symbols = {item["symbol"] for item in config[sec_key]}
    added = 0

    for item in imported:
        symbol = item["symbol"]
        if symbol in existing_symbols:
            continue
        config[sec_key].append({
            "symbol": symbol,
            "name": item.get("name", ""),
            "kind": "stock",
            "asset_class": f"{index_name}成分",
            "t0": False,
            "limit": [{"from": "2020-01-01", "pct": 0.1}],
        })
        existing_symbols.add(symbol)
        added += 1

    # 写回文件
    universe_path.parent.mkdir(parents=True, exist_ok=True)
    with open(universe_path, "wb") as f:
        tomli_w.dump(config, f)

    return added

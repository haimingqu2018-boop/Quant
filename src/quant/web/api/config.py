"""配置读写 API。"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from quant import paths
from quant.web.logging_config import get_logger

logger = get_logger("api.config")
router = APIRouter(prefix="/api/config", tags=["config"])

# 白名单：短名称 -> 文件名
ALLOWED_CONFIGS = {
    "costs": "costs.toml",
    "risk": "risk.toml",
    "notify": "notify.toml",
    "execution": "execution.toml",
    "research": "research.toml",
    "research_stock": "research_stock.toml",
    "universe_etf": "universe_etf.toml",
    "universe_stock": "universe_stock.toml",
}


def _config_path(name: str) -> Path | None:
    """返回配置文件路径，如果 name 不在白名单内则返回 None。"""
    if name not in ALLOWED_CONFIGS:
        return None
    return paths.config_dir() / ALLOWED_CONFIGS[name]


def _read_config(name: str) -> dict[str, Any]:
    """读取指定配置文件。"""
    config_path = _config_path(name)
    if config_path is None:
        raise ValueError(f"未知配置：{name}")
    if not config_path.exists():
        raise FileNotFoundError(f"配置文件不存在：{name}")
    with open(config_path, "rb") as f:
        return tomllib.load(f)


def _write_config(name: str, data: dict[str, Any]) -> None:
    """写入配置文件。需要 tomli_w 库。"""
    config_path = _config_path(name)
    if config_path is None:
        raise ValueError(f"未知配置：{name}")

    try:
        import tomli_w
    except ImportError as e:
        raise RuntimeError(
            "写入配置需要安装 tomli_w 库。请运行：pip install tomli_w"
        ) from e

    config_path.parent.mkdir(parents=True, exist_ok=True)
    with open(config_path, "wb") as f:
        tomli_w.dump(data, f)


# ---------------------------------------------------------------- 验证函数


def _validate_costs(data: dict[str, Any]) -> None:
    """验证成本配置。"""
    # 验证各品种的费率
    for kind in ("fund", "stock", "cbond"):
        section = data.get(kind)
        if section is None:
            raise ValueError(f"成本配置缺少 [{kind}]")

        # 费率范围验证
        for field in ("commission_rate", "stamp_duty_rate", "transfer_fee_rate"):
            value = section.get(field)
            if value is None:
                raise ValueError(f"{kind}.{field} 缺失")
            if not isinstance(value, int | float) or isinstance(value, bool):
                raise ValueError(f"{kind}.{field} 应是数字")
            if not 0 <= value <= 0.01:
                raise ValueError(f"{kind}.{field} 应在 0 到 0.01 之间，实际为 {value}")

        # commission_min 验证
        minimum = section.get("commission_min")
        if minimum is None:
            raise ValueError(f"{kind}.commission_min 缺失")
        if not isinstance(minimum, int | float) or isinstance(minimum, bool):
            raise ValueError(f"{kind}.commission_min 应是数字")
        if minimum < 0:
            raise ValueError(f"{kind}.commission_min 应是非负数，实际为 {minimum}")

    # 验证 execution 段
    execution = data.get("execution", {})
    slippage = execution.get("slippage_rate")
    if slippage is not None:
        if not isinstance(slippage, int | float) or isinstance(slippage, bool):
            raise ValueError("slippage_rate 应是数字")
        if not 0 <= slippage <= 0.05:
            raise ValueError(f"slippage_rate 应在 0 到 0.05 之间，实际为 {slippage}")

    max_part = execution.get("max_participation")
    if max_part is not None:
        if not isinstance(max_part, int | float) or isinstance(max_part, bool):
            raise ValueError("max_participation 应是数字")
        if not 0 < max_part <= 1.0:
            raise ValueError(f"max_participation 应在 0 到 1 之间，实际为 {max_part}")


def _validate_risk(data: dict[str, Any]) -> None:
    """验证风控配置。"""
    # 基本结构检查
    if not isinstance(data, dict):
        raise ValueError("risk 配置应是字典格式")

    # 验证数值范围（如果存在）
    for field in ("max_drawdown", "position_limit", "single_stock_limit"):
        value = data.get(field)
        if value is not None:
            if not isinstance(value, int | float) or isinstance(value, bool):
                raise ValueError(f"{field} 应是数字")
            if not 0 <= value <= 1.0:
                raise ValueError(f"{field} 应在 0 到 1 之间，实际为 {value}")


def _validate_notify(data: dict[str, Any]) -> None:
    """验证通知配置。"""
    if not isinstance(data, dict):
        raise ValueError("notify 配置应是字典格式")

    # 验证 URL 格式（如果存在）
    url = data.get("url") or data.get("webhook_url")
    if url is not None:
        if not isinstance(url, str):
            raise ValueError("url 应是字符串")
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"url 应以 http:// 或 https:// 开头，实际为 {url}")


def _validate_execution(data: dict[str, Any]) -> None:
    """验证执行配置。"""
    if not isinstance(data, dict):
        raise ValueError("execution 配置应是字典格式")

    mode = data.get("mode")
    if mode is not None:
        if mode not in ("sim", "live"):
            raise ValueError(f"mode 只能是 sim 或 live，实际为 {mode}")


def _validate_research(data: dict[str, Any]) -> None:
    """验证研究配置。"""
    if not isinstance(data, dict):
        raise ValueError("research 配置应是字典格式")

    # 验证 periods（如果存在）
    periods = data.get("periods", [])
    if not isinstance(periods, list):
        raise ValueError("periods 应是列表")

    # 验证日期格式
    for i, period in enumerate(periods):
        if not isinstance(period, dict):
            raise ValueError(f"periods[{i}] 应是字典")

        start = period.get("start") or period.get("from")
        end = period.get("end") or period.get("to")

        if start is not None:
            if not isinstance(start, str):
                raise ValueError(f"periods[{i}].start 应是字符串")
            try:
                from datetime import date
                date.fromisoformat(start)
            except ValueError as e:
                raise ValueError(f"periods[{i}].start 日期格式不正确，应为 YYYY-MM-DD") from e

        if end is not None:
            if not isinstance(end, str):
                raise ValueError(f"periods[{i}].end 应是字符串")
            try:
                from datetime import date
                date.fromisoformat(end)
            except ValueError as e:
                raise ValueError(f"periods[{i}].end 日期格式不正确，应为 YYYY-MM-DD") from e


def _validate_universe(data: dict[str, Any]) -> None:
    """验证标的池配置（基本结构检查，详细验证由 securities API 负责）。"""
    if not isinstance(data, dict):
        raise ValueError("universe 配置应是字典格式")


# 验证函数映射
VALIDATORS = {
    "costs": _validate_costs,
    "risk": _validate_risk,
    "notify": _validate_notify,
    "execution": _validate_execution,
    "research": _validate_research,
    "research_stock": _validate_research,
    "universe_etf": _validate_universe,
    "universe_stock": _validate_universe,
}


def validate_config(name: str, data: dict[str, Any]) -> None:
    """根据配置类型调用对应的验证函数。"""
    validator = VALIDATORS.get(name)
    if validator:
        validator(data)


# ---------------------------------------------------------------- API 端点


@router.get("")
async def list_configs():
    """列出所有可用配置。"""
    configs = []
    for name, filename in ALLOWED_CONFIGS.items():
        config_path = paths.config_dir() / filename
        configs.append({
            "name": name,
            "filename": filename,
            "exists": config_path.exists(),
        })
    return {"configs": configs}


@router.get("/{name}")
async def get_config(name: str):
    """读取配置文件。"""
    if name not in ALLOWED_CONFIGS:
        return JSONResponse(status_code=400, content={"error": f"未知配置：{name}"})

    try:
        data = _read_config(name)
        return {"name": name, "config": data}
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except Exception as e:
        logger.error(f"读取配置失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.put("/{name}")
async def update_config(name: str, data: dict[str, Any]):
    """更新配置文件。"""
    if name not in ALLOWED_CONFIGS:
        return JSONResponse(status_code=400, content={"error": f"未知配置：{name}"})

    # 验证
    try:
        validate_config(name, data)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": f"验证失败：{e}"})

    # 写入
    try:
        _write_config(name, data)
        logger.info(f"更新配置：{name}")
        return {"status": "ok", "name": name}
    except RuntimeError as e:
        # tomli_w 未安装
        return JSONResponse(status_code=500, content={"error": str(e)})
    except Exception as e:
        logger.error(f"更新配置失败：{e}")
        return JSONResponse(status_code=500, content={"error": str(e)})

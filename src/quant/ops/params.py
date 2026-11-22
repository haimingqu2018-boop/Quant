"""命令行里「键路径=值」这种写法的解析，建账、调整配置、回测共用。"""

from __future__ import annotations

import json
import re

_TOKEN = re.compile(r"\d{6}\.(?:SH|SZ|BJ)|[^.]+")  # 证券代码里的点不是路径分隔符


def split_path(path: str) -> list[str]:
    return _TOKEN.findall(path.strip())


def parse_value(raw: str) -> object:
    """数字、true/false、null、列表按 JSON 读；读不出来的按字符串。"""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def assign(target: dict, path: str, raw: str) -> None:
    """把 raw 解析后放到 target 的 path 处。中间层不存在时新建（由调用方之后的校验决定是否合法）。"""
    parts = split_path(path)
    if not parts or raw == "":
        raise ValueError(
            f"写成 键=值 的形式，例如 lookback=20 或 weights.510300.SH=0.6：{path}={raw}"
        )
    for part in parts[:-1]:
        child = target.setdefault(part, {})
        if not isinstance(child, dict):
            raise ValueError(f"{part} 不是可以再往下写的一层：{path}")
        target = child
    target[parts[-1]] = parse_value(raw)


def pairs(items: list[str] | None) -> list[tuple[str, str]]:
    out = []
    for item in items or []:
        path, equals, raw = item.partition("=")
        if not equals:
            raise ValueError(f"写成 键=值 的形式：{item!r}")
        out.append((path, raw))
    return out


def strategy_spec(
    kind: str | None,
    lookback: int | None,
    top_k: int | None,
    frequency: str | None,
    params: list[str] | None,
) -> dict:
    """把命令行上的策略选项拼成「类型 + 参数」。rotation 不写 type，与升级前的账户配置一致。"""
    spec: dict = {}
    if kind and kind != "rotation":
        spec["type"] = kind
    for key, value in (("lookback", lookback), ("top_k", top_k), ("frequency", frequency)):
        if value is not None:
            spec[key] = value
    for path, raw in pairs(params):
        assign(spec, path, raw)
    return spec

"""项目路径。所有模块通过这里取目录，不各自拼路径。

默认以代码所在的项目根目录为准；设置环境变量 QUANT_HOME 可以指向别处
（例如以后把 data 搬到另一块盘，或测试时指向临时目录）。
"""

from __future__ import annotations

import os
from pathlib import Path


def project_root() -> Path:
    env = os.environ.get("QUANT_HOME")
    if env:
        return Path(env).resolve()
    # src/quant/paths.py -> 项目根目录
    return Path(__file__).resolve().parents[2]


def config_dir() -> Path:
    return project_root() / "config"


def data_dir() -> Path:
    return project_root() / "data"


def raw_dir() -> Path:
    return data_dir() / "raw"


def curated_dir() -> Path:
    return data_dir() / "curated"


def accounts_dir() -> Path:
    """模拟盘和实盘账户的日志。属于不可重建的记录，备份时优先级最高。"""
    return data_dir() / "accounts"


def runs_dir() -> Path:
    return project_root() / "runs"


def logs_dir() -> Path:
    return project_root() / "logs"


def alerts_dir() -> Path:
    """告警记录。append-only 的 jsonl，位置与 runs 同级，不属于账户账面。"""
    return project_root() / "alerts"

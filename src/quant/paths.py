"""项目路径。所有模块通过这里取目录，不各自拼路径。

默认以代码所在的项目根目录为准；设置环境变量 QUANT_HOME 可以指向别处
（例如以后把 data 搬到另一块盘）。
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


def data_dir() -> Path:
    return project_root() / "data"


def raw_dir() -> Path:
    return data_dir() / "raw"


def logs_dir() -> Path:
    return project_root() / "logs"

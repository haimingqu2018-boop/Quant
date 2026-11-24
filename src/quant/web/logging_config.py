"""Web 模块日志配置。"""

from __future__ import annotations

import logging
from pathlib import Path

from quant import paths

# 日志目录
LOG_DIR = paths.logs_dir() / "web"
LOG_DIR.mkdir(parents=True, exist_ok=True)

# 创建 web 专用 logger
logger = logging.getLogger("quant.web")
logger.setLevel(logging.INFO)

# 文件 handler
file_handler = logging.FileHandler(LOG_DIR / "web.log", encoding="utf-8")
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
))
logger.addHandler(file_handler)

# 控制台 handler（开发时看）
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.WARNING)  # 控制台只显示警告以上
console_handler.setFormatter(logging.Formatter(
    "[%(levelname)s] %(name)s: %(message)s",
))
logger.addHandler(console_handler)


def get_logger(name: str) -> logging.Logger:
    """获取子模块 logger。"""
    return logger.getChild(name)

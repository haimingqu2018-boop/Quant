"""R4a 评审（研究方法统计层的正确性）的复现用例。

运行（在仓库根目录，Git Bash）：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 PYTHONPATH=src .venv/Scripts/python.exe -m pytest review/tests_r4a -q -p no:randomly

这些用例是**对抗性**的：它们断言的是「按 `review/U3_research_methods.md` 应当成立的行为」，
在当前产品代码上会失败。每条都写了「预期失败原因」。不要把它们当回归测试通过后再改断言——
要么改产品代码，要么在本文件里注明该条已撤销并说明理由。

数据纪律：全部用随机种子固定的合成收益，不读 `data/`、`research/`、`runs/`，
不使用 2024-01-02 之后的任何真实行情（封存期）。需要临时家目录时用 `quant_home`。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "tests" / "conftest.py"
_spec = importlib.util.spec_from_file_location("qhelpers", _SOURCE)
qhelpers = importlib.util.module_from_spec(_spec)
sys.modules["qhelpers"] = qhelpers
_spec.loader.exec_module(qhelpers)

quant_home = qhelpers.quant_home

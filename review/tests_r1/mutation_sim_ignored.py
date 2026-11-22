"""变异检查用的 pytest 插件（不是用例）：让「撮合设定 sim 的中途调整」完全不生效，看现有测试能否发现。

用法（在快照根目录）：
    PYTHONPATH="src;review/tests_r1" python -m pytest -q -p no:cacheprovider -p mutation_sim_ignored tests/test_control.py

推进和重放都经过 ledger.make_simulator，这里把它换成「永远用建账时的 sim」。
如果 tests/test_control.py 仍然全部通过，说明完成标准 3 里「撮合设定调整确实生效」这一点没有被任何测试证明。
"""

from __future__ import annotations

from dataclasses import replace

from quant.paper import ledger

_original = ledger.make_simulator


def _make_simulator_ignoring_sim_changes(config, market):
    return _original(replace(config, sim=ledger.base_config(config.name).sim), market)


ledger.make_simulator = _make_simulator_ignoring_sim_changes

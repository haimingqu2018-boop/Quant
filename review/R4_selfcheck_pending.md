# 第 4 轮自查发现（评审进行中，先记台账，返工时一并修）

记于 2026-11-23 11:05。两位对抗评审（R4a 统计正确性、R4b 流程与掌控）正在并行取证，
本文件里的问题由主线程在真实数据跑通后自查发现。**代码此刻未改**，评审看到的基线是提交 29de60b，
免得他们复现到一半代码变了。返工时按本文件 + R4a/R4b 的 findings 一起销账。

## F-R4-1（P1）完成标准 4 破口：`quant inference` 复现不出 `study` 报告里那一节

复现命令（真实工程目录，设计期网格）：

```
quant study                                        # 产出 runs/study_20261123_110009/inference.json
quant inference --grid design --chosen "lookback=20/top_k=2"   # 产出 runs/inference_20261123_110349/numbers.json
```

实测两个输出的差异（比对脚本：逐键比 `input` / `summary` / 每个 block 的 `status`、`rows`、`raw`）：

| 键 | study 报告 | `quant inference` | 后果 |
| --- | --- | --- | --- |
| `input.n_trials_total` | 280 | 193 | DSR 用的试验数不同 → DSR 数字不同（`trials` 一节 rows/raw 全不同） |
| `input.settings.sr_floor` | 0.03102424934349746 | 0.0 | PSR 的原假设门槛不同 → `single` 一节 rows/raw 全不同 |
| `summary`、pbo / walk_forward / bootstrap / rc 四节 | 相同 | 相同 | 这几节可复现 |

也就是说：规格「study 报告里那一节能由 `quant inference` 独立复现，同一份输入数字相同」目前**只成立一半**。
`tests/test_r4_integration.py` 里钉这条的用例用的是合成小矩阵 + 试验日志为空，两个口径的差别恰好被掩盖了
（`len(in_span) or len(trials)`：日志里没有与本次时段交集的试验时，它退回全部试验数，正好和 study 一样）。
这是测试前提太弱，不是产品对——不许改测试来掩盖。

根因（两处各算各的）：

- `src/quant/research/study.py:147`：`n_trials_total=len(rp.read_trials())`（全部试验日志）
- `src/quant/ops/commands_inference.py:126-134`：`n_trials_total=len(in_span) or len(trials)`（只数与本次时段有交集的）
- `src/quant/research/study.py:143-144`：`sr_floor = 选定配置设计期年化夏普 × [acceptance].min_sharpe_ratio_vs_design ÷ √244`
- `src/quant/ops/commands_inference.py`：根本不传 `sr_floor`，用 `analyse` 的默认 0.0

修法（口径要一次定死，两条路径不许各写一遍）：

1. `n_trials_total` 一律取**试验日志全部条数**。规格 §2 写的就是「全部为选出这个策略而看过结果的试验都算，
   宁多勿少」；按时段过滤是另一个问题（「这段时间里做过几次试验」），那个数留在报告抬头里说明，不参与 DSR。
2. 把 `sr_floor` 的计算抽成一个共用函数（建议放 `inference_report.py` 或 `protocol.py`），
   输入只有 `(matrix, chosen_key, protocol)`：
   `sr_floor = 选定配置在矩阵上的每期夏普 × √244 × min_sharpe_ratio_vs_design ÷ √244`，
   即 `每期夏普 × min_sharpe_ratio_vs_design`。已实测矩阵上算出来的年化夏普与 `metrics.summarize()["sharpe"]`
   **逐位相同**（`frequency=weekly/lookback=20/top_k=2` 都是 0.969228533521193，差 0.0），
   所以换成矩阵来源不会改动 study 报告已有的数字，只是让 CLI 能独立算出同一个值。
   这一步要顺手把「为什么 PSR 的门槛是设计期夏普的一半」写进注释与报告说明，而不是让人猜。
3. `quant inference` 增加一条自检输出：把 `n_trials_total`、`sr_floor`、矩阵标签与时段、`[inference]` 设定
   原样打在报告抬头，并写明「与 study 不同的唯一合法原因是试验日志又长了或矩阵换了」。
4. 补一条会用真数据的回归测试：同一份矩阵 + 同一份日志，`study._confidence_section` 与
   `ir.analyse(...)` 走 CLI 那条路径，`input`/`summary`/各 block 的 `rows` 必须完全相等；
   并且要有一小段**非空**试验日志（含与本次时段无交集的条目），否则第 1 条的口径差别测不出来。

## 顺带记录（不算缺陷，返工时一起说明）

- `runs/study_20261123_110009/summary.json` 里 `research_period.annual_return = 0.14977669893021606`，
  与 `config/research.toml` 的 `[forward_tracking]` 登记说明里写的「年化 14.98% → mu=0.000572」一致；
  登记依据可复现，这条要在最终报告里作为「判据是事前定的」的证据。
- 本次 study 只在设计期与验证期上跑（没有 `--unseal-holdout`），封存期未被读取。

# 第 4 轮评审发现汇总与返工计划

记于 2026-11-23。两位对抗评审（R4a 统计正确性、R4b 流程与掌控）的取证结果 + 主线程自查的 F-R4-1。

## 统计

- R4a（统计正确性）：17 条用例，6 通过、15 失败（含 4 条规格异议）
- R4b（流程与掌控）：11 条用例，1 通过、9 失败、1 跳过
- 主线程自查：F-R4-1（P1，完成标准破口）

失败用例按严重级别分类：

| 级别 | 数量 | 条目 |
| --- | --- | --- |
| P0（阻断性） | 3 | F-R4-1、R4b 的 inference/study 不一致、R4b 的封存期校验两把尺子 |
| P1（重要） | 8 | R4a 的 PSR 短路、PBO 块长下限、参数类型往返、R4b 的跟踪起算日、pending_reset 抹掉、重放静默、等权基准粉饰、参数匹配 |
| P2（改进） | 6 | R4a 的自相关标签、编程错误归类、选参规则注入、RC 基准对齐、PBO 零信号承诺、forward_tracking 哨兵 |
| 规格异议 | 4 | R4a 的 spec01（PBO 零信号）、spec02（forward_tracking 单位）、v02（PBO 删行方向）、bug08b（拼写合并） |

## 返工计划

按依赖关系分三批：

### 第一批：核心口径统一（F-R4-1 + R4b 的 inference/study 不一致）✓ 已完成

1. **抽出共用函数**：`sr_floor` 计算放 `inference_report.py`，输入 `(sharpe_annual, min_ratio_vs_design)`，输出 `sharpe_annual × min_ratio_vs_design ÷ √244`。
2. **统一 `n_trials_total`**：一律取试验日志全部条数，不按本次时段过滤。
3. **CLI 自检输出**：`quant inference` 在报告抬头写明 `n_trials_total`、`sr_floor`、矩阵标签与时段、`[inference]` 设定。
4. **回归测试**：同一份矩阵 + 同一份日志，`study._confidence_section` 与 `ir.analyse(...)` 走 CLI 路径，`input`/`summary`/各 block 的 `rows` 必须完全相等；含非空试验日志（有与本次时段无交集的条目）。

**交付物**：
- `src/quant/research/inference_report.py`：新增 `compute_sr_floor` 共用函数。
- `src/quant/research/study.py`：使用 `compute_sr_floor`。
- `src/quant/ops/commands_inference.py`：统一 `n_trials_total` 口径，计算并传递 `sr_floor`，增加自检输出。
- `tests/test_r4_integration.py`：更新测试，传递 `sr_floor`。
- `review/tests_r4b/test_r4b_findings.py`：修复测试的 `_payload` 函数，使用 `ir.to_json`；更新测试，计算 `sr_floor`。

**验证**：`test_inference_cli_and_study_report_give_the_same_numbers` 通过，`test_inference_cli_refuses_the_sealed_window_then_matches_the_library` 通过。

### 第二批：统计函数修复（R4a 的 bug01-bug08）

1. **bug01**：PSR 在 `sr <= sr0` 时不应短路成精确 0，应返回 `Φ(负数)` 的小概率。
2. **bug02/bug02b**：`block_length` 下限 5 应压过上界 `T/10`；stationary bootstrap 拒绝 `block_length < 5`。
3. **bug03**：自相关显著性标签在 iid 序列上应写「不显著」。
4. **bug04/bug04b**：编程错误（参数写错、S=7 等）应归为 `error`，不是 `insufficient`。
5. **bug05/bug05b**：`pbo_cscv` 和 `walk_forward` 增加 `select` 参数注入选参规则。
6. **bug06**：基准与策略日期不对齐时应拒绝，不是静默丢弃。
7. **bug07**：`effective_trials` 在相关矩阵无效时应抛 `NotEnoughData`。
8. **bug08/bug08b**：参数键往返保留类型；合成拼写在匹配前归一化。

### 第三批：流程与掌控修复（R4b 的 9 条失败）

1. **跟踪起算日**：`forward_tracking` 用被处理的交易日，不是机器日期。
2. **封存期校验**：`check_sealed` 在 `quant study` 和 `Protocol` 上用同一把尺子；读封存期数据必须 `--unseal` + 写明理由 + 留修订记录。
3. **pending_reset**：`sync_state` 保留 `pending_reset` 和 `pending_reset_field`，不被重写抹掉。
4. **重放静默**：`comparable=False` 时在日常通知里写明「这道门今天没能关」，不是只念 `alert=True`。
5. **等权基准**：缺数据时不粉饰成「持平」，报告里写明哪些天是补出来的。
6. **参数匹配**：`match` 区分整数和浮点数写法（`60` vs `60.0`），防止静默选错列。

## 规格异议处理

4 条规格异议（spec01、spec02、v02、bug08b）由主线程判定后写入 `review/R4a_findings.md` 的返工结论段。
异议的结论可能是「评审误解，维持现状」或「规格确实有歧义，澄清文字但不改代码」。

## 交付物

- `src/quant/research/inference_report.py`：抽出 `sr_floor` 共用函数。
- `src/quant/ops/commands_inference.py`：统一 `n_trials_total` 口径，增加自检输出。
- `src/quant/research/statistics.py`：修复 bug01-bug08。
- `src/quant/research/grid_store.py`：修复 bug08/bug08b。
- `src/quant/research/forward_tracking.py`：修复跟踪起算日、pending_reset、重放静默。
- `src/quant/research/protocol.py`：统一封存期校验。
- `src/quant/research/study.py`：等权基准不粉饰缺数据。
- `tests/test_r4_*.py`：更新断言，匹配新规格。
- `review/R4a_findings.md`、`review/R4b_findings.md`：追加返工结论。
- `review/R4_selfcheck_pending.md`：F-R4-1 销账。

全量测试通过后，git 提交 R4 返工。

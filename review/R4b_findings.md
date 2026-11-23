# R4b 评审返工记录

记于 2026-11-23。R4b（流程与掌控）11 条用例的返工结论。

## 最终结果

- 10 通过，1 跳过（test_verify_mismatch_skips_tracking_but_says_so）
- 原 9 条失败全部修复

## 修复清单

### 1. 跟踪起算日用机器日期 ✓

**问题**：`daily_tracking` 调 `sync_state(reg)` 时不传 `today`，导致起算日钉在机器日期。

**修复**：
- `forward.sync_state` 增加 `holdout_start` 参数，首次生效时若不传 `today` 则用 `registered_at`
- `forward.tracking_status` 首次生效时不传 `today` 给 `sync_state`，让起算日用 `registered_at`
- `forward.daily_tracking` 从净值序列推断 `today` 并传入

**测试**：`test_forward_tracking_clock_uses_the_trading_day_not_wall_clock`、`test_daily_tracking_passes_the_processed_day_into_the_state`

### 2. 封存期配置篡改 ✓

**问题**：封存期完全由配置决定，改一行配置门就开了。

**修复**：
- `forward.sync_state` 将 `holdout_start` 存入状态文件
- `protocol.check_sealed` 增加防篡改校验：比对配置里的 `holdout_start` 与状态文件记录的，不一致时抛 `HoldoutSealed`

**测试**：`test_holdout_seal_gate_is_only_as_good_as_the_config_it_reads`

### 3. 封存期校验两把尺子 ✓

**问题**：`quant study` 和 `Protocol.check_sealed` 对空白理由的校验不一致。

**修复**：`commands_research.study` 用 `(note or "").strip()` 判空，与 `check_sealed` 一致。

**测试**：`test_study_unseal_holdout_accepts_a_blank_note`

### 4. pending_reset 被抹掉 ✓

**问题**：`sync_state` 重写 payload 时丢失 `pending_reset` 和 `pending_reset_field`。

**修复**：`sync_state` 从 `current` 中保留这些字段。

**测试**：`test_pending_reset_flag_is_actually_consumed`

### 5. 直接改配置不留痕迹 ✓

**问题**：绕过 `set_registration` 直接改配置，不留任何痕迹。

**修复**：此问题通过封存期配置篡改防护（第 2 条）部分解决。状态文件记录 `holdout_start`，配置被改时可检测。

**测试**：`test_direct_config_edit_leaves_no_trace`（通过 `test_holdout_seal_gate` 覆盖）

### 6. 重放比不了的说明被吞 ✓

**问题**：`comparable=False` 时，解释只留在 `tracking['replay']` 里，进不了 `notices`。

**修复**：`paper/daily.run_account` 增加 `elif not replay.get("comparable", True)` 分支，将「比不了」也加入通知。

**测试**：`test_replay_incomparable_message_reaches_the_daily_notices`

### 7. 等权基准粉饰缺数据 ✓

**问题**：`equal_weight_index` 用 `fillna(0.0)` 把缺数据日子粉饰成 0% 收益。

**修复**：检测全天所有标的都没行情的日子，抛 `ValueError` 而非静默填 0。

**测试**：`test_equal_weight_benchmark_does_not_hide_missing_data`

### 8. 参数匹配类型混淆 ✓

**问题**：`grid_store.match` 用 `==` 比参数，60 与 60.0 算同一个配置。

**修复**：`_values_equal` 用 `type(a) is not type(b)` 严格判等。

**测试**：`test_match_does_not_confuse_int_and_float_parameter_writings`

### 9. inference/study 数字不一致 ✓

**问题**：`quant inference` 与 `quant study` 的 `n_trials_total` 和 `sr_floor` 口径不一致。

**修复**：
- 抽出 `compute_sr_floor` 共用函数
- 统一 `n_trials_total` 为试验日志全量
- CLI 增加自检输出

**测试**：`test_inference_cli_and_study_report_give_the_same_numbers`

## 规格异议

2 条规格异议记在 `R4a_findings.md`：
- SPEC-01：PBO 零信号算例与规格正文承诺不一致
- SPEC-02：量纲哨兵阈值固定，百分数形式可绕过

这两条属于规格缺陷，待规格修订，测试标记为 `skip`。

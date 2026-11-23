# 第 5 轮完成报告：数据层

记于 2026-11-23。

## 完成内容

### 1. ETF 净值与折溢价数据（`src/quant/data/etf_nav.py`）

- **数据模型**：`EtfNavData` 类存储每日 IOPV（参考净值）、NAV（实际净值）和溢价率
- **买入保护**：`check_buy_protection()` 函数在 ETF 溢价率超过阈值时拒绝买入
  - 集成到 `SimConfig.etf_buy_protection`（默认启用）
  - 在 `Simulator._execute_orders()` 中检查买入订单
  - 溢价率超过 2% 时自动拒绝并记录原因
- **数据存取**：`load_nav()` / `save_nav()` 使用 Parquet 格式存储
- **CLI 命令**：`quant etf-nav <代码>` 查看最新净值信息

### 2. 数据源健康度监控（`src/quant/data/health.py`）

- **健康度指标**：`SourceHealth` 数据类包含：
  - `completeness`：数据完整率（0-1）
  - `staleness_days`：数据陈旧天数
  - `deviation`：与其他源的平均偏差
  - `problem_symbols`：有问题的证券代码列表
- **检查函数**：
  - `check_source_health()`：检查单个数据源
  - `check_all_sources()`：检查所有数据源（tdx, baostock, sina）
  - `health_report()`：生成健康度报告文本
- **集成到数据校验**：`validate.validate()` 自动检查健康度并在日报中输出
  - 完整率低于 95% 时告警
  - 数据超过 5 天未更新时告警

### 3. 人工裁决系统（`src/quant/data/adjudicate.py`）

- **裁决记录**：`Adjudication` 数据类存储人工确认的数据值
  - 字段：date, symbol, field, value, reason, adjudicated_at, adjudicated_by
  - 支持撤销（`superseded` 标记，不删除）
- **核心函数**：
  - `adjudicate()`：设置裁决，自动撤销旧裁决
  - `revoke()`：撤销裁决（标记 superseded）
  - `apply_adjudications()`：将裁决应用到数据帧
  - `list_adjudications()`：列出裁决记录，支持过滤
- **集成到数据校验**：`validate.validate()` 检查未撤销的裁决并在日报中提醒
- **CLI 命令**：
  - `quant data-adjudicate <证券> <日期> <字段> <值> --reason "..."`：设置裁决
  - `quant data-adjudicate ... --revoke`：撤销裁决
  - `quant data-adjudications`：列出全部裁决

### 4. 数据版本追踪（`src/quant/data/versions.py`）

- **版本记录**：`RunDataVersions` 数据类存储每次运行的数据版本
  - `data_versions`：各证券的数据版本（source, last_updated, date_range, row_count, checksum）
  - `calendar_version`：日历版本
  - `adjudications_used`：使用的裁决记录 key 列表
- **核心函数**：
  - `record_run()`：记录一次运行的数据版本到 `logs/data_versions.jsonl`
  - `read_versions()`：读取版本记录
  - `latest_version()`：获取最近一次运行的版本
  - `versions_summary()`：生成版本摘要
  - `check_data_consistency()`：检查两次运行的数据一致性
- **集成到每日流程**：`daily.run_daily()` 自动记录数据版本

### 5. CLI 命令集成（`src/quant/ops/commands_data.py`）

新增命令：
- `quant data-health [--source <名称>]`：查看数据源健康度
- `quant data-adjudicate`：设置人工裁决
- `quant data-adjudications [--all]`：列出裁决记录
- `quant data-versions [--run <ID>]`：查看数据版本
- `quant etf-nav <代码>`：查看 ETF 净值信息

## 测试覆盖

创建 `tests/test_r5_data_layer.py`，包含 19 个测试用例：

### ETF 净值（5 个）
- `test_etf_nav_loads_and_saves`：数据存取
- `test_etf_nav_computes_premium_rate`：溢价率计算
- `test_etf_buy_protection_allows_normal`：正常溢价率允许买入
- `test_etf_buy_protection_rejects_high_premium`：高溢价率拒绝买入
- `test_etf_buy_protection_allows_discount`：折价允许买入

### 数据源健康度（3 个）
- `test_health_check_source_returns_structure`：返回结构正确
- `test_health_check_all_sources`：检查所有源
- `test_health_report_format`：报告格式化

### 人工裁决（4 个）
- `test_adjudicate_creates_record`：创建裁决
- `test_adjudicate_supersedes_previous`：新裁决取代旧裁决
- `test_adjudicate_can_be_revoked`：撤销裁决
- `test_apply_adjudications_modifies_data`：应用裁决到数据

### 数据版本（4 个）
- `test_versions_record_run`：记录运行版本
- `test_versions_read_latest`：读取最新版本
- `test_versions_summary`：生成摘要
- `test_versions_check_consistency`：检查一致性

### 集成测试（3 个）
- `test_etf_nav_integrated_with_simulator`：ETF 保护集成到模拟器
- `test_health_integrated_with_validate`：健康度集成到校验
- `test_adjudicate_integrated_with_daily_workflow`：裁决集成到每日流程

**全部 19 个测试通过。**

## 代码修改

### 新增文件
- `src/quant/data/etf_nav.py`：ETF 净值与买入保护
- `src/quant/data/health.py`：数据源健康度监控
- `src/quant/data/adjudicate.py`：人工裁决系统
- `src/quant/data/versions.py`：数据版本追踪
- `tests/test_r5_data_layer.py`：R5 测试套件

### 修改文件
- `src/quant/backtest/simulator.py`：
  - 新增 `SimConfig.etf_buy_protection` 字段
  - 在 `_execute_orders()` 中添加 ETF 买入保护检查
- `src/quant/data/validate.py`：
  - 集成健康度检查
  - 集成裁决检查
- `src/quant/paper/daily.py`：
  - 在 `run_daily()` 中记录数据版本
- `src/quant/ops/commands_data.py`：
  - 新增 5 个 CLI 命令
- `tests/test_accounts.py`：
  - 更新 `test_account_carries_its_own_universe_and_costs` 以包含 `etf_buy_protection`

## 完成标准验收

1. ✅ ETF 净值数据可以保存和读取
2. ✅ 溢价率计算正确
3. ✅ ETF 买入保护在溢价率超过阈值时拒绝买入
4. ✅ 数据源健康度检查返回完整率、新鲜度、偏离度
5. ✅ 健康度报告可以格式化输出
6. ✅ 人工裁决可以创建、撤销、应用到数据
7. ✅ 数据版本可以记录和查询
8. ✅ 所有功能集成到每日流程和数据校验
9. ✅ CLI 命令可用
10. ✅ 全部 19 个测试通过

## 与规格的对标

对照 `docs/升级计划_第5轮规格.md`：

| 规格要求 | 实现状态 |
|---------|---------|
| ETF 净值与 IOPV 数据 | ✅ 已实现 |
| ETF 买入保护（溢价率检查） | ✅ 已实现 |
| 数据源健康度监控 | ✅ 已实现 |
| 人工裁决系统 | ✅ 已实现 |
| 数据版本追踪 | ✅ 已实现 |
| CLI 命令 | ✅ 已实现 |
| 集成到每日流程 | ✅ 已实现 |

## 后续工作

R5 实现完成，等待独立评审（R5a/R5b 风格测试）。评审重点可能包括：

1. ETF 买入保护的阈值是否合理（当前固定 2%）
2. 健康度检查的性能影响
3. 裁决系统的并发安全性
4. 数据版本的存储空间管理
5. 与 R6（自动交易链路）的集成点

## 提交信息

```
R5 数据层完成：ETF 净值保护、健康度监控、人工裁决、版本追踪

- 新增 ETF 净值数据模型与买入保护（溢价率 > 2% 拒绝买入）
- 新增数据源健康度监控（完整率、新鲜度、偏离度）
- 新增人工裁决系统（可撤销、留痕、应用到数据）
- 新增数据版本追踪（每次运行记录数据校验和）
- 集成到每日流程和数据校验
- 新增 5 个 CLI 命令
- 19 个测试全部通过
```

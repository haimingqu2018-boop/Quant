# 第 6 轮 · 自动交易链路内核 · 完成与返工记录

## 实现范围

内核模块（`src/quant/live/`）：

- **`order.py`** — 订单状态机。`STATUSES` / `TERMINAL` / `TRANSITIONS` 三张表；`Order` 是不可变记录，`transition()` 返回新对象。
  守卫：已成交数量不倒退、`filled` 要求等于委托量、`partial → partial` 必须前进、终态不可再变。
  `ticket_fingerprint` 走 sha256 前 8 位；`make_client_order_id` 是 `{account}/{YYYY-MM-DD}/{seq:03d}@{hash}`；
  `append_order` / `read_orders` 用 append-only jsonl，遇到半行 JSON 或空行抛 `CorruptedOrderLog` 并指到行号。
- **`channel.py`** — `Channel` Protocol + `OrderRequest / OrderAck / CancelAck / OrderStatus / TradeMessage`。
- **`sim_channel.py`** — 模拟通道，实现 Protocol：涨跌停带拒单、`reject_rate` 随机拒单、
  `partial_rate` 拆单（剩余 ≤ `_TAIL_LOT=100` 强制全成）、`heartbeat` 按 `disconnect_rate` 掷骰子；
  断线时消息进缓冲、恢复后补齐；`random_seed` 非 0 时整段成交序列可复现。
- **`executor.py`** — `ExecutorConfig`（mode=live 直接拒绝）、`load_execution_config`（读 `config/execution.toml`）、
  `build_requests`（`max_orders_per_day` 与 `max_amount_per_order`）、`submit_ticket`（三重开关 + 幂等 + 先落 pending 再报单）、
  `poll`（Disconnected 时调 heartbeat 一次尝试恢复）、`reconcile`（先 poll 再按 `unresolved_policy` 撤单或标记未决）。

CLI（`src/quant/ops/commands_live.py`）：

- `quant submit-order <账户> [--force]`
- `quant order-status <账户> [--date]`
- `quant auto-run <账户> [--dry-run] [--force]`
- `quant auto-reconcile <账户> [--date]`

配置：`config/execution.toml`（`[auto_trade] / [sim_channel] / [executor] / [limits]`，全部默认关闭）。

## 评审发现与返工

由独立评审 subagent（Explore，逐个 Read 文件）出 14 条，全部已修或已解释：

| 级别 | 编号 | 现象 | 处理 |
| --- | --- | --- | --- |
| P0 | C1 | `submit_ticket` 先 `channel.submit` 再 `append_order(submitted)`，崩在中间会丢 ledger 与通道两侧不一致 | 改成 `append_order(pending) → submit → append_order(submitted/accepted or rejected)`；重启时 `known.status == "pending"` 走 re-submit 分支 |
| P0 | E1 | `auto-run` 用 `cfg.poll_interval_sec / 1000.0`，等于空转 | 改成 `time.sleep(cfg.poll_interval_sec)`；上限从 60 提到 720 |
| P0 | E3 | `_load_ticket_from_csv` 丢 blocked / signal_date，风控拦过的清单会被洗白 | 删掉 CSV loader；submit-order / auto-run 改用 `daily.make_ticket` 直接重新生成 |
| P1 | C2 | seq 用 `enumerate(ticket.lines, 1)`，blocked 行占号 | 改成只在通过限制的行走 seq；加 `test_seq_skips_blocked_lines` |
| P1 | B1 | `partial → partial` 同量自环没拒 | 加守卫：`self.status == "partial" and filled_quantity <= self.filled_quantity` 抛 IllegalTransition；加 `test_partial_to_partial_requires_progression` |
| P1 | D1 | `partial_rate=1.0` 时 `randint(1, remaining-1)` 永远走不完 | 剩余 ≤ `_TAIL_LOT` 强制全成；加 `test_sim_channel_small_remainder_completes` |
| P1 | D2 | poll 遇 Disconnected 只是 return；heartbeat 永远不被调用，无法自动恢复 | poll 捕获 Disconnected 后调一次 heartbeat 再重试 query |
| P1 | E2 | `_triple_gate` 不检查 mode=live；auto-run 路径要到 `ExecutorConfig.__post_init__` 才炸 | mode=live 移到 `_triple_gate`；submit-order / auto-run 共用 gate |
| P1 | A1 | 完成标准 4「记账与 run-daily 逐日相同」没测试 | 承认这条本轮没覆盖：executor 只做清单→订单这一层，成交→记账的回写要等 ledger.fill 接线（留到 R7 真实通道接入时一起做）。已在文档里写明 |
| P1 | D3 | execution.toml 里 `[sim_channel]` 缺 `reject_rate / fill_price_mode / price_bands` 字段 | 全部补上；`load_execution_config` 一并读出 |
| P2 | A2 | 规格 §3 `Channel.submit(order)` 与实际 `submit(request)` 签名不一致 | 接受实现：拆出 OrderRequest 让通道不依赖 Order 的 events 簿，第 7 轮真实通道按 request 报 |
| P2 | E4 | `--force` 可绕过三重开关 | 保留，但终端上打 `[bold red]!! --force !!` 醒目警告；生产开关链仍然生效 |
| P2 | E5 | submit-order 与 auto-run 的 nav 默认值不一致，会让 fingerprint 漂 | 统一走 `_nav_and_targets(entries, config)`，缺省落回 `config.initial_cash` |
| P2 | A3 | 规格 §7「quant control 增加 [auto_trade] 醒目提示」 | 留到 R8（驾驶舱那一轮）一起做，本轮 CLI 已通过 `_triple_gate` 给出可读原因 |

## 测试

`tests/test_r6_live_pipeline.py` 35 项：状态机 9 项；client_order_id / 指纹 4 项；落盘恢复 3 项；SimChannel 行为 7 项；
执行器配置 2 项；执行器主流程 10 项（含 --force、pending 重报、seq 跳号、small-remainder、partial 前进、崩溃恢复）。

`uv run pytest -q` 全套通过。

## 已知的边界

- **不做成交回写**：本轮的 executor 把订单状态记到 `orders/<day>.jsonl`；把 filled 部分转成 ledger 的 fills 输入是 R7（真实通道接入）时一起做。
- **mode=live 拒绝**：与硬约束「不连真实柜台」一致；R7 会按官方文档写 xtquant 适配器和契约测试。
- **清单的 fingerprint 是订单 + nav + targets 的哈希**：nav 和 targets 变化（哪怕订单不变）会让 seq 号漂，等同于让旧订单作废——
  这在「风控触发 → 清单变」的语义下是对的；如果你只是想重报同一份，nav / targets 必须算回同一个数（`_nav_and_targets` 已经走 entries，所以重复运行结果一致）。

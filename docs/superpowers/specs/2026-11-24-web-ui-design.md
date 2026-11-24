# Web UI 全功能控制面板设计方案

> 编写日期：2026-11-24
> 版本：v1.0

---

## 0. 概述

### 目标

为 A 股中低频量化交易系统构建一个**基于 Web 的全功能控制面板**，将现有 CLI 的全部能力搬到网页上，同时提供更好的状态感知和操作体验。

### 设计决策摘要

| 决策项 | 选择 | 理由 |
|--------|------|------|
| 导航结构 | 顶栏 + 侧边栏 | 功能域多、层级深，适合全功能面板 |
| 总览风格 | 状态卡片 + 待办清单 | 清晰回答"今天状态怎么样？需要我做什么？" |
| 功能范围 | 全功能一次做完 | 用户要求 |
| 强调色 | 暖橙（规范默认） | 与 ui-interaction-standards 一致 |
| 技术栈 | FastAPI + HTMX + 原生 JS | 体验接近 SPA，但不引入 Node.js 依赖 |

### 技术约束

- **单机本地运行**：单用户，localhost
- **Python 环境**：复用现有 Python 3.12，不装 Node.js
- **DSE 加密**：`.py` 文件由项目自带 Python 写出
- **设计规范**：严格遵循 `ui-interaction-standards`

---

## 1. 页面结构与信息架构

### 1.1 导航框架

```
┌─────────────────────────────────────────────────────────────────────┐
│  顶栏 (56px sticky)                                                  │
│  [LOGO 量化]  总览 │ 数据 │ 策略 │ 账户 │ 运维          🔔 3   ⚙   │
└──────────┬──────────────────────────────────────────────────────────┘
           │ 侧边栏 (二级导航，按当前域动态切换)
           ▼
```

- **顶栏**：5 个主入口（总览 / 数据 / 策略 / 账户 / 运维）
- **侧边栏**：当前域的二级菜单
- **手机端**：顶栏缩为底部标签栏（≤4 项），其余收入"更多"菜单
- **右上角**：告警徽标 + 设置入口

### 1.2 全部页面清单（5 域 17 页）

#### 总览域（1 页）

| 页面 | 路径 | 职责 |
|------|------|------|
| **总览** | `/` | 4 张状态卡 + 待办清单 + 快捷操作 |

#### 数据域（4 页）

| 页面 | 路径 | 职责 |
|------|------|------|
| **数据概览** | `/data` | 各来源状态、完整率、最近更新时间 |
| **数据更新** | `/data/update` | 一键更新、实时进度、修订记录 |
| **证券浏览** | `/data/symbols` | 查看每只证券的行情、质量、来源对比 |
| **交易日历** | `/data/calendar` | 日历视图、信号日标记 |

#### 策略研究域（5 页）

| 页面 | 路径 | 职责 |
|------|------|------|
| **研究概览** | `/research` | 试验统计、最佳参数、封存期状态 |
| **运行回测** | `/research/backtest` | 参数配置、实时进度、结果展示 |
| **参数网格** | `/research/grid` | 网格搜索、热力图、平滑选择 |
| **试验日志** | `/research/trials` | 全部试验记录、筛选、对比 |
| **统计推断** | `/research/inference` | PBO、Bootstrap、Walk-Forward 结果 |

#### 账户域（4 页）

| 页面 | 路径 | 职责 |
|------|------|------|
| **账户列表** | `/accounts` | 全部账户概览、快速创建 |
| **账户详情** | `/accounts/{name}` | 净值曲线、持仓、成交记录 |
| **调仓清单** | `/accounts/{name}/ticket` | 今日清单、一键下单指南 |
| **账户操作** | `/accounts/{name}/actions` | 推进、导入成交、对账、重新定基 |

#### 运维域（3 页）

| 页面 | 路径 | 职责 |
|------|------|------|
| **告警中心** | `/ops/alerts` | 全部告警、分级筛选、确认/关闭 |
| **运行日志** | `/ops/stages` | 每日运行阶段、成功/失败 |
| **系统设置** | `/ops/settings` | 标的池、费率、风控限额、研究规程 |

---

## 2. 页面详设

### 2.1 总览页 `/`

**职责**：一屏回答"今天状态怎么样？需要我做什么？"

**布局**：
- 上方 4 张状态卡片（数据 / 账户 / 告警 / 日历）
- 下方"今天要做的事"待办清单

**状态卡片内容**：
- **数据状态**：✓ 已更新 / ⚠ 部分异常，最后更新时间，来源数
- **账户净值**：净值数字，今日涨跌，累计收益
- **告警**：数量，是否需要处理
- **日历**：是否信号日，调仓频率

**待办清单**：
- 逐项显示今天要做的事
- 每项有状态：已完成 ✓ / 待操作（强调色）/ 未开始
- 点击可跳转到对应页面

**空态**：解释为什么空，给下一步

### 2.2 数据域

#### 数据概览 `/data`

- 4 张来源状态卡：完整率、最后更新时间、问题标的数
- 健康度用刻度条展示（叠文字："连对 4 / 4 源"）
- 底部最近修订记录

#### 数据更新 `/data/update`

- 点击"更新数据"后，页面就地显示进度（HTMX 轮询后端）
- 进度条 + 阶段文字
- 完成后显示各来源获取行数、修订行数、失败项
- 失败项有"重试"按钮

#### 证券浏览 `/data/symbols`

- 左侧证券列表，点击切换
- 右侧：行情图、4 来源逐日对比、质量统计
- 手机端：列表变下拉选择器

#### 交易日历 `/data/calendar`

- 月历视图，交易日高亮，信号日加标记

### 2.3 策略研究域

#### 运行回测 `/research/backtest`

**职责**：配置参数 → 运行回测 → 查看结果 → 记入日志

**参数表单**：
- 策略类型、回看天数、持有只数、调仓频率
- 最低动量、加权方式、趋势过滤、备选证券
- 时段、初始资金

**运行中**：
- 进度条 + "正在回测… 2018/2024 年"

**结果展示**：
- 净值走势图 + 基准对比
- 关键指标表：年化收益、年化波动、夏普、最大回撤、卡尔玛
- 交易统计：年换手、总费用、成交笔数
- "记入试验日志"是此屏唯一主按钮

**封存期检查**：
- 结束日期在封存期内时，弹确认框要求写明原因

#### 参数网格 `/research/grid`

- 参数组合表格 + 热力图
- 平滑选择高亮最佳参数
- 脆弱性检查警告

#### 试验日志 `/research/trials`

- 表格列出全部试验，支持筛选
- 点击展开详情，两份试验可并排对比

#### 统计推断 `/research/inference`

- PBO / Bootstrap / Walk-Forward 的结果展示
- 置信区间图、过拟合概率

### 2.4 账户域

#### 账户列表 `/accounts`

- 同类卡片等高，每张卡显示：模式、策略、净值、权益、今日涨跌
- 空态："还没有账户。点击'新建账户'开始。"

#### 账户详情 `/accounts/{name}`

- 净值走势图（含回撤标注）
- 当前持仓表
- 最近成交记录
- 信号日目标权重

#### 调仓清单 `/accounts/{name}/ticket`

**职责**：展示今日调仓清单，供对照下单

**内容**：
- 信号日、策略信息
- 清单表格：方向、证券、数量、限价、金额、备注
- "下载 CSV"是主按钮
- 阻止项用红色色条标注在对应行下方
- 标记已执行后记录到日志

#### 账户操作 `/accounts/{name}/actions`

- 推进一天 / 导入成交 / 对账 / 重新定基
- 每个操作独立卡片
- 不可逆操作有确认对话框

### 2.5 运维域

#### 告警中心 `/ops/alerts`

- 分级筛选：错误 / 警告 / 信息
- 每条告警：时间、来源、消息、状态
- 错误态四件套：人话 + 原因（折叠）+ 重试 + 出口

#### 运行日志 `/ops/stages`

- 按日分组，每天显示各阶段
- 成功绿色 ✓，失败红色 ✗

#### 系统设置 `/ops/settings`

- 标的池编辑、费率配置、风控限额、研究规程
- 每项修改后"保存"，有撤销提示

---

## 3. 后端 API 设计

### 3.1 项目结构

```
src/quant/web/
├── __init__.py
├── main.py              # FastAPI app + 启动逻辑
├── api/
│   ├── data.py          # /api/data/*
│   ├── research.py      # /api/research/*
│   ├── accounts.py      # /api/accounts/*
│   └── ops.py           # /api/ops/*
├── pages/
│   ├── dashboard.py     # 总览页 HTML 片段
│   ├── data.py
│   ├── research.py
│   ├── accounts.py
│   └── ops.py
├── templates/
│   ├── layout.html      # 全局布局
│   └── components/      # 可复用组件片段
└── static/
    ├── css/
    │   ├── tokens.css
    │   └── app.css
    └── js/
        ├── app.js
        └── charts.js
```

### 3.2 API 端点

| 域 | 方法 | 路径 | 说明 |
|---|---|---|---|
| **数据** | POST | `/api/data/update` | 触发数据更新（异步） |
| | GET | `/api/data/update/progress` | 查询更新进度（SSE） |
| | GET | `/api/data/health` | 数据源健康度 |
| | GET | `/api/data/symbols/{symbol}` | 单只证券行情 |
| **研究** | POST | `/api/research/backtest` | 运行回测（异步） |
| | GET | `/api/research/backtest/{id}/progress` | 回测进度（SSE） |
| | GET | `/api/research/backtest/{id}/result` | 回测结果 |
| | POST | `/api/research/grid` | 参数网格搜索 |
| | GET | `/api/research/trials` | 试验日志 |
| **账户** | POST | `/api/accounts` | 创建账户 |
| | GET | `/api/accounts/{name}` | 账户详情 |
| | POST | `/api/accounts/{name}/step` | 推进一天 |
| | GET | `/api/accounts/{name}/ticket` | 获取调仓清单 |
| | POST | `/api/accounts/{name}/fills` | 导入成交 |
| | POST | `/api/accounts/{name}/rebase` | 重新定基 |
| **运维** | GET | `/api/ops/alerts` | 告警列表 |
| | POST | `/api/ops/alerts/{id}/ack` | 确认告警 |
| | GET | `/api/ops/stages` | 运行阶段 |
| | PUT | `/api/ops/settings/universe` | 更新标的池 |
| | PUT | `/api/ops/settings/costs` | 更新费率 |

### 3.3 异步操作处理

长时间操作（数据更新、回测）用 **SSE（Server-Sent Events）** 推送进度：

```python
@app.post("/api/data/update")
async def trigger_update():
    task_id = uuid4()
    asyncio.create_task(run_update(task_id))
    return {"task_id": task_id}

@app.get("/api/data/update/progress")
async def update_progress(request: Request):
    async def event_stream():
        while not done:
            yield {"data": json.dumps(get_progress())}
            await asyncio.sleep(1)
    return EventSourceResponse(event_stream())
```

前端 HTMX：

```html
<button hx-post="/api/data/update"
        hx-swap="none"
        hx-on::after-request="startPolling()">
  更新数据
</button>

<div id="progress"
     hx-get="/api/data/update/progress"
     hx-trigger="every 1s"
     hx-swap="innerHTML">
  等待中...
</div>
```

---

## 4. 前端组件架构

### 4.1 共享组件

全站只一份实现，禁止各页各写一份：

| 组件 | 用途 | 文件 |
|------|------|------|
| `status-card` | 总览页状态卡 | `components/status_card.html` |
| `data-table` | 数据表格（桌面正常表格，手机堆叠块） | `components/data_table.html` |
| `alert-banner` | 就地提示（错误/成功/警告） | `components/alert_banner.html` |
| `confirm-dialog` | 确认对话框（焦点陷阱、Esc 关闭） | `components/confirm_dialog.html` |
| `progress-bar` | 进度条 + 阶段文字 | `components/progress_bar.html` |
| `nav-drawer` | 手机端侧边抽屉 | `components/nav_drawer.html` |
| `chart-line` | 净值/行情折线图（原生 Canvas） | `components/chart_line.html` |
| `chart-heatmap` | 参数网格热力图 | `components/chart_heatmap.html` |

### 4.2 表格响应式

桌面正常表格 → 手机自动转 `data-label` 堆叠块：

```html
<table class="data-table" data-mobile-stack>
  <thead>
    <tr><th>证券</th><th>方向</th><th>数量</th><th>限价</th></tr>
  </thead>
  <tbody>
    <tr data-label-证券="510300" data-label-方向="买入" data-label-数量="1000" data-label-限价="4.15">
      <td>510300</td><td>买入</td><td>1000</td><td>4.15</td>
    </tr>
  </tbody>
</table>
```

---

## 5. 设计令牌

从 ui-interaction-standards 起步模板改，只改强调色一族和 `--tap`，阶梯不动：

```css
:root {
  color-scheme: light;

  /* 层级 */
  --bg: #F3F5F9; --surface: #FFFFFF; --paper: #EDF0F6; --paper-deep: #E4E9F2;

  /* 线与边 */
  --line: #DDE3ED; --line-strong: #C6CCDB; --edge: #C6CCDB;

  /* 文字 */
  --ink: #172033; --ink-2: #55607A; --ink-3: #7A849B;

  /* 强调色：暖橙（规范默认） */
  --accent: #E8590C; --accent-ink: #B4420A;
  --accent-fill: #CC4C07; --accent-fill-hover: #BD4505; --accent-shade: #9A3803;

  /* 语义色 */
  --good: #2F9E44; --good-soft: #DCEFE1; --good-ink: #2B7A3B;
  --bad: #C92A2A;  --bad-soft: #FBE4E4;  --bad-ink: #A61919;
  --warn: #F59F00; --warn-soft: #FBEED0; --warn-ink: #8A5B00;
  --info: #1971C2; --info-soft: #DCEAF7; --info-ink: #0F4C86;

  /* 焦点 */
  --focus: #1F5FD0; --focus-glow: #BBDBFF;

  /* 深色面板（暂不启用） */
  --panel: #172033; --panel-2: #223052; --panel-line: #41506F;
  --panel-text: #C4CFE4; --panel-muted: #8FA0BE; --panel-fill: #34425F;
  --panel-good: #63C178; --panel-warn: #F3C24B; --panel-bad: #F2807C;
  --panel-accent: #FF8A3D; --panel-on: #FFFFFF; --panel-focus: #FFD9A8;

  /* 阶梯（不动） */
  --t-12: 12px; --t-14: 14px; --t-16: 16px; --t-18: 18px;
  --t-22: 22px; --t-28: 28px; --t-40: 40px;
  --s-4: 4px; --s-8: 8px; --s-12: 12px; --s-16: 16px;
  --s-24: 24px; --s-32: 32px; --s-48: 48px;
  --r-card: 18px; --r-btn: 14px; --r-field: 12px; --r-pill: 999px;
  --ease: 160ms cubic-bezier(.2, .7, .3, 1);

  /* 外壳 */
  --page-max: 1040px; --gutter: 16px; --bar-h: 56px; --tabbar-h: 64px;
  --tap: 44px;

  /* 字体 */
  --font-ui: system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
  --font-num: "DIN Alternate", "Bahnschrift", "Segoe UI", system-ui, sans-serif;
  --shadow-card: 0 1px 2px rgba(23,32,51,.06), 0 8px 20px -16px rgba(23,32,51,.35);
}
@media (min-width: 700px) { :root { --gutter: 24px; } }
```

---

## 6. 错误处理与反馈

### 6.1 就地提示

提示贴着触发控件出现，不集中堆在页面顶部：

```html
<label>回看天数</label>
<input type="number" value="-5" aria-invalid="true" class="field-error">
<div class="alert-banner alert-bad" role="alert">
  <strong>应是正整数</strong>
  <span>回看天数不能为负数，请输入 1 到 500 之间的整数。</span>
</div>
```

### 6.2 错误态四件套

```html
<div class="error-state">
  <h3>数据更新失败</h3>
  <p>BaoStock 连接超时，其他 3 个来源正常。</p>
  <details>
    <summary>技术细节</summary>
    <pre>TimeoutError: BaoStock 登录超时（30s）
Traceback...（折叠）</pre>
  </details>
  <div class="error-actions">
    <button class="btn-primary">重试</button>
    <a href="/data" class="btn-text">返回数据概览</a>
  </div>
</div>
```

### 6.3 空态

```html
<div class="empty-state">
  <p>还没有运行过回测。</p>
  <p>点击"运行回测"开始第一次试验。</p>
  <a href="/research/backtest" class="btn-primary">运行回测</a>
</div>
```

### 6.4 长任务进度

```html
<div class="progress-toast" role="status">
  <span class="progress-text">正在回测… 2018/2024 年</span>
  <div class="progress-bar">
    <div class="progress-fill" style="width: 75%"></div>
  </div>
</div>
```

---

## 7. 启动与运行

### 7.1 启动命令

```bash
# 启动 Web 服务
quant web

# 默认监听 localhost:8000
# 自动打开浏览器
# 按 Ctrl+C 停止
```

### 7.2 依赖

```toml
# pyproject.toml 新增
[project.optional-dependencies]
web = [
    "fastapi>=0.104",
    "uvicorn[standard]>=0.24",
    "sse-starlette>=1.6",
    "python-multipart>=0.0.6",
]
```

不引入前端构建工具，不装 npm。

### 7.3 项目结构总览

```
D:\workspace\claude\quant\
├── src/quant/
│   ├── ... (现有模块)
│   └── web/                    # 新增：Web 层
│       ├── __init__.py
│       ├── main.py             # FastAPI app
│       ├── api/                # JSON API
│       ├── pages/              # HTML 页面片段
│       ├── templates/          # 布局 + 组件
│       └── static/             # CSS + JS
├── config/                     # 现有配置
├── data/                       # 现有数据
└── docs/
    └── superpowers/specs/
        └── 2026-11-24-web-ui-design.md  # 本设计文档
```

---

## 8. 规范合规性

本设计严格遵循 `ui-interaction-standards`，关键合规项：

| 规范要求 | 本设计实现 |
|---------|----------|
| 一屏只回答一个问题 | 每个页面明确职责，总览页只回答"今天状态怎么样" |
| 一个强调色，职责写死 | 暖橙只用于：主按钮 / 待操作项 / 信号日标识 |
| 在哪里出错就在哪里说话 | 就地提示，不集中堆在顶部 |
| 字号阶梯 7 档 | 12/14/16/18/22/28/40，不新增 |
| 间距 8 档 | 4/8/12/16/24/32/48 |
| 圆角 4 档 | 卡片 18 / 按钮 14 / 输入框 12 / 胶囊 999 |
| 动效 160ms | 全站一个 `160ms cubic-bezier(.2,.7,.3,1)` |
| 可点区域 ≥ 44px | `--tap: 44px` |
| 版心 1040px | `--page-max: 1040px` |
| 三档视口实测 | 390×844 / 820×1180 / 1440×1000 |
| 一屏只允许一个可用主按钮 | 严格检查 |
| 状态不依赖颜色区分 | 叠文字、图标、形状 |
| 徽章浅底深字 | 不用实心彩色 |
| 表格手机堆叠块 | `data-label` 方案 |
| 错误态四件套 | 人话 + 原因 + 重试 + 出口 |
| 空态解释为什么空 | 给下一步 |
| 确认对话框焦点陷阱 | 取消在左、确认在右、焦点默认在取消 |
| 禁止原生 alert/confirm | 全部自定义 |
| DOM 顺序 == 视觉顺序 | 用 grid 摆放，不用 order |

---

## 9. 验收标准

### 9.1 功能验收

- [ ] 全部 17 个页面可访问
- [ ] 数据更新、回测运行等长任务有实时进度
- [ ] 手机端三档视口无横向溢出
- [ ] 错误态四件套完整
- [ ] 空态有解释和下一步

### 9.2 规范合规验收

```bash
# 静态自查
python scripts/audit_static.py src/quant/web/static --tokens tokens.css

# 运行时自查（三档视口）
python scripts/audit_ui.py http://localhost:8000/ --paths / --paths /data --paths /accounts
```

### 9.3 性能验收

- 首屏加载 < 2 秒（本地）
- API 响应 < 500ms（不含长任务）
- 无 NaN / undefined / 0/0 显示

---

## 10. 未解决事项

无。

---

## 附录 A：页面线框图

见 `docs/superpowers/specs/web-ui-mockups/` 目录（由视觉伴侣生成）。

## 附录 B：API 详细契约

见 `docs/superpowers/specs/web-ui-api-contract.md`（实现阶段补充）。

# 指数成分导入标的池 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Web UI 证券管理页面添加"从指数成分导入"功能，一键将沪深300/中证500成分股批量添加到标的池

**Architecture:** 
- 后端新增 API 端点，调用 BaoStock 获取指数历史时点成分
- 前端在证券管理页面添加导入表单（指数选择 + 导入模式 + 日期）
- 导入后自动写入 `universe_stock.toml`

**Tech Stack:** FastAPI, BaoStock API, TOML, Jinja2 templates

## Global Constraints

- 使用现有 BaoStock 集成（`src/quant/data/sources/bao.py`）
- 写入 `config/universe_stock.toml`（股票标的池配置文件）
- 遵循现有 securities API 模式（`src/quant/web/api/securities.py`）
- 涨跌幅限制默认 ±10%（`limit = [{from = "2020-01-01", pct = 0.1}]`）
- t0 默认为 false（股票 T+1）

---

### Task 1: 指数成分获取 API

**Files:**
- Modify: `src/quant/web/api/securities.py` — 添加 `POST /api/securities/import-index` 端点
- Test: `tests/test_import_index.py`

**Interfaces:**
- Consumes: `baostock.query_hs300_stocks(date)`, `baostock.query_zz500_stocks(date)`
- Produces: JSON `{imported: [{symbol, name}], skipped: [symbol], error?}`

- [ ] **Step 1: 编写失败测试**

```python
# tests/test_import_index.py
import pytest
from fastapi.testclient import TestClient

def test_import_index_hs300_returns_constituents():
    """测试从沪深300导入成分股"""
    from quant.web.main import create_app
    app = create_app()
    client = TestClient(app)
    
    # 导入沪深300成分
    response = client.post("/api/securities/import-index", json={
        "index_code": "000300.SH",
        "date": "2024-01-02",
        "mode": "append"
    })
    assert response.status_code == 200
    data = response.json()
    assert "imported" in data
    assert len(data["imported"]) > 0  # 至少有成分股
    # 检查返回的 symbol 格式正确
    for item in data["imported"]:
        assert "." in item["symbol"]  # 如 600519.SH

def test_import_index_invalid_code():
    """测试无效指数代码"""
    from quant.web.main import create_app
    app = create_app()
    client = TestClient(app)
    
    response = client.post("/api/securities/import-index", json={
        "index_code": "999999.SH",  # 不存在的指数
        "date": "2024-01-02",
        "mode": "append"
    })
    assert response.status_code == 400 or "error" in response.json()
```

- [ ] **Step 2: 运行测试验证失败**

```bash
.venv/Scripts/python.exe -m pytest tests/test_import_index.py -v
```

Expected: FAIL — endpoint 不存在

- [ ] **Step 3: 实现 API 端点**

在 `src/quant/web/api/securities.py` 添加：

```python
@router.post("/import-index")
async def import_from_index(request: Request):
    """从指数成分导入标的池。
    
    Body:
        index_code: 指数代码，如 000300.SH（沪深300）、000905.SH（中证500）
        date: 查询日期，如 2024-01-02
        mode: append（追加）或 replace（覆盖）
    """
    import baostock as bs
    
    body = await request.json()
    index_code = body.get("index_code")
    query_date = body.get("date")
    mode = body.get("mode", "append")
    
    if not index_code or not query_date:
        return {"error": "缺少 index_code 或 date 参数"}
    
    if mode not in ("append", "replace"):
        return {"error": "mode 必须是 append 或 replace"}
    
    # 支持的指数
    INDEX_MAP = {
        "000300.SH": "hs300",
        "000905.SH": "zz500",  # 中证500
    }
    
    if index_code not in INDEX_MAP:
        return {"error": f"不支持的指数 {index_code}，可选：{list(INDEX_MAP.keys())}"}
    
    index_name = INDEX_MAP[index_code]
    
    # 调用 BaoStock 获取成分
    import contextlib
    import io
    
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            bs.login()
        
        if index_name == "hs300":
            result = bs.query_hs300_stocks(date=query_date)
        else:
            result = bs.query_zz500_stocks(date=query_date)
        
        # 读取结果
        constituents = []
        while result.error_code == "0" and result.next():
            row = result.get_row_data()
            constituents.append({
                "symbol": row[1],  # code 字段，如 sh.600519
                "name": row[2] if len(row) > 2 else "",
            })
        
        bs.logout()
    except Exception as e:
        return {"error": f"获取指数成分失败：{e}"}
    
    if not constituents:
        return {"error": f"{query_date} 没有查到 {index_code} 的成分"}
    
    # 转换 symbol 格式：sh.600519 -> 600519.SH
    from quant.data.symbols import Symbol
    imported = []
    skipped = []
    
    for item in constituents:
        try:
            # BaoStock 格式: sh.600519 -> 600519.SH
            bs_code = item["symbol"]
            exchange, code = bs_code.split(".")
            suffix = exchange.upper()
            standard_symbol = f"{code}.{suffix}"
            
            # 验证格式
            Symbol.parse(standard_symbol)
            imported.append({
                "symbol": standard_symbol,
                "name": item["name"],
            })
        except Exception:
            skipped.append(item["symbol"])
    
    # 如果 mode=replace，先清空现有标的
    if mode == "replace":
        from quant import paths
        from quant.config import _write_toml
        universe_path = paths.config_dir() / "universe_stock.toml"
        # 保留 benchmark，清空 stock 列表
        # TODO: 实现覆盖逻辑
    
    return {
        "imported": imported,
        "skipped": skipped,
        "count": len(imported),
    }
```

- [ ] **Step 4: 运行测试验证通过**

```bash
.venv/Scripts/python.exe -m pytest tests/test_import_index.py -v
```

- [ ] **Step 5: 提交**

```bash
git add src/quant/web/api/securities.py tests/test_import_index.py
git commit -m "feat(web): 指数成分导入 API"
```

---

### Task 2: 写入标的池配置文件

**Files:**
- Modify: `src/quant/web/api/securities.py` — 实现写入 `universe_stock.toml` 的逻辑
- Test: `tests/test_import_index.py` — 添加写入测试

**Interfaces:**
- Consumes: Task 1 的 API 返回的 imported 列表
- Produces: 更新后的 `config/universe_stock.toml`

- [ ] **Step 1: 编写写入逻辑测试**

```python
def test_import_index_writes_to_universe_file(tmp_path):
    """测试导入后写入 universe_stock.toml"""
    # 准备临时配置目录
    import shutil
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    shutil.copy("config/universe_stock.toml", config_dir)
    
    # Mock paths.config_dir
    from unittest.mock import patch
    with patch("quant.paths.config_dir", return_value=config_dir):
        from quant.web.main import create_app
        from fastapi.testclient import TestClient
        app = create_app()
        client = TestClient(app)
        
        response = client.post("/api/securities/import-index", json={
            "index_code": "000300.SH",
            "date": "2024-01-02",
            "mode": "append"
        })
        
        # 验证文件被更新
        import tomli
        with open(config_dir / "universe_stock.toml", "rb") as f:
            data = tomli.load(f)
        
        # 应该有 stock 段被添加
        assert "stock" in data
        assert len(data["stock"]) > 0
```

- [ ] **Step 2: 实现写入逻辑**

在 `import_from_index` 函数末尾添加：

```python
    # 写入 universe_stock.toml
    from quant import paths
    import tomli
    import tomli_w
    
    universe_path = paths.config_dir() / "universe_stock.toml"
    
    # 读取现有配置
    if universe_path.exists():
        with open(universe_path, "rb") as f:
            config = tomli.load(f)
    else:
        config = {}
    
    if "stock" not in config:
        config["stock"] = []
    
    # 追加新股票
    existing_symbols = {item["symbol"] for item in config["stock"]}
    added = 0
    
    for item in imported:
        symbol = item["symbol"]
        if symbol in existing_symbols:
            continue
        
        config["stock"].append({
            "symbol": symbol,
            "kind": "stock",
            "asset_class": f"{index_name}成分",
            "t0": False,
            "limit": [{"from": "2020-01-01", "pct": 0.1}],
        })
        existing_symbols.add(symbol)
        added += 1
    
    # 写回文件
    with open(universe_path, "wb") as f:
        tomli_w.dump(config, f)
    
    return {
        "imported": imported,
        "skipped": skipped,
        "added_count": added,
        "message": f"已导入 {added} 只股票到 universe_stock.toml",
    }
```

- [ ] **Step 3: 运行测试**

```bash
.venv/Scripts/python.exe -m pytest tests/test_import_index.py -v
```

- [ ] **Step 4: 提交**

```bash
git add src/quant/web/api/securities.py tests/test_import_index.py
git commit -m "feat(web): 指数成分导入写入标的池配置"
```

---

### Task 3: 前端 UI — 导入表单

**Files:**
- Modify: `src/quant/web/templates/pages/ops_securities.html` — 添加导入表单区域

**Interfaces:**
- Consumes: Task 1/2 的 API `POST /api/securities/import-index`
- Produces: 用户界面

- [ ] **Step 1: 添加 HTML 表单**

在 `ops_securities.html` 的"批量导入"卡片后面添加：

```html
<!-- 从指数成分导入 -->
<div class="card" style="margin-bottom:var(--s-24);">
  <div class="card-title">从指数成分导入</div>
  <p class="text-muted" style="font-size:var(--t-14);margin-bottom:var(--s-12);">
    从沪深300、中证500等指数的历史成分批量导入股票到标的池
  </p>
  <form id="index-import-form" style="display:flex;gap:var(--s-12);align-items:end;flex-wrap:wrap;">
    <div class="field" style="margin:0;">
      <label for="index-code">指数</label>
      <select id="index-code" name="index_code">
        <option value="000300.SH">沪深300</option>
        <option value="000905.SH">中证500</option>
      </select>
    </div>
    <div class="field" style="margin:0;">
      <label for="index-date">查询日期</label>
      <input type="date" id="index-date" name="date" value="2024-01-02" required>
    </div>
    <div class="field" style="margin:0;">
      <label for="import-mode">模式</label>
      <select id="import-mode" name="mode">
        <option value="append">追加到现有标的</option>
        <option value="replace">覆盖现有标的</option>
      </select>
    </div>
    <button type="submit" class="btn btn-secondary">导入</button>
  </form>
  <div id="index-import-message" style="margin-top:var(--s-12);"></div>
</div>
```

- [ ] **Step 2: 添加 JavaScript 处理逻辑**

在 `<script>` 标签内添加：

```javascript
// 指数成分导入
document.getElementById('index-import-form').addEventListener('submit', function(e) {
  e.preventDefault();
  const formData = new FormData(this);
  const data = Object.fromEntries(formData);
  const msg = document.getElementById('index-import-message');
  
  msg.innerHTML = '<div class="alert-banner alert-info">正在获取指数成分...</div>';
  
  fetch('/api/securities/import-index', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data)
  })
    .then(r => r.json())
    .then(result => {
      if (result.error) {
        msg.innerHTML = `<div class="alert-banner alert-bad">${result.error}</div>`;
      } else {
        const skippedMsg = result.skipped?.length ? `，${result.skipped.length} 只跳过（格式问题）` : '';
        msg.innerHTML = `<div class="alert-banner alert-good">
          导入成功：${result.added_count} 只股票已添加到标的池${skippedMsg}
        </div>`;
        // 刷新标的池列表
        loadSecurities();
      }
    })
    .catch(err => {
      msg.innerHTML = `<div class="alert-banner alert-bad">请求失败：${err.message}</div>`;
    });
});
```

- [ ] **Step 3: 验证 UI 显示**

启动 Web 服务器，访问 `/ops/securities`，检查新增的导入表单是否正确显示。

- [ ] **Step 4: 提交**

```bash
git add src/quant/web/templates/pages/ops_securities.html
git commit -m "feat(web): 证券管理页面添加指数成分导入 UI"
```

---

### Task 4: 端到端测试

**Files:**
- Test: `tests/test_import_index_e2e.py`

- [ ] **Step 1: 编写 E2E 测试**

```python
def test_import_index_end_to_end():
    """端到端测试：API 调用 -> 获取成分 -> 写入文件"""
    from quant.web.main import create_app
    from fastapi.testclient import TestClient
    from quant import paths
    import tomli
    
    app = create_app()
    client = TestClient(app)
    
    # 备份原文件
    universe_path = paths.config_dir() / "universe_stock.toml"
    backup = universe_path.read_bytes()
    
    try:
        # 调用导入 API
        response = client.post("/api/securities/import-index", json={
            "index_code": "000300.SH",
            "date": "2024-01-02",
            "mode": "append"
        })
        
        assert response.status_code == 200
        data = response.json()
        assert data["added_count"] > 0
        
        # 验证文件被更新
        with open(universe_path, "rb") as f:
            config = tomli.load(f)
        
        # 检查新添加的股票
        symbols = [item["symbol"] for item in config.get("stock", [])]
        assert len(symbols) > 0
        
    finally:
        # 恢复原文件
        universe_path.write_bytes(backup)
```

- [ ] **Step 2: 运行 E2E 测试**

```bash
.venv/Scripts/python.exe -m pytest tests/test_import_index_e2e.py -v
```

- [ ] **Step 3: 提交**

```bash
git add tests/test_import_index_e2e.py
git commit -m "test(web): 指数成分导入端到端测试"
```

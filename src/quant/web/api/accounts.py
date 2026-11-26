"""账户域 API。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
from fastapi import APIRouter, File, UploadFile

from quant import paths as qpaths

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


@router.get("")
async def list_accounts():
    """账户列表。"""
    accounts = []
    base = qpaths.accounts_dir()
    if base.exists():
        for d in sorted(base.iterdir()):
            if d.is_dir() and (d / "account.json").exists():
                with open(d / "account.json", encoding="utf-8") as f:
                    config = json.load(f)

                # 读取最新状态
                state = _get_account_state(d.name)

                accounts.append({
                    "name": d.name,
                    "mode": config.get("mode", "paper"),
                    "strategy": config.get("strategy", {}),
                    "initial_cash": config.get("initial_cash", 0),
                    "start": config.get("start", ""),
                    "state": state,
                })
    return {"accounts": accounts}


@router.get("/{name}")
async def get_account(name: str):
    """账户详情。"""
    account_dir = qpaths.accounts_dir() / name
    if not (account_dir / "account.json").exists():
        return {"error": f"账户 {name} 不存在"}

    with open(account_dir / "account.json", encoding="utf-8") as f:
        config = json.load(f)

    state = _get_account_state(name)

    return {
        "name": name,
        "config": config,
        "nav": state.get("nav"),
        "equity": state.get("equity"),
        "positions": state.get("positions_count"),
        "state": state,
    }


@router.get("/{name}/nav-history")
async def get_nav_history(name: str, limit: int = 500):
    """账户净值历史（从 journal.jsonl 读取）。"""
    try:
        account_dir = qpaths.accounts_dir() / name
        journal = account_dir / "journal.jsonl"
        if not journal.exists():
            return {"nav": [], "count": 0}

        lines = journal.read_text(encoding="utf-8").strip().splitlines()
        if not lines:
            return {"nav": [], "count": 0}

        history = []
        for line in lines[-limit:]:
            try:
                entry = json.loads(line)
                state = entry.get("state", {})
                day = state.get("last_day")
                nav = state.get("nav")
                if day and nav is not None:
                    history.append({"date": day, "value": nav})
            except (json.JSONDecodeError, KeyError):
                continue
        return {"nav": history, "count": len(history)}
    except Exception as e:
        return {"error": str(e), "nav": [], "count": 0}


@router.post("/{name}/step")
async def step_account(name: str, date_str: str = None):
    """推进账户一天。"""
    try:
        from quant import control
        from quant.execution.ticket import load_risk
        from quant.paper.daily import run_account

        target_date = date_str or str(date.today())
        asof = pd.Timestamp(target_date).date()

        limits = load_risk()
        problems = []  # Web界面暂不传递问题列表
        controls = control.Controls()

        result = run_account(name, asof, limits, problems, controls=controls)

        # 读取更新后的账户状态
        state = _get_account_state(name)

        return {
            "status": "ok" if result.ok else "error",
            "date": target_date,
            "nav": state.get("nav"),
            "equity": state.get("equity"),
            "halted": result.halted,
            "advanced": result.advanced,
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


@router.get("/{name}/ticket")
async def get_ticket(name: str):
    """获取调仓清单。"""
    try:
        from quant.execution.ticket import build_ticket, load_risk
        from quant.market import MarketData
        from quant.paper.ledger import load_account

        account, ledger = load_account(name)
        universe = ledger.config.build_universe()
        market = MarketData.load(universe)
        limits = load_risk()

        # 获取最新的委托
        orders = account.pending
        if not orders:
            return {"lines": [], "blocked": [], "message": "没有待执行的委托"}

        trade_day = pd.Timestamp.today()
        signal_day = trade_day - pd.Timedelta(days=1)

        ticket = build_ticket(
            account_name=name,
            account=account,
            orders=orders,
            market=market,
            universe=universe,
            limits=limits,
            signal_day=signal_day,
            trade_day=trade_day,
            nav_history=pd.Series([account.units]),
        )

        return {
            "account": name,
            "signal_date": ticket.signal_date,
            "trade_date": ticket.trade_date,
            "lines": [
                {
                    "symbol": line.symbol,
                    "name": line.name,
                    "side": line.side,
                    "quantity": line.quantity,
                    "reference_price": line.reference_price,
                    "limit_price": line.limit_price,
                    "amount": line.amount,
                    "note": line.note,
                }
                for line in ticket.lines
            ],
            "blocked": ticket.blocked,
            "warnings": ticket.warnings,
            "actionable": ticket.actionable,
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/{name}/fills")
async def import_fills(name: str, file: UploadFile = File(...), date_str: str = None):
    """导入成交。"""
    try:
        import tempfile

        from quant.execution.fills import consolidate, parse_fills
        from quant.market import MarketData
        from quant.paper.ledger import load_account

        account, ledger = load_account(name)
        universe = ledger.config.build_universe()
        costs = ledger.config.build_costs()
        market = MarketData.load(universe)

        target_date = date_str or str(date.today())
        day = pd.Timestamp(target_date)

        # 保存上传文件到临时目录
        with tempfile.NamedTemporaryFile(suffix=Path(file.filename).suffix, delete=False) as tmp:
            content = await file.read()
            tmp.write(content)
            tmp_path = Path(tmp.name)

        rows = parse_fills(tmp_path, day, universe)
        fills = consolidate(rows, day, account.pending, market, universe, costs)

        tmp_path.unlink()

        return {
            "status": "ok",
            "fills_count": len(fills),
            "fills": [
                {
                    "symbol": f.symbol,
                    "side": f.side,
                    "quantity": f.quantity,
                    "price": f.price,
                    "amount": f.amount,
                }
                for f in fills
            ],
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


# ---------------------------------------------------------------------------
# 新增端点
# ---------------------------------------------------------------------------


@router.post("")
async def create_account(body: dict):
    """新建账户。

    Body: {name, mode, initial_cash, start, strategy: {type, lookback, top_k, frequency}, risk: {}}
    """
    try:
        from quant.config import ConfigError, load_costs, load_universe
        from quant.data import calendar
        from quant.execution.ticket import load_overlay
        from quant.ops import params as params_module
        from quant.ops.commands_data import parse_day
        from quant.paper import ledger
        from quant.strategy import etf_rotation as strategies

        name = body.get("name")
        mode = body.get("mode", "paper")
        cash = float(body.get("initial_cash", 20000.0))
        start = body.get("start")
        strategy_cfg = body.get("strategy", {})
        strategy_type = strategy_cfg.get("type", "rotation")
        lookback = strategy_cfg.get("lookback")
        top_k = strategy_cfg.get("top_k")
        frequency = strategy_cfg.get("frequency")

        # 额外策略参数（min_momentum、weighting 等）
        extra_params = []
        for key in ("min_momentum", "weighting", "hold_rank", "vol_lookback", "trend_ma"):
            val = strategy_cfg.get(key)
            if val is not None:
                extra_params.append(f"{key}={val}")

        if not name:
            return {"error": "缺少 name"}

        first = parse_day(start) or calendar.latest_trading_day(date.today()).date()
        if not calendar.is_trading_day(first):
            return {"error": f"{first} 不是交易日"}

        try:
            spec = params_module.strategy_spec(
                strategy_type, lookback, top_k, frequency, extra_params or None
            )
        except (ValueError, ConfigError) as exc:
            return {"error": str(exc)}

        missing = strategies.required(spec)
        if missing:
            return {"error": f"{strategy_type} 策略要写明 {'、'.join(missing)}"}

        rules = load_overlay()
        # 风险覆盖层参数
        risk_cfg = body.get("risk", {})
        for path, raw in risk_cfg.items():
            params_module.assign(rules, path, str(raw))

        config = ledger.AccountConfig(
            name=name,
            mode=mode,
            initial_cash=cash,
            start=first.isoformat(),
            strategy=spec,
        )
        try:
            folder = ledger.create_account(config, load_universe(), load_costs(), rules)
        except (ledger.LedgerError, ValueError, TypeError) as exc:
            return {"error": str(exc)}

        return {
            "status": "ok",
            "name": name,
            "folder": str(folder),
            "start": first.isoformat(),
            "strategy": spec,
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/{name}/verify")
async def verify_account(name: str):
    """用当前数据和代码把账户全部历史重算一遍，与日志逐日比对。"""
    try:
        from quant.paper import daily, ledger

        entries = ledger.read_journal(name)
        if not entries:
            return {"error": "账户还没有处理过任何交易日", "ok": False}

        market = daily.load_market(name, pd.Timestamp(entries[-1]["date"]))
        found = ledger.verify(name, market)
        return {
            "ok": len(found) == 0,
            "mismatches": [str(m) for m in found],
            "count": len(entries),
        }
    except Exception as e:
        return {"error": str(e), "ok": False}


@router.post("/{name}/rebase")
async def rebase_account(name: str, body: dict):
    """重新定基：声明从最后一天起以日志里的状态为准。

    Body: {reason}
    """
    try:
        from quant.paper import ledger

        reason = body.get("reason", "")
        if not reason.strip():
            return {"error": "缺少 reason"}
        mark = ledger.rebase(name, reason)
        return {"status": "ok", "date": mark["date"], "reason": mark["reason"]}
    except Exception as e:
        return {"error": str(e)}


@router.post("/{name}/reconfigure")
async def reconfigure_account(name: str, body: dict):
    """中途调整账户的策略参数、撮合设定、费率、标的池或风控规则。

    Body: {reason, lookback?, top_k?, frequency?,
           settings: [{"path": "sim.price_band", "value": "0.03"}],
           use_global_universe?, use_global_costs?, effective_from?}
    """
    try:
        import copy

        from quant import config as config_module
        from quant.config import load_costs, load_universe
        from quant.data import calendar
        from quant.ops import params as params_module
        from quant.ops.commands_data import parse_day
        from quant.paper import ledger
        from quant.strategy import etf_rotation as strategies

        reason = body.get("reason", "")
        if not reason.strip():
            return {"error": "缺少 reason"}

        current = ledger.load_config(name)
        changes: dict[str, dict] = {}

        def section(key: str) -> dict:
            if key not in changes:
                changes[key] = copy.deepcopy(getattr(current, key))
            return changes[key]

        if body.get("use_global_universe"):
            changes["universe"] = config_module.universe_to_dict(load_universe())
        if body.get("use_global_costs"):
            changes["costs"] = config_module.costs_to_dict(load_costs())

        # 策略参数
        lookback = body.get("lookback")
        top_k = body.get("top_k")
        frequency = body.get("frequency")

        # settings 列表: [{"path": "sim.price_band", "value": "0.03"}, ...]
        settings_list = body.get("settings", [])
        settings_pairs = [(s["path"], str(s["value"])) for s in settings_list]

        # 换策略类型
        default_kind = strategies.EtfRotation.kind
        kinds = [
            params_module.parse_value(raw)
            for path, raw in settings_pairs
            if path.strip() == "strategy.type"
        ]
        if kinds and kinds[-1] != current.strategy.get("type", default_kind):
            changes["strategy"] = {}

        for key, value in (("lookback", lookback), ("top_k", top_k), ("frequency", frequency)):
            if value is not None:
                section("strategy")[key] = value

        for path, raw in settings_pairs:
            head = params_module.split_path(path)[:1]
            if not head or head[0] not in ledger.RECONFIGURABLE or "." not in path:
                return {
                    "error": f"settings path 要以 {list(ledger.RECONFIGURABLE)} 之一开头: {path!r}"
                }
            try:
                params_module.assign(section(head[0]), path.split(".", 1)[1], raw)
            except ValueError as exc:
                return {"error": str(exc)}

        if not changes:
            return {"error": "没有指定任何要改的项"}

        if "strategy" in changes:
            spec = changes["strategy"]
            if spec.get("type") == default_kind:
                del spec["type"]
            for key in [k for k, v in spec.items()
                        if v is None and current.strategy.get(k, 0) is not None]:
                del spec[key]
            missing = strategies.required(spec)
            if missing:
                return {"error": f"{spec.get('type', default_kind)} 策略要写明 {'、'.join(missing)}"}

        after = None
        effective_from = body.get("effective_from")
        if effective_from is not None:
            first = parse_day(effective_from)
            if not calendar.is_trading_day(first):
                return {"error": f"{first} 不是交易日"}
            after = f"{calendar.prev_trading_day(first):%Y-%m-%d}"

        mark = ledger.reconfigure(name, changes, reason, after)
        return {
            "status": "ok",
            "after": mark["after"],
            "diff": mark["diff"],
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/{name}/cashflow")
async def get_cashflow(name: str):
    """现金流水 / 日志中的资金进出条目。"""
    try:
        account_dir = qpaths.accounts_dir() / name
        journal = account_dir / "journal.jsonl"
        if not journal.exists():
            return {"entries": [], "count": 0}

        lines = journal.read_text(encoding="utf-8").strip().splitlines()
        if not lines:
            return {"entries": [], "count": 0}

        result = []
        for line in lines:
            try:
                entry = json.loads(line)
                # 提取现金相关字段
                state = entry.get("state", {})
                record = entry.get("record", {})
                cash = state.get("cash")
                deposit = state.get("deposit", 0)
                adjustment = state.get("adjustment", 0)
                if cash is not None or deposit or adjustment:
                    result.append({
                        "date": entry.get("date"),
                        "cash": cash,
                        "deposit": deposit,
                        "adjustment": adjustment,
                        "equity": record.get("equity"),
                        "nav": record.get("nav"),
                    })
            except (json.JSONDecodeError, KeyError):
                continue
        return {"entries": result, "count": len(result)}
    except Exception as e:
        return {"error": str(e), "entries": [], "count": 0}


@router.post("/{name}/position-adjust")
async def position_adjust(name: str, body: dict):
    """持仓修正：把账面的持仓份额改成实际数。

    Body: {positions: [{"symbol": "510300.SH", "quantity": 9900}], reason, date?}
    """
    try:
        from quant.data.symbols import Symbol
        from quant.paper import ledger

        reason = body.get("reason", "")
        if not reason.strip():
            return {"error": "持仓修正必须写明原因"}

        positions = body.get("positions", [])
        if not positions:
            return {"error": "缺少 positions"}

        day_text = body.get("date")
        from quant.ops.commands_data import parse_day
        day = parse_day(day_text) or date.today()
        key = f"{day:%Y-%m-%d}"

        config = ledger.load_config(name)
        account = ledger.load_account(name, config)
        inputs = ledger.read_inputs(name, key)
        universe = config.build_universe()

        lines = []
        for item in positions:
            symbol_str = item.get("symbol", "")
            actual = int(item.get("quantity", 0))
            try:
                symbol = str(Symbol.parse(symbol_str))
            except ValueError:
                return {"error": f"持仓格式有误: {symbol_str!r}"}
            if symbol not in universe.instruments:
                return {"error": f"{symbol} 不在这个账户的标的池内"}
            if actual < 0:
                return {"error": "份额不能为负"}
            book = account.shares(symbol)
            inputs.positions[symbol] = actual - book
            lines.append(f"{symbol}: 账面 {book:,} -> 实际 {actual:,} ({actual - book:+,})")

        inputs.positions = {s: d for s, d in inputs.positions.items() if d}
        inputs.note = "；".join(x for x in (inputs.note, f"持仓修正：{reason.strip()}") if x)
        ledger.write_inputs(name, key, inputs)

        return {"status": "ok", "date": key, "adjustments": lines}
    except Exception as e:
        return {"error": str(e)}


@router.post("/{name}/reconcile")
async def reconcile_account(name: str, body: dict):
    """对账：把账面的现金和持仓与券商实际逐项比较。只比较，不修改账面。

    Body: {cash, positions: [{"symbol": "510300.SH", "quantity": 9900}]}
    """
    try:
        from quant.data.symbols import Symbol
        from quant.execution import fills as fills_module
        from quant.execution.ticket import load_risk
        from quant.paper import ledger

        broker_cash = float(body.get("cash", 0))
        positions_list = body.get("positions", [])

        actual: dict[str, int] = {}
        for item in positions_list:
            symbol_str = item.get("symbol", "")
            quantity = int(item.get("quantity", 0))
            try:
                actual[str(Symbol.parse(symbol_str))] = quantity
            except ValueError:
                return {"error": f"持仓格式有误: {symbol_str!r}"}

        account = ledger.load_account(name)
        rows = fills_module.compare_positions(account, broker_cash, actual, load_risk().cash_tolerance)

        return {
            "status": "ok",
            "last_day": account.last_day,
            "rows": rows,
            "all_ok": all(row["ok"] for row in rows),
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/{name}/risk")
async def risk_report(name: str):
    """当前持仓的风险报告：波动、VaR/ES、集中度、相关性、回撤规则状态。"""
    try:
        from quant.paper import daily, ledger
        from quant.risk import metrics as risk_metrics

        config = ledger.load_config(name)
        entries = ledger.read_journal(name)
        if not entries:
            return {"error": "账户还没有处理过任何交易日"}

        last = entries[-1]
        day = pd.Timestamp(last["date"])
        market = daily.load_market(name, day)
        snap = risk_metrics.snapshot(
            last["record"]["positions"],
            last["record"]["equity"],
            last["record"]["nav"],
            last["state"].get("risk_state"),
            market,
            config.build_universe(),
            day,
            config.build_overlay(),
        )
        return {"status": "ok", "date": last["date"], "snapshot": snap}
    except Exception as e:
        return {"error": str(e)}


@router.get("/{name}/execution-stats")
async def execution_stats(name: str):
    """汇总历史成交的质量：成交率、相对开盘价的滑点、费率，并与成本假设对照。"""
    try:
        from quant.execution import fills as fills_module
        from quant.paper import ledger

        entries = ledger.read_journal(name)
        costs = ledger.load_config(name).build_costs()
        frames = []
        new_orders = 0
        for previous, entry in zip(entries, entries[1:], strict=False):
            orders = previous["state"]["pending"]
            new_orders += sum(o["quantity"] for o in orders if o["created"] == previous["date"])
            if orders or entry["record"]["fills"]:
                frame = fills_module.execution_quality(entry["record"]["fills"], orders, costs)
                frame.insert(0, "date", entry["date"])
                frames.append(frame)

        if not frames:
            return {"status": "ok", "message": "还没有任何成交", "stats": {}}

        import pandas as pd
        table = pd.concat(frames, ignore_index=True)
        done = table[table["filled"] > 0]
        stats: dict = {
            "total_entries": len(table),
            "filled_entries": len(done),
        }
        if new_orders:
            stats["fill_rate"] = float(table["filled"].sum() / new_orders)
        if "slippage_vs_open" in done and done["slippage_vs_open"].notna().any():
            stats["avg_slippage_vs_open"] = float(done["slippage_vs_open"].mean())
            stats["cost_slippage_rate"] = costs.slippage_rate
            stats["avg_fee_rate"] = float(done["fee_rate"].mean())

        # Convert DataFrame rows to list of dicts for JSON serialization
        stats["details"] = table.fillna("").to_dict(orient="records")

        return {"status": "ok", "stats": stats}
    except Exception as e:
        return {"error": str(e)}


@router.post("/{name}/cash-flow")
async def cash_flow(name: str, body: dict):
    """登记资金进出或现金修正。

    Body: {deposit?, adjust?, note?, date?}
    """
    try:
        from quant.paper import ledger

        deposit = float(body.get("deposit", 0))
        adjust = float(body.get("adjust", 0))
        note = body.get("note", "")
        day_text = body.get("date")

        if not deposit and not adjust:
            return {"error": "deposit 和 adjust 至少写一个"}

        from quant.ops.commands_data import parse_day

        day = parse_day(day_text) or date.today()
        key = f"{day:%Y-%m-%d}"

        inputs = ledger.read_inputs(name, key)
        inputs.deposit = inputs.deposit + deposit
        inputs.adjustment = inputs.adjustment + adjust
        inputs.note = "；".join(x for x in (inputs.note, note) if x)

        account = ledger.load_account(name)
        cash = account.cash
        if cash + inputs.deposit < 0:
            return {
                "error": f"账面现金只有 {cash:,.2f}，不够转出 {-inputs.deposit:,.2f}"
            }
        if cash + inputs.deposit + inputs.adjustment < 0:
            return {
                "error": f"现金修正 {inputs.adjustment:+,.2f} 之后账面现金为负，登记的数有误"
            }

        ledger.write_inputs(name, key, inputs)
        return {
            "status": "ok",
            "date": key,
            "deposit": inputs.deposit,
            "adjustment": inputs.adjustment,
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/{name}/fills-none")
async def fills_none(name: str, body: dict):
    """确认某个交易日没有任何成交。

    Body: {date?}
    """
    try:
        from quant.paper import ledger

        day_text = body.get("date")
        from quant.ops.commands_data import parse_day

        day = parse_day(day_text) or date.today()
        key = f"{day:%Y-%m-%d}"

        # 简化版：直接读取 inputs，清空 fills 后写回
        inputs = ledger.read_inputs(name, key)
        inputs.fills = []
        ledger.write_inputs(name, key, inputs)

        return {"status": "ok", "date": key, "message": "已确认没有成交。未成交的委托会顺延。"}
    except Exception as e:
        return {"error": str(e)}


def _get_account_state(name: str) -> dict:
    """读取账户最新状态。"""
    try:
        account_dir = qpaths.accounts_dir() / name
        journal = account_dir / "journal.jsonl"
        if not journal.exists():
            return {}

        # 读取最后一行
        lines = journal.read_text(encoding="utf-8").strip().splitlines()
        if not lines:
            return {}

        last = json.loads(lines[-1])
        state = last.get("state", {})
        record = last.get("record", {})

        # 构建持仓明细
        positions_detail = []
        state_positions = state.get("positions", {})
        if state_positions:
            for symbol, pos_data in state_positions.items():
                positions_detail.append({
                    "symbol": symbol,
                    "shares": pos_data.get("shares", 0),
                    "cost": pos_data.get("cost", 0),
                })

        return {
            "last_day": state.get("last_day") or record.get("date"),
            "cash": state.get("cash") or record.get("cash"),
            "equity": record.get("equity"),
            "nav": record.get("nav"),
            "positions_count": len(state_positions or record.get("positions", {})),
            "positions": positions_detail,
        }
    except Exception:
        return {}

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
        from quant.market import MarketData
        from quant.paper.daily import daily_step
        from quant.paper.ledger import load_account

        account, ledger = load_account(name)
        market = MarketData.load(ledger.config.build_universe())

        target_date = date_str or str(date.today())
        asof = pd.Timestamp(target_date).date()

        result = daily_step(ledger, market, asof)

        return {
            "status": "ok",
            "date": target_date,
            "nav": result.get("nav"),
            "equity": result.get("equity"),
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
        return {
            "last_day": state.get("last_day"),
            "cash": state.get("cash"),
            "equity": state.get("equity"),
            "nav": state.get("nav"),
            "positions_count": len(state.get("positions", {})),
        }
    except Exception:
        return {}

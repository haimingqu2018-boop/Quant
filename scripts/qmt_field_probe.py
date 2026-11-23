#!/usr/bin/env python
"""QMT / xtquant 真机字段探测脚本（第 7 轮 §实测清单的配套工具）。

**这台开发机上没有 QMT 终端，本脚本从未在这里跑过。**
它只在装有 MiniQMT 客户端、`pip install xtquant` 成功的机器上有意义。
配套说明与逐项判定标准见 `review/R7_field_checklist.md`；本脚本只负责把原始返回值
如实落进一个 JSON 文件，不做任何"猜测式"归一化——归一化是适配器的职责，
探测器必须保留柜台给的原样，否则测不出差异。

设计要点：

1. **只依赖标准库 + xtquant**，不 import 本项目任何模块——这样在只装了客户端的
   机器上也能跑，不会因为项目环境（uv / pandas）缺失而失败。
2. **默认只读**：connect → subscribe → 四查（asset / positions / orders / trades）→
   听回调若干秒。不下单、不撤单。
3. 下单、撤单、市价、超长 remark、回调里同步查询这几项**必须显式加参数**才执行，
   而且下单/撤单额外要求环境变量 `QMT_PROBE_ALLOW_ORDER=I_ACCEPT_REAL_MONEY`。
4. 任何官方接口调用都用 `guarded()` 包一层，把「返回值 / 抛出的异常 / 耗时」三者
   全部记录下来。文档里没写清语义的点（`None` 是空还是失败、同步调用会不会永久阻塞），
   只有把这三者对齐才知道答案。

用法（在 QMT 机器上，cmd 或 PowerShell）：

    python scripts/qmt_field_probe.py --account 资金账号 --path "D:/迅投QMT/data/userdata_mini" ^
        --out probe_read.json --wait 20

    # 盘中真机报单流程（会真下单！先决条件见 checklist 第 0 节）
    set QMT_PROBE_ALLOW_ORDER=I_ACCEPT_REAL_MONEY
    python scripts/qmt_field_probe.py --account ... --path ... --out probe_order.json ^
        --place-order 510300.SH 3.001 100 --cancel-after 5 --wait 30

结果请把 JSON 文件整个发回来（或至少把 `summary` 与相关条目发回来），
不要只发结论——字段名和原值本身就是要核对的东西。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

ORDER_GATE = "I_ACCEPT_REAL_MONEY"

# 想核对的常量名。值不在本机写死，全部从真机的 xtconstant 读出来再比对（清单第 1、7 项）。
WANTED_CONSTANTS = [
    "STOCK_BUY",
    "STOCK_SELL",
    "FIX_PRICE",
    "LATEST_PRICE",
    "MARKET_BEST_FIVE",
    "MARKET_MY_FIVE_1",
    "MARKET_OPPONENT_best_5",
    "MARKET_BEST_FIVE_OPPONENT",
    "ORDER_UNREPORTED",
    "ORDER_WAIT_REPORTING",
    "ORDER_REPORTED",
    "ORDER_REPORTED_CANCEL",
    "ORDER_PARTSUCC_CANCEL",
    "ORDER_PART_CANCEL",
    "ORDER_CANCELED",
    "ORDER_PART_SUCC",
    "ORDER_SUCCEEDED",
    "ORDER_JUNK",
    "ORDER_UNKNOWN",
]

FIELDS_OF_INTEREST = [
    "order_id",
    "order_sysid",
    "order_status",
    "order_volume",
    "traded_volume",
    "traded_price",
    "traded_amount",
    "order_time",
    "price",
    "stock_code",
    "order_remark",
    "strategy_name",
    "direction",
    "offset_flag",
    "account_id",
    "account_type",
    "commission",
    "trade_id",
    "trade_time",
    "sequence_no",
]


def now_stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"


def jsonable(value):
    """尽量转成 JSON 能写的形态；转不了就留 repr，绝不静默丢字段。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    return {"__repr__": repr(value), "__type__": type(value).__name__}


def dump_object(obj) -> dict:
    """公开属性逐个原样记下；下划线开头的跳过，但 property 抛异常也要留痕。"""
    if obj is None:
        return {"__type__": "NoneType", "__note__": "接口返回 None"}
    if isinstance(obj, (str, int, float, bool)):
        return {"__scalar__": obj, "__type__": type(obj).__name__}
    out: dict = {"__type__": type(obj).__name__}
    if isinstance(obj, (list, tuple)):
        out["__len__"] = len(obj)
        out["__items__"] = [dump_object(item) for item in obj]
        return out
    names = []
    try:
        names = sorted(dir(obj))
    except Exception as exc:  # noqa: BLE001
        out["__dir_error__"] = repr(exc)
        return out
    public = [n for n in names if not n.startswith("_")]
    out["__dir_public__"] = public
    for name in public:
        try:
            value = getattr(obj, name)
        except Exception as exc:  # noqa: BLE001
            out[name] = {"__get_error__": repr(exc)}
            continue
        if callable(value):
            continue
        out[name] = jsonable(value)
    try:
        out["__vars__"] = jsonable(vars(obj))
    except Exception as exc:  # noqa: BLE001
        out["__vars_error__"] = repr(exc)
    return out


class Log:
    """所有观测结果：一条一个 dict，最后整份写进 JSON。"""

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.summary: list[str] = []
        self._lock = threading.Lock()

    def add(self, tag: str, **fields) -> dict:
        row = {"tag": tag, "wall": now_stamp(), "mono": round(time.monotonic(), 4)}
        row.update({k: jsonable(v) for k, v in fields.items()})
        with self._lock:
            self.records.append(row)
        return row

    def say(self, text: str) -> None:
        self.summary.append(text)
        print(f"[probe] {text}", flush=True)

    def write(self, path: Path, meta: dict) -> None:
        payload = {
            "meta": meta,
            "summary": self.summary,
            "records": self.records,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=repr), encoding="utf-8"
        )
        print(f"[probe] 结果已写入 {path}（{len(self.records)} 条记录）", flush=True)


def guarded(log: Log, tag: str, fn, *, timeout: float | None = None, **args):
    """调用官方接口，记录返回值 / 异常 / 耗时三件事。

    timeout 给了就在子线程里等（清单第 12 项：同步调用会不会永久阻塞只能这样测）。
    注意：超时只是**不再等**，子线程里的调用仍可能一直挂着——这件事本身也要记下来。
    """
    started = time.monotonic()
    try:
        if timeout is None:
            result = fn(**args) if args else fn()
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(fn, **args) if args else pool.submit(fn)
                result = future.result(timeout=timeout)
    except FutureTimeout:
        elapsed = time.monotonic() - started
        log.add(tag, blocked_over_timeout=True, timeout=timeout, elapsed_sec=round(elapsed, 3))
        log.say(f"{tag}: 超过 {timeout} 秒仍未返回 —— 判定为「会阻塞」")
        return None, False
    except BaseException as exc:  # noqa: BLE001 - 探测就是要抓住一切异常原样记下
        elapsed = time.monotonic() - started
        log.add(
            tag,
            raised={"type": type(exc).__name__, "repr": repr(exc)},
            elapsed_sec=round(elapsed, 3),
        )
        log.say(f"{tag}: 抛出 {type(exc).__name__}: {exc}")
        return None, False
    elapsed = time.monotonic() - started
    log.add(tag, return_value=dump_object(result), elapsed_sec=round(elapsed, 3))
    if result is None:
        log.say(f"{tag}: 返回 None（U1 §2.1：空与失败分不开，见清单第 10 项）")
    return result, True


def record_constants(log: Log) -> None:
    """清单第 1、7 项：常量真值 + 市价类型是否可用（可用性要下单才知道，这里先记值）。"""
    try:
        from xtquant import xtconstant  # type: ignore
    except Exception as exc:  # noqa: BLE001
        log.say(f"xtconstant 导入失败：{exc!r} —— 清单第 1 项无法核对，先检查 pip install xtquant")
        return
    row = {}
    for name in WANTED_CONSTANTS:
        row[name] = getattr(xtconstant, name, "<缺名>")
    unknown = [n for n in dir(xtconstant) if n.startswith("MARKET_")]
    row["__all_market_names__"] = unknown
    log.add("xtconstant", values=row)
    log.say(f"xtconstant 常量已记录（市价类型相关名：{', '.join(unknown) or '无'}）")


class Bridge:
    """回调桥：只 append 到内存并打时间戳，绝不在里面调查询（除非 --probe-callback-query）。"""

    def __init__(self, log: Log, trader=None, account=None, probe_query: bool = False) -> None:
        self.log = log
        self.trader = trader
        self.account = account
        self.probe_query = probe_query
        self.counts = {}

    def _record(self, name: str, obj) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1
        row = self.log.add(f"callback:{name}", payload=dump_object(obj), seq=self.counts[name])
        if (
            self.probe_query
            and name in {"on_stock_order", "on_stock_trade"}
            and self.trader is not None
        ):
            # 清单第 9 项 / 硬约束 3：回调线程里做同步查询会不会卡死。危险动作，只在显式要求时做。
            t0 = time.monotonic()
            try:
                found = self.trader.query_stock_orders(self.account)
                self.log.add(
                    "callback-inside-sync-query",
                    ok=True,
                    count=len(found) if found is not None else None,
                    elapsed_sec=round(time.monotonic() - t0, 3),
                )
            except BaseException as exc:  # noqa: BLE001
                self.log.add(
                    "callback-inside-sync-query",
                    ok=False,
                    raised={"type": type(exc).__name__, "repr": repr(exc)},
                    elapsed_sec=round(time.monotonic() - t0, 3),
                )
        print(f"[push] {row['wall']} {name} #{self.counts[name]}", flush=True)

    def on_connected(self, *a):
        self._record("on_connected", a)

    def on_disconnected(self, *a):
        self._record("on_disconnected", a)

    def on_stock_order(self, order):
        self._record("on_stock_order", order)

    def on_stock_trade(self, trade):
        self._record("on_stock_trade", trade)

    def on_stock_position(self, position):
        self._record("on_stock_position", position)

    def on_order_error(self, err):
        self._record("on_order_error", err)

    def on_cancel_error(self, err):
        self._record("on_cancel_error", err)

    def on_order_stock_async_response(self, resp):
        self._record("on_order_stock_async_response", resp)

    def on_cancel_order_stock_async_response(self, resp):
        self._record("on_cancel_order_stock_async_response", resp)

    def on_account_status(self, status):
        self._record("on_account_status", status)


def read_only_pass(log: Log, trader, account, call_timeout: float) -> None:
    """四查 + 可撤过滤 + 账号状态：不下单也能答的项（清单第 10、11、13 项的一半）。"""
    for tag, fn, args in (
        ("query_stock_asset", trader.query_stock_asset, {"account": account}),
        ("query_stock_positions", trader.query_stock_positions, {"account": account}),
        ("query_stock_orders", trader.query_stock_orders, {"account": account}),
        ("query_stock_trades", trader.query_stock_trades, {"account": account}),
    ):
        guarded(log, tag, fn, timeout=call_timeout, **args)
    # 清单第 11 项：cancelable_only=True 到底包含哪些状态。
    found, ok = guarded(
        log,
        "query_stock_orders(cancelable_only=True)",
        trader.query_stock_orders,
        timeout=call_timeout,
        account=account,
        cancelable_only=True,
    )
    if ok and isinstance(found, list):
        statuses = sorted({getattr(o, "order_status", None) for o in found})
        log.add("cancelable_only_statuses", statuses=statuses)
        log.say(f"cancelable_only=True 返回的状态集合：{statuses}")
    for name in ("query_account_info", "query_account_status"):
        fn = getattr(trader, name, None)
        if fn is None:
            log.add(f"has:{name}", exists=False)
            continue
        guarded(log, name, fn, timeout=call_timeout)


def order_pass(log: Log, trader, account, args, call_timeout: float) -> None:
    """报单 → 追状态推送 → 撤单 → 复查字段：清单第 2/3/4/5/6/7/8/9/12/17 项的主战场。"""
    symbol, price, volume = args.place_order
    from xtquant import xtconstant  # type: ignore

    buy = getattr(xtconstant, "STOCK_BUY", 23)
    price_type = getattr(xtconstant, "FIX_PRICE", 11)
    if args.market_price_type:
        price_type = getattr(xtconstant, args.market_price_type, args.market_price_type)
    remark = args.remark if args.remark is not None else f"P{int(time.time()) % 100000:05d}"
    strategy = args.strategy_name or "quant"

    log.say(
        f"即将下真实委托：{symbol} 买 {volume} 股 @ 类型 {price_type} 价 {price} "
        f"remark={remark!r}（{len(remark.encode('utf-8'))} 字节）strategy={strategy!r}"
    )
    row = guarded(
        log,
        "order_stock",
        trader.order_stock,
        timeout=call_timeout,
        account=account,
        stock_code=symbol,
        order_type=buy,
        order_volume=int(volume),
        price_type=price_type,
        price=float(price),
        strategy_name=strategy,
        order_remark=remark,
    )
    order_id, _ = row
    log.add("order_stock_call", order_id=order_id, remark=remark, price_type=price_type)

    # 反查 remark → 订单（清单第 8/17 项：remark 超长会被截断还是拒单，这里能看出来）
    time.sleep(max(1.0, args.cancel_after or 1.0))
    found, _ = guarded(
        log,
        "query_stock_orders:after_submit",
        trader.query_stock_orders,
        timeout=call_timeout,
        account=account,
    )
    hit = None
    if isinstance(found, list):
        for o in found:
            if getattr(o, "order_remark", None) == remark:
                hit = o
                break
    log.add("remark_lookup", remark=remark, found=hit is not None, record=dump_object(hit))
    if hit is not None:
        log.say(
            f"remark 反查命中：order_id={getattr(hit, 'order_id', None)} "
            f"status={getattr(hit, 'order_status', None)} "
            f"已成={getattr(hit, 'traded_volume', None)}"
        )
        guarded(
            log,
            "query_stock_order(单查)",
            trader.query_stock_order,
            timeout=call_timeout,
            account=account,
            order_id=getattr(hit, "order_id", None),
        )

    if args.cancel_after is not None and hit is not None:
        rc, _ = guarded(
            log,
            "cancel_order_stock",
            trader.cancel_order_stock,
            timeout=call_timeout,
            account=account,
            order_id=getattr(hit, "order_id", None),
        )
        log.add("cancel_rc", rc=rc)
        time.sleep(2.0)
        guarded(
            log,
            "query_stock_orders:after_cancel",
            trader.query_stock_orders,
            timeout=call_timeout,
            account=account,
        )

    # 清单第 12 项的另一半：async 报单 + 本地超时
    if args.also_async:
        guarded(
            log,
            "order_stock_async",
            trader.order_stock_async,
            timeout=call_timeout,
            account=account,
            stock_code=args.place_order[0],
            order_type=buy,
            order_volume=100,
            price_type=price_type,
            price=float(args.place_order[1]),
            strategy_name=strategy,
            order_remark=f"A{int(time.time()) % 100000:05d}",
        )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="QMT 真机字段探测（默认只读）")
    parser.add_argument("--account", required=True, help="资金账号")
    parser.add_argument("--path", required=True, help="userdata_mini 完整路径")
    parser.add_argument("--session-id", type=int, default=0, help="会话 ID，缺省用当前时间戳")
    parser.add_argument("--out", default="", help="结果 JSON 路径，缺省 qmt_probe_<时间>.json")
    parser.add_argument("--wait", type=float, default=15.0, help="监听回调的秒数")
    parser.add_argument(
        "--call-timeout", type=float, default=10.0, help="单个接口调用的等待上限（清单第 12 项）"
    )
    parser.add_argument(
        "--probe-callback-query",
        action="store_true",
        help="在回调线程里做一次同步查询（U1 §1.1 说会卡死；可能要把进程 Ctrl+C 掉）",
    )
    parser.add_argument(
        "--place-order",
        nargs=3,
        metavar=("SYMBOL", "PRICE", "VOLUME"),
        help="真实下单：代码 价格 数量（需 QMT_PROBE_ALLOW_ORDER 环境变量）",
    )
    parser.add_argument(
        "--cancel-after", type=float, default=None, help="下单后等这么多秒撤单；不给则不撤"
    )
    parser.add_argument(
        "--market-price-type",
        default="",
        help="用 xtconstant 里的市价类型名（如 MARKET_BEST_FIVE）替代限价（清单第 7 项）",
    )
    parser.add_argument(
        "--remark",
        default=None,
        help="自定义 order_remark；给超长或中文串以测截断行为（清单第 8、17 项）",
    )
    parser.add_argument(
        "--strategy-name", default="", help="自定义 strategy_name（清单第 8 项后半）"
    )
    parser.add_argument(
        "--also-async", action="store_true", help="再走一遍 order_stock_async（清单第 12 项）"
    )
    args = parser.parse_args(argv)

    if args.place_order and os.environ.get("QMT_PROBE_ALLOW_ORDER", "") != ORDER_GATE:
        print(
            f"[probe] 拒绝下单：需要环境变量 QMT_PROBE_ALLOW_ORDER={ORDER_GATE}。",
            flush=True,
        )
        return 2

    session_id = args.session_id or int(time.time())
    out = Path(args.out or f"qmt_probe_{time.strftime('%Y%m%d_%H%M%S')}.json")
    log = Log()
    meta = {
        "python": sys.version,
        "platform": sys.platform,
        "cwd": str(Path.cwd()),
        "account": args.account,
        "path": args.path,
        "session_id": session_id,
        "argv": sys.argv[1:],
        "started": now_stamp(),
        "xtquant_version": "",
        "logged_at_first": os.environ.get("QMT_PROBE_ALLOW_ORDER", "") == ORDER_GATE,
    }
    try:
        import xtquant  # type: ignore

        meta["xtquant_version"] = getattr(xtquant, "__version__", "<无 __version__>")
        meta["xtquant_file"] = getattr(xtquant, "__file__", "")
    except Exception as exc:  # noqa: BLE001
        meta["xtquant_import_error"] = repr(exc)

    record_constants(log)

    from xtquant.xttrader import XtQuantTrader  # type: ignore

    log.add("ctor", path=args.path, session_id=session_id)
    trader = XtQuantTrader(args.path, session_id)
    bridge = Bridge(log, trader, None, probe_query=args.probe_callback_query)
    guarded(log, "register_callback", trader.register_callback, callback=bridge)
    guarded(log, "start", trader.start)
    conn, _ = guarded(log, "connect", trader.connect, timeout=args.call_timeout)
    if conn != 0:
        log.say(f"connect 返回 {conn!r}（期望 0）——先勾极简模式、核对 path（U1 §5.1）")
    try:
        from xtquant.xttype import StockAccount  # type: ignore

        account = StockAccount(args.account)
    except Exception as exc:  # noqa: BLE001
        log.add("StockAccount", raised=repr(exc))
        log.write(out, meta)
        return 1
    bridge.account = account
    guarded(log, "subscribe", trader.subscribe, account=account)

    read_only_pass(log, trader, account, args.call_timeout)

    if args.place_order:
        order_pass(log, trader, account, args, args.call_timeout)
        read_only_pass(log, trader, account, args.call_timeout)

    log.say(f"监听回调 {args.wait} 秒……")
    waited = 0.0
    while waited < args.wait:
        time.sleep(0.5)
        waited += 0.5
    log.add("callback_counts", counts=bridge.counts)
    guarded(log, "stop", trader.stop)

    meta["finished"] = now_stamp()
    log.write(out, meta)
    print("\n".join(f"  - {s}" for s in log.summary))
    print(f"[probe] 把 {out} 整个文件发回来即可（清单第 0.4 节）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

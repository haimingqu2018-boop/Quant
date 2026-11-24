"""仿 xtquant.xttrader 接口，供 R7 契约测试注入。

**只用来跑测试**，永远不要在生产里 import 它。真 xtquant 装在 QMT 终端的 Python 环境里；
这个模块按 U1_broker_api_facts.md §1–§4 一手记录到方法签名与字段名，撮合行为可控，
方便断言适配器的调用顺序、幂等、状态映射、只读模式。

假柜台的第一原则是**按文档口径演，不按适配器的方便演**。第二版返工（评审 P2-13）
把三处"太配合"的地方改掉了：

1. `connect()` 失败返 `-1`——文档只承诺"失败返回非 0"（U1 §1.1），所以具体数值
   适配器不许依赖，测试里也专门用不同非 0 值各演一遍；
2. `cancel_order_stock` 返回 0 只表示**撤单指令发出去了**，委托状态先变 51（已报待撤），
   真正到 54（已撤）是后面一步推送的事（U1 §1.3 的措辞）。原来这里直接写终态，
   等于替适配器跳过了"撤单在途"这段最容易出错的窗口；
3. 成交表 `query_stock_trades` 会真的返回逐笔记录（原来恒返空列表），
   这样 `QmtChannel._cross_check_trades` 那条"委托表与成交表对不上"的分支才是被测到的。

字段可按版本抽掉（`drop_fields`），用来演 U1 §2.2 说的"不同版本字段增删"。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

# 与 xtconstant 对齐的状态码（U1 §3.1 一手，权威值 48..57 + 255）
STATUS_UNREPORTED = 48  # 未报
STATUS_WAIT_REPORTING = 49  # 待报
STATUS_REPORTED = 50  # 已报
STATUS_REPORTED_CANCEL = 51  # 已报待撤
STATUS_PARTSUCC_CANCEL = 52  # 部成待撤
STATUS_PART_CANCEL = 53  # 部撤（终态）
STATUS_CANCELED = 54  # 已撤（终态）
STATUS_PART_SUCC = 55  # 部成
STATUS_SUCCEEDED = 56  # 已成（终态）
STATUS_JUNK = 57  # 废单（终态）
STATUS_UNKNOWN = 255  # 未知（不能当终态）

# 委托/报价类型常量（U1 §1.2、§4 常量表）
STOCK_BUY = 23
STOCK_SELL = 24
FIX_PRICE = 11

TERMINAL_STATUSES = frozenset({STATUS_PART_CANCEL, STATUS_CANCELED, STATUS_SUCCEEDED, STATUS_JUNK})


@dataclass
class FakeOrder:
    """柜台内部的委托记录（真 xtquant 不会把这层暴露出来，只给 XtOrder）。"""

    order_id: int
    stock_code: str
    order_type: int  # 23=买 24=卖
    order_volume: int
    price_type: int
    price: float
    strategy_name: str
    order_remark: str
    status: int = STATUS_REPORTED
    status_msg: str = ""
    traded_volume: int = 0
    traded_price: float = 0.0
    submitted_at: datetime = field(default_factory=datetime.now)


@dataclass
class FakeTrade:
    """当日成交表的一行（U1 §2.2 XtTrade 字段）。"""

    traded_id: str
    order_id: int
    stock_code: str
    order_type: int
    traded_volume: int
    traded_price: float
    order_remark: str
    strategy_name: str
    traded_amount: float | None = None  # 缺字段的老版本用 None 演
    traded_time: int = 93000  # UNVERIFIED：格式文档没写（§6 清单第 4 项），原样存


class FakeRecord:
    """推送对象的通用载体：只把传进来的字段挂成属性。

    之所以不用固定 dataclass，是为了演"这一版没有 strategy_name"这类真实差异——
    适配器全部走 `_attr(obj, name, default)`，字段缺失时必须走缺省分支而不是崩。
    """

    def __init__(self, **fields) -> None:
        for name, value in fields.items():
            setattr(self, name, value)

    def __repr__(self) -> str:  # 断言失败时能看清是哪个对象
        attrs = ", ".join(f"{k}={v!r}" for k, v in sorted(self.__dict__.items()))
        return f"FakeRecord({attrs})"


class XtQuantTrader:
    """假 trader，行为可通过下面几个开关控制。"""

    def __init__(self, path: str, session_id: int) -> None:
        self.path = path
        self.session_id = session_id
        self.callback = None
        self.connected = False
        self.subscribed_accounts: list[str] = []
        self.orders: dict[int, FakeOrder] = {}
        self.trades: list[FakeTrade] = []
        self.remark_index: dict[str, int] = {}
        self._order_seq = 0
        self._seq = 0
        self._trade_seq = 0
        # 控制开关
        self.fail_connect = False
        self.connect_code = -1  # 文档只说"非 0"，默认给 -1，测试可改成别的非 0 值
        self.fail_subscribe = False
        self.reject_submit = False
        self.fail_query_none = False  # 断线时查询返 None（U1 §2.1 说"None 表示查询失败"）
        self.drop_fields: frozenset[str] = frozenset()  # 演老版本缺字段，如 {"strategy_name"}
        self.order_stock_calls = 0  # 幂等断言用
        self.cancel_calls = 0  # 撤单指令调用次数（闸门拦住时应为 0）
        self.connect_calls = 0  # 断言"不自动重连"
        self.sync_query_in_callback = 0  # 在回调里调同步查询的次数（应为 0）
        self.sync_query_total = 0  # 总的同步查询次数
        self.in_callback = False  # 正在派发推送回调时为 True
        self.last_connect_at: datetime | None = None

    # ---------------------------------------------------------------- 连接七步
    def register_callback(self, callback) -> None:
        self.callback = callback

    def start(self) -> None:
        pass

    def connect(self) -> int:
        """U1 §1.1：成功 0，失败非 0；且"断开后不会重连，需要再次主动调用"。"""
        self.connect_calls += 1
        if self.fail_connect:
            return self.connect_code
        self.connected = True
        self.last_connect_at = datetime.now()
        return 0

    def subscribe(self, account) -> int:
        if self.fail_subscribe:
            return -1
        self.subscribed_accounts.append(account.account_id)
        return 0

    def run_forever(self) -> None:
        pass

    def stop(self) -> None:
        self.connected = False

    # ---------------------------------------------------------------- 报单
    def order_stock(
        self,
        account,
        stock_code: str,
        order_type: int,
        order_volume: int,
        price_type: int,
        price: float,
        strategy_name: str,
        order_remark: str,
    ) -> int:
        """同步报单：成功返 >0 的 order_id，失败返 -1（U1 §1.2）。"""
        self.order_stock_calls += 1
        if self.reject_submit:
            return -1
        return self._make_order(
            stock_code=stock_code,
            order_type=order_type,
            order_volume=order_volume,
            price_type=price_type,
            price=price,
            strategy_name=strategy_name,
            order_remark=order_remark,
        )

    def order_stock_async(
        self,
        account,
        stock_code: str,
        order_type: int,
        order_volume: int,
        price_type: int,
        price: float,
        strategy_name: str,
        order_remark: str,
    ) -> int:
        """异步报单：返请求序号 seq（>0 成功，-1 失败），order_id 稍后由主推给出（U1 §1.2）。

        源码里的顺序保证是"先 async_response 后 order_error"，这里照演。
        """
        self.order_stock_calls += 1
        self._seq += 1
        seq = self._seq
        if self.reject_submit:
            return -1
        order_id = self._make_order(
            stock_code=stock_code,
            order_type=order_type,
            order_volume=order_volume,
            price_type=price_type,
            price=price,
            strategy_name=strategy_name,
            order_remark=order_remark,
            push=False,
        )
        if self.callback is not None:
            self._dispatch(
                self.callback.on_order_stock_async_response,
                FakeRecord(
                    account_type=2,
                    account_id="fake",
                    order_id=order_id,
                    strategy_name=strategy_name,
                    order_remark=order_remark,
                    seq=seq,
                    error_msg="",
                ),
            )
        return seq

    def _make_order(
        self,
        *,
        stock_code: str,
        order_type: int,
        order_volume: int,
        price_type: int,
        price: float,
        strategy_name: str,
        order_remark: str,
        status: int = STATUS_REPORTED,
        push: bool = True,
    ) -> int:
        self._order_seq += 1
        oid = self._order_seq
        self.orders[oid] = FakeOrder(
            order_id=oid,
            stock_code=stock_code,
            order_type=order_type,
            order_volume=order_volume,
            price_type=price_type,
            price=price,
            strategy_name=strategy_name,
            order_remark=order_remark,
            status=status,
        )
        self.remark_index[order_remark] = oid
        if push and self.callback is not None:
            self._dispatch(self.callback.on_stock_order, self._xt_order(self.orders[oid]))
        return oid

    def add_order(
        self,
        *,
        stock_code: str = "510300.SH",
        order_type: int = STOCK_BUY,
        order_volume: int = 1000,
        price: float = 3.5,
        strategy_name: str = "其它策略",
        order_remark: str = "foreign000000000000000",
        status: int = STATUS_REPORTED,
    ) -> int:
        """测试钩子：塞一张**别人**的单进当日委托表（同 remark 规则碰撞、跨策略接管用）。"""
        return self._make_order(
            stock_code=stock_code,
            order_type=order_type,
            order_volume=order_volume,
            price_type=FIX_PRICE,
            price=price,
            strategy_name=strategy_name,
            order_remark=order_remark,
            status=status,
            push=False,
        )

    # ---------------------------------------------------------------- 撤单
    def cancel_order_stock(self, account, order_id: int) -> int:
        """U1 §1.3：0 只表示"成功发出撤单指令"，撤成没撤成看后续状态推送。

        所以这里把状态推到 51（已报待撤）/52（部成待撤），**不**直接写 54。
        终态由测试用 `set_order_state` 补，或在 `cancel_result="canceled"` 时立即补。
        """
        self.cancel_calls += 1
        order = self.orders.get(order_id)
        if order is None or order.status in TERMINAL_STATUSES:
            return -1
        order.status = STATUS_PARTSUCC_CANCEL if order.traded_volume else STATUS_REPORTED_CANCEL
        if self.callback is not None:
            self._dispatch(self.callback.on_stock_order, self._xt_order(order))
        return 0

    # ---------------------------------------------------------------- 查询
    def query_stock_asset(self, account):
        return FakeRecord(
            account_type=2,
            account_id=account.account_id,
            cash=100000.0,
            frozen_cash=0.0,
            market_value=100000.0,
            total_asset=200000.0,
        )

    def query_stock_positions(self, account):
        return []

    def query_stock_orders(self, account, cancelable_only: bool = False) -> list | None:
        self._count_sync_query()
        if self.fail_query_none:
            return None
        orders = [self._xt_order(o) for o in self.orders.values()]
        if cancelable_only:
            # UNVERIFIED：文档没写这个参数具体包含哪些状态（U1 §3.1 推断 49/50/55）
            orders = [o for o in orders if getattr(o, "order_status", 0) in (49, 50, 51, 52, 55)]
        return orders

    def query_stock_trades(self, account) -> list | None:
        self._count_sync_query()
        if self.fail_query_none:
            return None
        return [self._xt_trade(t) for t in self.trades]

    def _count_sync_query(self) -> None:
        self.sync_query_total += 1
        if self.in_callback:
            self.sync_query_in_callback += 1

    # ---------------------------------------------------------------- 测试钩子
    def fill(
        self,
        order_id: int,
        volume: int,
        price: float,
        *,
        amount: float | None = None,
        settle: bool = True,
    ) -> FakeTrade:
        """成交一笔：写成交表 + 更新委托汇总字段 + 推 on_stock_trade / on_stock_order。

        `settle=False` 用来演"成交表有记录、委托表汇总字段还停在 0"这种滞后（§6 清单第 6 项）。
        """
        order = self.orders[order_id]
        traded_amount = order.price * volume if amount is None else amount
        trade = FakeTrade(
            traded_id=f"T{self._order_seq:06d}-{len(self.trades) + 1:03d}",
            order_id=order_id,
            stock_code=order.stock_code,
            order_type=order.order_type,
            traded_volume=volume,
            traded_price=price,
            order_remark=order.order_remark,
            strategy_name=order.strategy_name,
            traded_amount=traded_amount,
        )
        self.trades.append(trade)
        if settle:
            previous = order.traded_volume
            order.traded_volume = previous + volume
            if order.traded_price:
                order.traded_price = (
                    previous * order.traded_price + volume * price
                ) / order.traded_volume
            else:
                order.traded_price = price
            if order.traded_volume >= order.order_volume:
                order.status = STATUS_SUCCEEDED
            elif order.status in (STATUS_PARTSUCC_CANCEL,):
                order.status = STATUS_PART_CANCEL
            else:
                order.status = STATUS_PART_SUCC
        if self.callback is not None:
            self._dispatch(self.callback.on_stock_trade, self._xt_trade(trade))
            self._dispatch(self.callback.on_stock_order, self._xt_order(order))
        return trade

    def set_order_state(
        self,
        order_id: int,
        status: int,
        traded_volume: int | None = None,
        traded_price: float | None = None,
        status_msg: str = "",
    ) -> None:
        """手动改委托状态并推送——演 51→54、部成→部撤这类柜台自己的状态迁移。"""
        order = self.orders[order_id]
        order.status = status
        if traded_volume is not None:
            order.traded_volume = traded_volume
        if traded_price is not None:
            order.traded_price = traded_price
        order.status_msg = status_msg
        if self.callback is not None:
            self._dispatch(self.callback.on_stock_order, self._xt_order(order))

    def push_trade(self, index: int = -1) -> None:
        """把成交表里的某一笔**再推一遍**——真柜台会重发（网络重传、断线补发）。

        `fill()` 一次只推一遍，演不出"同一笔成交推两次"这种最常见的重复；适配器如果靠
        推送计数累加成交量，重复推送就会把成交翻倍。第 9 轮 §6 用这个钩子钉住它。
        """
        trade = self.trades[index]
        if self.callback is not None:
            self._dispatch(self.callback.on_stock_trade, self._xt_trade(trade))

    def push_order_snapshot(
        self,
        order_id: int,
        *,
        status: int | None = None,
        traded_volume: int | None = None,
        traded_price: float | None = None,
    ) -> None:
        """按指定状态推一条委托快照，但**不改**柜台自己的表。

        演的是"推送比查询旧"（U1 §1.4：所有推送排在一个单线程池里，顺序并不保证比同步查询新）。
        柜台表是权威，这条只是观测；适配器要是拿推送当权威，状态就会倒退。
        """
        order = self.orders[order_id]
        record = self._xt_order(order)
        if status is not None:
            record.order_status = status
        if traded_volume is not None:
            record.traded_volume = traded_volume
        if traded_price is not None:
            record.traded_price = traded_price
        if self.callback is not None:
            self._dispatch(self.callback.on_stock_order, record)

    def push_order_error(
        self, order_id: int, error_msg: str = "资金不足", error_id: int = 200
    ) -> None:
        """推 on_order_error（废单）。"""
        order = self.orders.get(order_id)
        if self.callback is not None:
            self._dispatch(
                self.callback.on_order_error,
                FakeRecord(
                    account_type=2,
                    account_id="fake",
                    order_id=order_id,
                    error_id=error_id,
                    error_msg=error_msg,
                    strategy_name=order.strategy_name if order else "",
                    order_remark=order.order_remark if order else "",
                ),
            )

    def push_cancel_error(self, order_id: int, error_msg: str = "已成交不可撤") -> None:
        """推 on_cancel_error（撤单失败）。"""
        order = self.orders.get(order_id)
        if self.callback is not None:
            self._dispatch(
                self.callback.on_cancel_error,
                FakeRecord(
                    account_type=2,
                    account_id="fake",
                    order_id=order_id,
                    market=0,
                    order_sysid="",
                    error_id=300,
                    error_msg=error_msg,
                    order_remark=order.order_remark if order else "",
                ),
            )

    def push_disconnected(self) -> None:
        """推 on_disconnected，并把连接旗标落下来（U1 硬约束：不自动重连）。"""
        self.connected = False
        if self.callback is not None:
            self._dispatch(self.callback.on_disconnected)

    def push_account_status(self, status: int = 0) -> None:
        if self.callback is not None:
            self._dispatch(
                self.callback.on_account_status,
                FakeRecord(account_type=2, account_id="fake", status=status),
            )

    def push_position(self, stock_code: str = "510300.SH", volume: int = 1000) -> None:
        if self.callback is not None:
            self._dispatch(
                self.callback.on_stock_position,
                FakeRecord(
                    account_type=2,
                    account_id="fake",
                    stock_code=stock_code,
                    volume=volume,
                    can_use_volume=0,
                    avg_price=3.5,
                ),
            )

    def _dispatch(self, fn, *args) -> None:
        prev = self.in_callback
        self.in_callback = True
        try:
            fn(*args)
        finally:
            self.in_callback = prev

    # ---------------------------------------------------------------- 字段装配
    def _xt_order(self, o: FakeOrder) -> FakeRecord:
        """仿 xttype.XtOrder，字段名对齐 U1 §2.2。"""
        fields = {
            "account_type": 2,
            "account_id": "fake",
            "stock_code": o.stock_code,
            "order_id": o.order_id,
            "order_sysid": "",
            "order_time": int(o.submitted_at.strftime("%H%M%S")),
            "order_type": o.order_type,
            "order_volume": o.order_volume,
            "price_type": o.price_type,
            "price": o.price,
            "traded_volume": o.traded_volume,
            "traded_price": o.traded_price,
            "order_status": o.status,
            "status_msg": o.status_msg,
            "order_remark": o.order_remark,
        }
        if "strategy_name" not in self.drop_fields:
            fields["strategy_name"] = o.strategy_name
        return FakeRecord(**fields)

    def _xt_trade(self, t: FakeTrade) -> FakeRecord:
        """仿 xttype.XtTrade，字段名对齐 U1 §2.2。"""
        fields = {
            "account_type": 2,
            "account_id": "fake",
            "stock_code": t.stock_code,
            "order_type": t.order_type,
            "traded_id": t.traded_id,
            "traded_time": t.traded_time,
            "traded_price": t.traded_price,
            "traded_volume": t.traded_volume,
            "order_id": t.order_id,
            "order_sysid": "",
            "order_remark": t.order_remark,
        }
        if "strategy_name" not in self.drop_fields:
            fields["strategy_name"] = t.strategy_name
        if t.traded_amount is not None and "traded_amount" not in self.drop_fields:
            fields["traded_amount"] = t.traded_amount
        return FakeRecord(**fields)


# 兼容旧名字：测试里偶尔按 dataclass 的写法引用它们
XtOrder = FakeRecord
XtTrade = FakeRecord
XtOrderError = FakeRecord
XtCancelError = FakeRecord


@dataclass
class XtOrderResponse:
    account_id: str
    order_id: int
    order_remark: str
    strategy_name: str
    seq: int


def make_remark(client_order_id: str, prefix: str = "Q") -> str:
    """cid → 24 字节 ASCII remark；只是给测试造样本用的，真实 xtquant 没有这个函数。

    散列与 `quant.live.qmt.make_remark` 保持一致（sha1 前 23 位），
    否则测试里手写的 remark 和适配器算出来的对不上，会误判成"接口不兼容"。

    这里**不做** `errors="ignore"` 静默降级：柜台按 24 个英文字符限制（U1 §2.2/§5.1），
    假接口悄悄丢掉非 ASCII 字符会掩盖真正的长度/编码问题。
    """
    body = prefix + hashlib.sha1(client_order_id.encode("utf-8")).hexdigest()[:23]
    body.encode("ascii")  # 非 ASCII 直接抛，与适配器的 strict 口径一致
    return body


class XtQuantTraderCallback:
    """仿回调基类（U1 §3.2 全集；官网漏掉的两个也补上，免得适配器只测常见路径）。"""

    def on_connected(self) -> None:
        pass

    def on_disconnected(self) -> None:
        pass

    def on_account_status(self, status) -> None:
        pass

    def on_stock_asset(self, asset) -> None:
        pass

    def on_stock_order(self, order) -> None:
        pass

    def on_stock_trade(self, trade) -> None:
        pass

    def on_stock_position(self, position) -> None:
        pass

    def on_order_error(self, err) -> None:
        pass

    def on_cancel_error(self, err) -> None:
        pass

    def on_order_stock_async_response(self, response) -> None:
        pass

    def on_cancel_order_stock_async_response(self, response) -> None:
        pass


@dataclass(frozen=True)
class StockAccount:
    account_id: str
    account_type: str = "STOCK"


__all__ = [
    "FIX_PRICE",
    "STOCK_BUY",
    "STOCK_SELL",
    "STATUS_CANCELED",
    "STATUS_JUNK",
    "STATUS_PART_CANCEL",
    "STATUS_PARTSUCC_CANCEL",
    "STATUS_PART_SUCC",
    "STATUS_REPORTED",
    "STATUS_REPORTED_CANCEL",
    "STATUS_UNREPORTED",
    "STATUS_UNKNOWN",
    "STATUS_WAIT_REPORTING",
    "StockAccount",
    "XtQuantTrader",
    "XtQuantTraderCallback",
    "make_remark",
]

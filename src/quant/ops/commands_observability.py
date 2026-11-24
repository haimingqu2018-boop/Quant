"""运行与可观测相关的命令：`daily-log`、`alerts`、`pre-market`。

第 8 轮。三个命令的共同点：**全部只读**（`alerts ack` 只往告警文件追加一行确认，不改账面），
可以在盘前随手跑，不会触发撮合、不会出清单、更不会连接任何券商。
"""

from __future__ import annotations

from datetime import date

import typer
from rich.console import Console

console = Console()


def _fail(message: str) -> None:
    console.print(f"[red]{message}[/red]", highlight=False)
    raise typer.Exit(code=1)


def _day(text: str | None) -> date:
    from quant.ops.commands_data import parse_day

    return parse_day(text) or date.today()


def register(app: typer.Typer) -> None:
    @app.command("daily-log")
    def daily_log(
        day: str = typer.Option(None, "--date", help="看哪一天的运行记录，默认最新一次"),
        as_json: bool = typer.Option(False, "--json", help="输出原始 JSON"),
    ) -> None:
        """看每日流程各阶段的结果：正常 / 要处理 / 没做，以及原因。

        数据来自 runs/daily/<时间>.json（一次运行一份）。退出码非 0 的那次运行，
        会把 attention 与 not_run 的阶段排在前面——要看的就是那几步。
        """
        from quant.ops import stages

        target = _day(day) if day else None
        broken: list[str] = []
        runs = stages.runs_for_day(target, on_broken=broken.append) if target else stages.all_runs()
        if not runs and not broken:
            _fail(
                f"还没有任何阶段记录（{target or '任何日期'}）。"
                "升级前跑的流程不留这份记录，跑一次 quant run-daily 就有了"
            )
        if not day and runs:
            runs = runs[-1:]  # 不给日期就只看最新一次
        chosen = []
        for path in runs:
            payload, note = stages.read_run_or_note(path)
            if payload is None:
                broken.append(note)
                continue
            chosen.append((payload, path))
        if not chosen:
            _fail("阶段记录一份都读不出来：" + "；".join(broken)[:400])
        for note in broken:
            # 第 9 轮 §8：一份证据读不出来，不该把其余历史一起变没
            console.print(f"有一份阶段记录读不出来，已跳过：{note}", markup=False, highlight=False)
        payloads = [payload for payload, _ in chosen]
        if as_json:
            import json

            console.print_json(json.dumps(payloads if len(payloads) > 1 else payloads[0]))
            return
        for payload, path in chosen:
            records = payload.get("stages", [])
            if payload.get("exit"):
                records = stages.order_for_display(records)
            head = (
                f"{payload.get('date') or '-'} {payload.get('command')} "
                f"开始 {payload.get('started_at')} 退出码 {payload.get('exit')}｜{path}"
            )
            没记 = stages.unrecorded(payload)
            if 没记:
                # 规格 §4：崩在半路的那次，缺哪几步要写明白，不能让人自己数出来
                head += f"（这次没跑完，退出码没写。缺的阶段记录：{'、'.join(没记)}）"
            console.print(head, markup=False, highlight=False)
            for record in records:
                status = stages.STATUS_TEXT.get(record.get("status"), record.get("status"))
                who = f"[{record.get('account')}] " if record.get("account") else ""
                counts = " ".join(f"{k}={v}" for k, v in (record.get("counts") or {}).items())
                console.print(
                    f"  {who}{record.get('name')} {status}"
                    f"（{record.get('seconds', 0):.2f}s）"
                    + (f" {counts}" if counts else "")
                    + (f"：{record.get('reason')}" if record.get("reason") else ""),
                    markup=False,
                    highlight=False,
                )
        # 读不出来的那一份也是"要人处理"：它说明有一段历史看不见，不能当没事
        raise typer.Exit(code=0 if all(not p.get("exit") for p in payloads) and not broken else 1)

    @app.command("alerts")
    def alerts_command(
        action: str = typer.Argument(None, help="留空是列出；写 ack 就确认一条（后面跟告警 id）"),
        alert_id: str = typer.Argument(None, help="配合 ack 使用：要确认的告警 id"),
        reason: str = typer.Option("", "--reason", help="确认的理由，一起写进留痕"),
        all_states: bool = typer.Option(False, "--all", help="把已确认的也列出来"),
        level: str = typer.Option(None, "--level", help="只看某个级别：info / warn / error"),
        since: str = typer.Option(None, "--since", help="只看这个时间之后的，YYYY-MM-DD"),
        as_json: bool = typer.Option(False, "--json", help="输出原始 JSON"),
    ) -> None:
        """看告警、确认告警。记录在 alerts/alerts.jsonl，只追加不删除。

        默认只看未确认的，按级别和时间排序。同 key 的告警在 24 小时内合并成一条，
        重复次数显示在"几次"里；跨 24 小时或确认过之后再响，另起一条新的。
        """
        from quant.ops import alerts, notify

        if action is not None and action != "ack":
            _fail(f"不认识的操作：{action}（可用：ack，或者不写表示列出）")
        if action == "ack":
            if not alert_id:
                _fail("ack 后面要跟告警 id，例如 quant alerts ack a20261123-1a2b3c4d")
            state, _ = alerts.read_state()
            target = next((row for row in state if row.id == alert_id), None)
            if target is None:
                _fail(f"没有找到 id 为 {alert_id} 的告警（quant alerts --all 看全部）")
            was = target.acked
            done = alerts.ack(alert_id, reason=reason)
            console.print(
                f"{'这条本来就确认过了' if was else '已确认'} {done.id}：{done.title}"
                f"｜确认于 {done.acked_at}" + (f"｜{done.ack_reason}" if done.ack_reason else ""),
                markup=False,
                highlight=False,
            )
            if as_json:
                import json

                console.print_json(json.dumps(done.__dict__))
            return

        rows = alerts.list_alerts(
            unacked_only=not all_states,
            level=level,
            since=_day(since) if since else None,
        )
        _, broken = alerts.read_state()
        if as_json:
            import json

            console.print_json(json.dumps([row.__dict__ for row in rows], default=str))
            return
        if not rows:
            # 摘要说的是"全部未确认"，带筛选条件时别把它塞进来——那会让人以为筛出来的就是这些
            filtered = bool(level or since)
            console.print(
                (
                    "筛选条件下没有告警"
                    if filtered
                    else alerts.summary_text() + ("（--all 可以看已确认的）" if not all_states else "")
                ),
                markup=False,
                highlight=False,
            )  # fmt: skip
        for line in alerts.render(rows, broken):
            console.print(line, markup=False, highlight=False)
        config = notify.load()
        state = "已启用" if config.enabled and config.url else (
            "已启用但没有 webhook 地址" if config.enabled else "未启用，只写本地文件"
        )  # fmt: skip
        console.print(
            f"网络通知：{state}（config/notify.toml，默认关闭；本轮未验证过真实外发）",
            markup=False,
            highlight=False,
        )
        raise typer.Exit(code=1 if any(row.level == "error" for row in rows) else 0)

    @app.command("pre-market")
    def pre_market(
        day: str = typer.Option(None, "--date", help="检查哪一天，默认今天"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON，供脚本判断"),
    ) -> None:
        """盘前检查（只读）。五件事：今天是不是交易日、上一次运行跑完没有、有没有未确认的 error、
        今天该不该有清单、实盘账户有没有待导入的成交。

        退出码 0 = 不需要人处理（含非交易日）；1 = 有需要人处理的事。
        这个命令不联网、不改数据、不出清单、不下单，盘前跑它没有副作用。
        """
        import pandas as pd

        from quant import control
        from quant.data import calendar
        from quant.ops import alerts, stages
        from quant.paper import daily, ledger
        from quant.strategy import schedule

        target = _day(day)
        checks: list[dict] = []
        needs_action = False
        trading = False

        def add(name: str, status: str, message: str) -> None:
            nonlocal needs_action
            checks.append({"check": name, "status": status, "message": message})
            needs_action |= status not in ("ok", "not_run")

        try:
            # 先问日历有没有延伸到这一天：覆盖不到时 is_trading_day 也给 False，
            # 那是"不知道"，把它读成"今天放假"就是把该人看的事悄悄咽下去
            calendar.require_covered(target)
            trading = calendar.is_trading_day(target)
        except calendar.CalendarError as exc:
            add("交易日", "unknown", f"交易日历查不到 {target}：{exc}")
            alerts.raise_alert(
                "error", "pre-market", f"calendar_unknown/{target:%Y-%m-%d}",
                f"交易日历覆盖不到 {target}，盘前检查答不了"[:200],
                body=str(exc)[:400],
            )  # fmt: skip
            # 不知道是不是交易日，就不知道有没有清单和成交要等——按"要人处理"退出，不猜成"没事"
            _finish(checks, needs_action, as_json)
            return
        if not trading:
            # 规格 §4：非交易日直接退出 0，不制造日志噪音。其余三项检查等下一个交易日再看
            _finish(
                [{"check": "交易日", "status": "ok", "message": f"{target} 不是交易日，今天没有要处理的事"}],
                False,
                as_json,
            )  # fmt: skip
            return

        add("交易日", "ok", f"{target} 是交易日")

        # 第 10 轮补的一步：上一次运行有没有跑完。原来盘前四件事一件都不读阶段记录，
        # 于是"账已经记上去了、但日报/告警那几步没跑"这种半程状态只有 `daily-log` 说得出——
        # 而人盘前敲的是 pre-market。判据用退出码：`exit is None` 就是崩在半路（正常退出必写）。
        last_run = stages.latest_run()
        if last_run is None:
            add(
                "上次运行",
                "not_run",
                "还没有任何阶段记录（升级前的运行不留这份记录），跑一次 quant run-daily 就有了",
            )
        else:
            payload, note = stages.read_run_or_note(last_run)
            if payload is None:
                add("上次运行", "attention", f"最近一份阶段记录读不出来：{note}")
            elif payload.get("exit") is None:
                缺 = stages.unrecorded(payload)
                add(
                    "上次运行",
                    "attention",
                    f"{last_run.name} 那次（开始于 {payload.get('started_at')}）没跑完，退出码没写"
                    + (f"。缺的阶段记录：{'、'.join(缺)}" if 缺 else "")
                    + "（跑 quant daily-log 看详情，再跑一次 run-daily 补上）",
                )
            elif payload.get("exit"):
                add(
                    "上次运行",
                    "attention",
                    f"{last_run.name} 那次退出码 {payload.get('exit')}，原因写在 daily-log 与告警里"
                    "（可能和下面的账户/成交那条是同一件事）",
                )
            else:
                add("上次运行", "ok", f"{last_run.name} 那次跑完了，退出码 0")

        unacked = [row for row in alerts.list_alerts() if row.level == "error"]
        if unacked:
            # id 拿去 `quant alerts ack <id>`，key 拿去查是哪一处（重复的告警靠 key 合并）
            add(
                "未确认告警",
                "attention",
                "；".join(f"{row.id} {row.title}（{row.key}）" for row in unacked[:3])[:300],
            )
        else:
            add("未确认告警", "ok", "没有未确认的 error 告警")

        try:
            controls = control.load()
        except control.ControlError as exc:
            add("控制面", "attention", f"control.toml 读不出来：{exc}"[:300])
            _finish(checks, needs_action, as_json)
            return

        names = ledger.list_accounts()
        for name in names:
            try:
                config = ledger.load_config(name)
                entries = ledger.read_journal(name)
                frequency = config.strategy.get("frequency") or "weekly"
                switches = controls.for_account(name)
            except Exception as exc:  # noqa: BLE001 一个账户读不出来只说明它自己
                add(f"账户 {name}", "attention", f"读不出来：{type(exc).__name__}: {exc}"[:200])
                continue
            if not entries:
                add(f"账户 {name}", "ok", "还没有处理过交易日，没有清单和成交可等")
                continue
            last = pd.Timestamp(entries[-1]["date"])
            try:
                # 清单是给"最后一个已处理交易日的下一个交易日"执行的：所以要看的是那一天本身
                # 是不是信号日（与 daily.make_ticket 同一个口径），不是它前一天
                was_signal = schedule.parse(frequency).is_signal_day(last)
                trade_day = calendar.next_trading_day(last.date())
            except calendar.CalendarError as exc:
                add(f"账户 {name} 日程", "attention", f"日历定不了：{exc}"[:200])
                continue
            today_is_execution = trade_day.normalize() == pd.Timestamp(target)
            overdue = trade_day.normalize() < pd.Timestamp(target)
            live = config.mode == ledger.LIVE
            executed = today_is_execution and was_signal
            file = daily.ticket_path(name, f"{trade_day:%Y-%m-%d}")
            # 只有"确实出过清单"的那一天才有成交可等：开关关着就没有委托，
            # 清单没出来说明流程本身要查，这时候再催导入成交是把人往第二条岔路上带
            needs_fills = False
            if executed and not live:
                # 清单是给实盘账户人工执行用的；模拟盘的"执行"发生在记账里，没有清单文件可等
                add(
                    f"账户 {name} 清单",
                    "ok",
                    f"{trade_day:%Y-%m-%d} 是执行日，模拟盘由 run-daily 直接撮合，不需要清单文件",
                )
            elif executed and file.exists():
                add(f"账户 {name} 清单", "ok", f"{trade_day:%Y-%m-%d} 的清单在：{file}")
                needs_fills = True
            elif executed and not switches.execution:
                add(
                    f"账户 {name} 清单",
                    "not_run",
                    "执行开关关着，昨天就不该出清单——今天没有清单是正常的",
                )
            elif executed:
                add(
                    f"账户 {name} 清单",
                    "attention",
                    f"按 {frequency} 的口径今天是执行日，但没有 {file.name}"
                    "（跑 quant run-daily 看为什么没出清单）",
                )
            elif overdue:
                # 执行日已经过去而账户还停在原处：要么是没跑流程，要么是缺成交卡住了。
                # 这一条不写出来，盘前看到的就是"一切正常"，而实际上账已经断了三天
                add(
                    f"账户 {name} 清单",
                    "attention",
                    f"账户停在 {last:%Y-%m-%d}，该执行的一天是 {trade_day:%Y-%m-%d}，"
                    "今天还没跑上去（跑 quant run-daily 看卡在哪一步）",
                )
                needs_fills = switches.execution
            else:
                add(
                    f"账户 {name} 清单",
                    "ok",
                    f"{last:%Y-%m-%d} 按 {frequency} 不是信号日"
                    if not was_signal
                    else f"下一个执行日是 {trade_day:%Y-%m-%d}，今天不用看清单",
                )
            if live and needs_fills:
                # 要成交的那一天是"清单的执行日"，不一定是今天：账户卡住时缺的正是执行日那天的成交
                key = f"{trade_day:%Y-%m-%d}"
                inputs = ledger.read_inputs(name, key)
                if inputs.fills is None:
                    add(
                        f"账户 {name} 成交",
                        "attention",
                        f"{key} 还没有导入成交，也没有确认无成交："
                        "quant fills-import 或 quant fills-none",
                    )
                else:
                    add(
                        f"账户 {name} 成交",
                        "ok",
                        f"{key} 已导入 {len(inputs.fills)} 笔成交"
                        if inputs.fills
                        else f"{key} 已确认没有成交",
                    )

        _finish(checks, needs_action, as_json)


def _finish(checks: list[dict], needs_action: bool, as_json: bool) -> None:
    if as_json:
        import json

        console.print_json(json.dumps({"checks": checks, "needs_action": needs_action}))
    else:
        for check in checks:
            mark = {"ok": "·", "attention": "!", "not_run": "-", "unknown": "?"}[check["status"]]
            console.print(
                f"  {mark} {check['check']}：{check['message']}", markup=False, highlight=False
            )
    raise typer.Exit(code=1 if needs_action else 0)

"""控制面的命令：查看和修改开关。"""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def _parse_flag(text: str) -> bool:
    value = text.strip().lower()
    if value in ("true", "on", "1", "yes", "开"):
        return True
    if value in ("false", "off", "0", "no", "关"):
        return False
    raise typer.BadParameter(f"值只能是 true 或 false：{text!r}")


def _mark(value: bool) -> str:
    return "[green]开[/green]" if value else "[red]关[/red]"


def register(app: typer.Typer) -> None:
    control_app = typer.Typer(no_args_is_help=False, invoke_without_command=True)
    app.add_typer(control_app, name="control", help="控制面：量化开不开、每个环节做不做")

    @control_app.callback()
    def show(ctx: typer.Context) -> None:
        """列出每个开关现在的值和含义，以及对各账户的实际效果。"""
        if ctx.invoked_subcommand is not None:
            return
        from quant import control
        from quant.paper import ledger

        try:
            controls = control.load()
        except control.ControlError as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        path = control.control_path()
        console.print(
            f"配置文件：{path}" + ("" if path.exists() else "（不存在，全部按打开处理）"),
            highlight=False,
        )
        table = Table(title="开关")
        for column in ("开关", "值", "含义"):
            table.add_column(column)
        rows = [("master.enabled", controls.master)]
        rows += [(f"stages.{s}", getattr(controls, s)) for s in control.STAGES]
        for key, value in rows:
            table.add_row(key, _mark(value), control.MEANING[key])
        console.print(table)
        console.print(control.NOT_A_SWITCH + "。", highlight=False)
        names = ledger.list_accounts()
        if names:
            table = Table(title="对各账户的实际效果（总开关、环节开关、账户开关合起来）")
            for column in ("账户", "记账", "量化", "产生新委托", "执行委托", "账户自己的覆盖"):
                table.add_column(column)
            for name in names:
                own = controls.accounts.get(name, {})
                effective = controls.for_account(name)
                quant_on = not effective.frozen
                table.add_row(
                    name,
                    _mark(effective.advance),
                    "[green]开[/green]" if quant_on else "[red]冻结[/red]",
                    _mark(quant_on and effective.signal),
                    _mark(quant_on and effective.execution),
                    "、".join(f"{k}={'开' if v else '关'}" for k, v in own.items()) or "无",
                )
            console.print(table)
        for unknown in controls.unknown_accounts(names):
            console.print(
                f"[yellow]文件里给账户 {unknown} 写了覆盖，但没有这个账户（名字拼错了？）[/yellow]",
                highlight=False,
            )
        changes = control.read_changes()
        if changes:
            console.print("最近的改动：", highlight=False)
            for item in changes[-5:]:
                console.print(
                    f"  {item['time']} {item['key']}：{item['old']} → {item['new']}（{item['reason']}）",
                    highlight=False,
                )

    @control_app.command("set")
    def set_flag(
        key: str = typer.Argument(
            ...,
            help="master.enabled、stages.signal 这样的开关名；账户开关写 enabled、signal、execution 并加 --account",
        ),
        value: str = typer.Argument(..., help="true 或 false"),
        reason: str = typer.Option(..., help="为什么改（会留痕）"),
        account: str = typer.Option(None, "--account", "-a", help="只对这个账户"),
    ) -> None:
        """改一个开关。文件里的注释会保留，改动追加到 logs/control_changes.jsonl。"""
        from quant import control
        from quant.paper import ledger

        if account is not None and account not in ledger.list_accounts():
            console.print(f"[red]没有名为 {account} 的账户[/red]", highlight=False)
            raise typer.Exit(code=1)
        try:
            old, new = control.set_value(key, _parse_flag(value), reason, account)
        except control.ControlError as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        where = f"account.{account}.{key}" if account else key
        if old is new:
            console.print(f"{where} 已经是 {new}，没有改动。", highlight=False)
            return
        console.print(f"{where}：{old} → {new}。下次执行命令时生效。", highlight=False)
        meaning = control.MEANING[f"account.{key}" if account else key]
        console.print(f"  这个开关：{meaning}", highlight=False)

    @control_app.command("history")
    def history() -> None:
        """全部改动记录。"""
        from quant import control

        changes = control.read_changes()
        if not changes:
            console.print("还没有改过任何开关。")
            return
        for item in changes:
            console.print(
                f"{item['time']} {item['key']}：{item['old']} → {item['new']}（{item['reason']}）",
                highlight=False,
            )

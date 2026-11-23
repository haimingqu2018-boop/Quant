"""驾驶舱命令：`quant dashboard [--out PATH] [--open]`。

页面本身由 `ops/dashboard.py::build_dashboard` 生成（单文件静态 HTML，不启动服务）。
注意：rich 会把 `[qmt]`、`[overlay]` 这类带方括号的字符串当样式标签吃掉，
本文件的输出里凡是要显示配置段名的地方一律不带方括号（或走 rich.escape）。
"""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

console = Console()


def register(app: typer.Typer) -> None:
    @app.command("dashboard")
    def dashboard(
        out: str = typer.Option(None, "--out", help="写到别的路径；默认 reports/dashboard.html"),
        open_page: bool = typer.Option(False, "--open", help="写完用浏览器打开这个本地文件"),
    ) -> None:
        """生成驾驶舱静态页面：开关、账户、数据健康、风险、前向跟踪，外加阶段记录与未确认告警。

        每一块右上角标了「数据截至」与来源命令，页面上的数字可以自己照着那条命令复核。
        某一块取数失败只影响那一块：页面照常生成，顶部给出这条失败与重试建议。
        本系统不连接券商，清单供人工执行；真实通道默认关闭且未经实测
        （mode=live 需回填实测清单第 1、2、3、12 项）。
        """
        import webbrowser

        from quant.ops import dashboard as dashboard_module

        result = dashboard_module.build_dashboard(Path(out) if out else None)
        target = Path(result["path"])
        size = target.stat().st_size if target.exists() else 0
        console.print(
            f"驾驶舱：{target}（{size / 1024:.0f} KB，单文件，双击即可打开）", highlight=False
        )
        for key, reason in result["failures"].items():
            console.print(
                f"[yellow]{dashboard_module.TITLES[key]}这块没取到数据：{reason}"
                f"；重试建议：跑 {dashboard_module.SOURCE[key]} 复核。[/yellow]",
                highlight=False,
            )
        try:
            from quant.ops import alerts as alerts_module

            stats = alerts_module.counts(unacked_only=True)
            console.print(
                f"未确认告警 {stats['total']} 条（error {stats['error']}、warn {stats['warn']}、"
                f"info {stats['info']}）；确认后才会从页面这块消失。",
                highlight=False,
            )
        except Exception as exc:  # noqa: BLE001 这一行只是提示，读不出来不影响页面已经写好
            console.print(f"[yellow]告警摘要没读到：{type(exc).__name__}: {exc}[/yellow]")
        table_rows = [
            (
                title,
                "、".join(
                    [dashboard_module.SOURCE[key], *dashboard_module.EXTRA_SOURCE.get(key, [])]
                ),
            )
            for key, title in dashboard_module.TITLES.items()
        ]
        console.print("各块的复核命令：", highlight=False)
        for title, command in table_rows:
            console.print(f"  {title}：{command}", highlight=False)
        if open_page:
            webbrowser.open(Path(target).resolve().as_uri())

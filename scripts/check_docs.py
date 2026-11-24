r"""自查：`quant --help` 里的每一条命令，操作手册里有没有出处；文档引用的文件在不在。

第 10 轮加的工具，起因是一条实测发现的缺陷：**`quant inference`（第 4 轮交付的命令）
在 `docs/操作手册.md` 里一个字都没有**。手册是"换个人也能用起来"的那份接口，命令表漏一条
就等于那个功能对使用者不存在；而这类缺口靠人眼扫一遍是扫不出来的，第 5 到第 9 轮谁都没发现。

用法（在项目根目录）：

```
uv run python scripts/check_docs.py            # 有缺口时退出码 1，并列出缺哪几条
uv run python scripts/check_docs.py --json     # 给 CI/脚本用
uv run python scripts/check_docs.py --links    # 只查文档里的文件引用（死链）
```

命令清单从 `typer` 应用对象里取，不从 `--help` 的输出里刮——后者会被换行折断、也分不清
`control` 这种子命令组。子命令组要展开成 `control set`、`control history` 一起查，
因为手册里就是这么写的。

死链那条检查把引用分成两类，混为一谈会把"本来就该由程序生成的文件"报成缺陷：
`docs\`、`review\`、`src\`、`tests\`、`scripts\` 下的文件是**读文档的人能点开的**，
不在就是死链；`data\`、`runs\`、`reports\`、`alerts\`、`logs\`、`research\` 和两个可以
不写的配置文件（`config\control.toml`、`config\data_health.toml`）是**跑出来的或可省的**，
当前不存在只列出来供人核对，不算缺口。

`tests/test_r10_docs.py` 把"0 缺口"钉成用例，以后加了命令不写手册就直接红。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "docs" / "操作手册.md"

# 文档里写出来的路径：这两类必须存在（点开就能看见），否则是死链
LINK_REQUIRED_PREFIXES = ("docs/", "review/", "src/", "tests/", "scripts/")
# 这两类是程序跑出来的产物或可以不写的可选配置：不存在不算死链，但要在输出里说清
LINK_OPTIONAL_NOTE = {
    "config/control.toml": "可选配置，没有时按全打开处理（src/quant/control.py）",
    "config/data_health.toml": "可选配置，没有时用代码里的默认阈值（src/quant/data/health.py）",
}
LINK_RUNTIME_PREFIXES = (
    "data/",
    "runs/",
    "reports/",
    "alerts/",
    "logs/",
    "research/",
    "config/",
)
# 运行时目录的名字与 `src/quant/` 下的包名重合（data、ops、research…）。
# 带源码后缀的引用撞上这些前缀、而 `src/quant/<同一路径>` 真的存在时，就是写漏了前缀，算死链。
SOURCE_SUFFIXES = (".py",)
SRC_ALIAS_PREFIXES = frozenset(
    {"data", "ops", "risk", "research", "live", "paper", "strategy", "backtest", "execution", "config"}
)
# 查的是"人现在照着走"的那几份文档。各轮规格、严谨性核查、阶段0记录是**历史证据**，
# 里面的路径写的是当时的叫法（例如 `data/health.py` 省掉了 `src/quant/` 前缀），
# 拿去当死链报会把真死链淹在假警报里，所以不扫。
DOC_GLOBS = (
    "docs/操作手册.md",
    "docs/撮合规则.md",
    "docs/开发状态.md",
    "docs/方案.md",
    "docs/升级计划.md",
    "review/R10_*.md",
    "review/R9_fault_matrix.md",
)


def _command_name(command) -> str:
    """typer 的注册项 -> 命令行上真正敲的那个词。"""
    return command.name or command.callback.__name__.replace("_", "-")


def _group_name(group) -> str:
    """子命令组的名字。这个 typer 版本把它存在 `group.name` 上（`add_typer(..., name=)`），
    而 `typer_instance.info.name` 还是 `DefaultPlaceholder`——按属性名猜会拿到占位对象。"""
    info_name = getattr(group.typer_instance.info, "name", "")
    return group.name or (info_name if isinstance(info_name, str) else "")


def list_commands() -> list[str]:
    """全部可敲的命令：顶层命令 + 子命令组（组名本身和它的子命令都算一条）。"""
    sys.path.insert(0, str(ROOT / "src"))
    from quant.ops.cli import app  # 延迟导入：本脚本要在 uv 的环境里跑

    names = [_command_name(command) for command in app.registered_commands]
    for group in app.registered_groups:
        prefix = _group_name(group)
        if not prefix:
            continue
        names.append(prefix)
        names.extend(
            f"{prefix} {_command_name(sub)}" for sub in group.typer_instance.registered_commands
        )
    return sorted(set(names))  # fmt: skip


def find_in_manual(name: str, lines: list[str]) -> list[int]:
    """命令名在手册里的行号（1 起）。

    只认两种写法：反引号里的命令名（`quant daily-log`、`` `inference` ``），
    或正文里出现"quant <命令>"。行号取第一条命中的，够指路了。
    """
    head = name.split(" ")[0]
    tail = name.split(" ")[1:]
    hits: list[int] = []
    for number, line in enumerate(lines, start=1):
        if tail:
            # 子命令：整串出现过就算（"control set" 也要能对上 `quant control set ...`）
            if name in line:
                hits.append(number)
            continue
        quoted = f"`{head}" in line or f"`{head} " in line or f"quant {head}" in line
        if quoted:
            hits.append(number)
    return hits


def reverse_check(lines: list[str], known: set[str]) -> list[tuple[int, str]]:
    """手册里写了 `quant xxx` 但命令不存在的那些（拼错的命令名也是缺陷，只是不拦提交）。"""
    problems: list[tuple[int, str]] = []
    pattern = re.compile(r"quant\s+([a-z][a-z0-9-]+)(\s+[a-z][a-z0-9-]+)?")
    for number, line in enumerate(lines, start=1):
        for first, second in pattern.findall(line):
            candidate = f"{first} {second}".strip() if second else first
            if candidate in known or first in known:
                continue
            problems.append((number, f"quant {candidate}"))
    return problems


def referenced_paths() -> list[tuple[str, str, int]]:
    """文档里用反引号写出来的文件路径：(引用它的文档, 路径, 行号)。

    只认真正像文件名的串（带扩展名、以已知目录开头）。反引号里写的是参数、代码片段、
    或者带 `*`/空格/中文括号的说明，一律不当引用——把它算进来就会报一堆假死链，
    假警报多了就没人看这个脚本了。
    """
    quoted = re.compile(r"`([^`\n]+?)`")
    suffix = re.compile(r"\.(md|py|toml|jsonl|csv|ps1|json|html|yaml|yml|txt|db|parquet)$")
    line_ref = re.compile(r"[:：](\d+)(-\d+)?$")
    roots = (
        "docs/",
        "review/",
        "src/",
        "tests/",
        "scripts/",
        "data/",
        "runs/",
        "reports/",
        "alerts/",
        "logs/",
        "research/",
        "config/",
    )
    found: list[tuple[str, str, int]] = []
    for pattern in DOC_GLOBS:
        for doc in sorted(ROOT.glob(pattern)):
            for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), start=1):
                for raw in quoted.findall(line):
                    text = raw.strip().lstrip("\\").replace("\\", "/")
                    # `src\...\dashboard.py:897` 这种带行号的引用，验的是文件在不在
                    trimmed = line_ref.sub("", text)
                    if not suffix.search(trimmed) or any(ch in trimmed for ch in " *<>|…、，（）"):
                        continue
                    if not trimmed.startswith(roots):
                        continue
                    found.append((doc.relative_to(ROOT).as_posix(), trimmed, number))
    return found


def dead_links() -> tuple[list[tuple[str, str, int]], list[tuple[str, str, int]]]:
    """(死链, 可以不存在但当前没有的引用)。"""
    broken: list[tuple[str, str, int]] = []
    absent: list[tuple[str, str, int]] = []
    for doc, path, number in referenced_paths():
        if (ROOT / path).exists():
            continue
        # 源码后缀不是运行时产物。写 `data/actions.py` 的人想说的十有八九是
        # `src/quant/data/actions.py`——不加这条口子，真实的错引用会被归进
        # "可以不存在"那一堆，扫描器永远不会为它报警（第 10 轮实测漏掉了这一条）。
        parts = path.split("/")
        if parts[-1].endswith(SOURCE_SUFFIXES) and SRC_ALIAS_PREFIXES.intersection(parts[:1]):
            if (ROOT / "src" / "quant" / path).exists():
                broken.append((doc, path, number))
                continue
        if path in LINK_OPTIONAL_NOTE or path.startswith(LINK_RUNTIME_PREFIXES):
            absent.append((doc, path, number))
        elif path.startswith(LINK_REQUIRED_PREFIXES):
            broken.append((doc, path, number))
    return broken, absent


def report(as_json: bool = False) -> int:
    commands = list_commands()
    lines = MANUAL.read_text(encoding="utf-8").splitlines()
    missing = [name for name in commands if not find_in_manual(name, lines)]
    known = {name.split(" ")[0] for name in commands} | {name for name in commands}
    odd = reverse_check(lines, known)
    if as_json:
        print(
            json.dumps(
                {
                    "commands": len(commands),
                    "missing_in_manual": missing,
                    "unknown_commands_in_manual": [
                        {"line": line, "text": text} for line, text in odd
                    ],
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        print(f"命令清单：{len(commands)} 条（取自 typer 注册项，子命令组已展开）")
        for name in commands:
            hits = find_in_manual(name, lines)
            mark = "缺" if not hits else "在"
            where = f"手册第 {hits[0]} 行" if hits else "——手册里一个字都没有"
            print(f"  [{mark}] {name:24} {where}")
        if odd:
            print("手册里出现的未知命令名（可能是拼错，也可能是参数被当成了命令）：")
            for line, text in odd:
                print(f"  第 {line} 行：{text}")
        if missing:
            print(f"\n缺口 {len(missing)} 条：{'、'.join(missing)}")
            print("处理：把命令写进 docs/操作手册.md 第 7 节的命令表，并在正文里说明什么时候用。")
    return 1 if missing else 0


def report_links(as_json: bool = False) -> int:
    """文档引用的文件在不在。死链退出 1；"可以不存在"的那一类只列出来，不影响退出码。"""
    broken, absent = dead_links()
    total = len(referenced_paths())
    if as_json:
        print(
            json.dumps(
                {
                    "references": total,
                    "dead": [
                        {"doc": doc, "path": path, "line": line} for doc, path, line in broken
                    ],
                    "runtime_or_optional": [
                        {"doc": doc, "path": path, "line": line} for doc, path, line in absent
                    ],
                },
                ensure_ascii=False,
                indent=1,
            )
        )
        return 1 if broken else 0
    print(f"文档引用：{total} 处（扫 {'、'.join(DOC_GLOBS)}）")
    for doc, path, line in broken:
        print(f"  [死链] {path}  <-  {doc} 第 {line} 行")
    for doc, path, line in absent:
        why = LINK_OPTIONAL_NOTE.get(path, "程序跑出来的文件，没跑过就不存在")
        print(f"  [暂无] {path}  <-  {doc} 第 {line} 行｜{why}")
    print(f"\n死链 {len(broken)} 条；可不存在但当前没有 {len(absent)} 条（不计入缺口）")
    if broken:
        print("处理：改掉引用路径，或把该文件补上。引用一个不存在的文件等于把人带进死胡同。")
    return 1 if broken else 0


if __name__ == "__main__":
    if "--links" in sys.argv:
        raise SystemExit(report_links(as_json="--json" in sys.argv))
    raise SystemExit(report(as_json="--json" in sys.argv))

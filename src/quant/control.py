"""控制面：一份文件管住「量化开不开、每个环节做不做」。

文件是 config/control.toml。没有这个文件时全部按打开处理。文件里出现不认识的键、
或者值不是 true / false 时直接报错，不带着猜测运行。

三类开关（语义的完整说明在 docs/撮合规则.md 的「开关」一节）：

- 量化开关 master.enabled 和 account.<名字>.enabled：关掉 = 冻结。照常估值记账，
  但撤掉挂着的委托，不出信号、不执行、不出清单。
- 环节开关 stages.*：联网更新、记账、信号、执行、日报。
- 账户开关 account.<名字>.signal / execution：对单个账户再覆盖信号和执行。

数据校验不是开关：带着没通过校验的数据记账，数据补齐后重放必然对不上。
数据确有问题而账户被卡住时，用人工裁决（quant data-override）解决，裁决本身留痕、可重放。

会改变账面的开关（冻结、信号、执行），每个交易日实际生效的值写进当天的日志，
重放核对时用日志里记下的值，不看现在的开关（见 paper/ledger.py）。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from quant import paths

STAGES = ("fetch", "advance", "signal", "execution", "report")
ACCOUNT_KEYS = ("enabled", "signal", "execution")

MEANING = {
    "master.enabled": "量化总开关。关掉 = 冻结全部账户：照常估值记账，但撤掉挂单，不出信号、不执行、不出清单",
    "stages.fetch": "联网更新数据。关掉后只用本地已有的数据",
    "stages.advance": "推进账户记账。关掉后所有账户停在原处（暂停处理；再打开时把漏掉的交易日按那时的开关补上）",
    "stages.signal": "信号日产生新委托。关掉后不再调仓；已经挂着的委托在下一个交易日执行一次，没成交的不再顺延",
    "stages.execution": "执行挂着的委托。关掉后模拟盘不撮合、委托留着；实盘不出调仓清单，没有成交输入时按无成交记",
    "stages.report": "生成日报",
    "account.enabled": "这个账户的量化开关。关掉 = 冻结这个账户",
    "account.signal": "这个账户是否产生新委托",
    "account.execution": "这个账户是否执行委托",
}
NOT_A_SWITCH = (
    "数据校验不能关闭：带着没通过校验的数据记账，数据补齐后重放必然对不上。"
    "数据确有问题而账户被卡住时，用 quant data-override 做人工裁决"
)


class ControlError(ValueError):
    pass


@dataclass(frozen=True)
class AccountControls:
    """对一个账户最终生效的开关。"""

    advance: bool = True  # 是否记账
    frozen: bool = False  # 量化是否关闭（冻结）
    signal: bool = True
    execution: bool = True

    def step_flags(self) -> dict[str, bool]:
        """会改变账面的几项，逐日写进日志。"""
        return {"signal": self.signal, "execution": self.execution, "frozen": self.frozen}

    @property
    def normal(self) -> bool:
        return self.advance and not self.frozen and self.signal and self.execution


@dataclass(frozen=True)
class Controls:
    master: bool = True
    fetch: bool = True
    advance: bool = True
    signal: bool = True
    execution: bool = True
    report: bool = True
    accounts: dict[str, dict[str, bool]] = field(default_factory=dict)

    def for_account(self, name: str) -> AccountControls:
        own = self.accounts.get(name, {})
        return AccountControls(
            advance=self.advance,
            frozen=not (self.master and own.get("enabled", True)),
            signal=self.signal and own.get("signal", True),
            execution=self.execution and own.get("execution", True),
        )

    def get(self, key: str, account: str | None = None) -> bool:
        section, _, name = key.partition(".")
        if account is not None:
            return self.accounts.get(account, {}).get(key, True)
        return self.master if section == "master" else getattr(self, name)

    def unknown_accounts(self, names: list[str]) -> list[str]:
        """文件里写了覆盖、但并不存在的账户名（多半是拼错了）。"""
        return sorted(set(self.accounts) - set(names))


def control_path() -> Path:
    return paths.config_dir() / "control.toml"


def changes_path() -> Path:
    return paths.logs_dir() / "control_changes.jsonl"


def _flag(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ControlError(f"{where} 只能是 true 或 false，实际是 {value!r}")
    return value


def parse(raw: dict) -> Controls:
    unknown = set(raw) - {"master", "stages", "account"}
    if unknown:
        raise ControlError(f"control.toml 里有不认识的段：{sorted(unknown)}")
    master = raw.get("master", {})
    if not isinstance(master, dict) or set(master) - {"enabled"}:
        raise ControlError("[master] 里只能有 enabled")
    stages = dict(raw.get("stages", {}))
    if "validate" in stages:
        if _flag(stages.pop("validate"), "stages.validate") is False:
            raise ControlError(NOT_A_SWITCH)
    if set(stages) - set(STAGES):
        raise ControlError(f"[stages] 里有不认识的环节：{sorted(set(stages) - set(STAGES))}")
    accounts: dict[str, dict[str, bool]] = {}
    for name, section in raw.get("account", {}).items():
        if not isinstance(section, dict) or set(section) - set(ACCOUNT_KEYS):
            raise ControlError(f"[account.{name}] 里只能有 {list(ACCOUNT_KEYS)}")
        accounts[name] = {k: _flag(v, f"account.{name}.{k}") for k, v in section.items()}
    return Controls(
        master=_flag(master.get("enabled", True), "master.enabled"),
        accounts=accounts,
        **{name: _flag(stages.get(name, True), f"stages.{name}") for name in STAGES},
    )


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")  # 记事本另存的文件带 BOM，一样认


def load(path: Path | None = None) -> Controls:
    target = path or control_path()
    if not target.exists():
        return Controls()
    try:
        raw = tomllib.loads(_read_text(target))
    except tomllib.TOMLDecodeError as exc:
        raise ControlError(f"{target} 不是合法的 TOML：{exc}") from None
    return parse(raw)


# ---------------------------------------------------------------- 修改

HEADER = """\
# 控制面：量化开不开、每个环节做不做，都在这里。改完立刻生效（下一次执行命令时读取）。
# 也可以用命令改：quant control set stages.signal false --reason "..."，改动会留痕。
# 只能写 true 或 false；写错了 run-daily 会报错退出，不会带着猜测运行。
"""
_COMMENTS = {
    "master.enabled": "量化总开关。false = 冻结全部账户：照常估值记账，撤掉挂单，不出信号、不执行",
    "stages.fetch": "联网更新数据。false：只用本地已有的数据",
    "stages.advance": "推进账户记账。false：所有账户停在原处（暂停处理，再打开时补跑）",
    "stages.signal": "信号日产生新委托。false：不再调仓；已挂的委托再执行一次，没成交的不顺延",
    "stages.execution": "执行挂着的委托。false：模拟盘不撮合；实盘不出清单，没有成交输入时按无成交记",
    "stages.report": "生成日报",
}
_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _section_name(account: str) -> str:
    """账户段的写法：名字里有中文、点号等时要加引号。"""
    return f"account.{account}" if _BARE.match(account) else f'account."{account}"'


def render(controls: Controls) -> str:
    """按当前的开关值重新写出整个文件（带标准注释）。"""

    def line(key: str, value: bool) -> str:
        body = f"{key.split('.')[1]} = {'true' if value else 'false'}"
        return f"{body:<19} # {_COMMENTS[key]}"

    out = [HEADER, "[master]", line("master.enabled", controls.master), "", "[stages]"]
    out += [line(f"stages.{name}", getattr(controls, name)) for name in STAGES]
    out += ["", "# 对单个账户再覆盖：enabled（这个账户的量化开关）、signal、execution"]
    for name, section in sorted(controls.accounts.items()):
        out += ["", f"[{_section_name(name)}]"]
        out += [f"{key} = {'true' if value else 'false'}" for key, value in section.items()]
    return "\n".join(out) + "\n"


TEMPLATE = render(Controls())


def _target(key: str, account: str | None) -> tuple[str, str]:
    """返回（段名，键名），键不合法时报错。"""
    if account is not None:
        if key not in ACCOUNT_KEYS:
            raise ControlError(f"账户开关只有 {list(ACCOUNT_KEYS)}，没有 {key!r}")
        return _section_name(account), key
    if key == "stages.validate":
        raise ControlError(NOT_A_SWITCH)
    section, _, name = key.partition(".")
    valid = (section == "master" and name == "enabled") or (section == "stages" and name in STAGES)
    if not valid:
        choices = ["master.enabled", *[f"stages.{s}" for s in STAGES]]
        raise ControlError(f"没有 {key!r} 这个开关。可用的：{choices}")
    return section, name


def _header(line: str) -> str | None:
    """这一行如果是 [段名]（后面可以带注释），返回去掉空格的段名；否则 None。"""
    body = line.split("#", 1)[0].strip()
    if body.startswith("[") and body.endswith("]") and not body.startswith("[["):
        return body[1:-1].strip()
    return None


def _edit(text: str, section: str, name: str, value: bool) -> str:
    """在保留注释的前提下把 [section] 里的 name 改成 value；段或键不存在就补上。

    只处理最常见的写法（每个开关单独一行）。别的合法写法（点号键、内联表等）改不动时，
    调用方会发现读回来的值不对，改为整份重写。
    """
    word = "true" if value else "false"
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if _header(line) == section), None)
    if start is None:
        tail = [] if not lines or not lines[-1].strip() else [""]
        return "\n".join([*lines, *tail, f"[{section}]", f"{name} = {word}"]) + "\n"
    end = next((i for i in range(start + 1, len(lines)) if _header(lines[i])), len(lines))
    keys = []
    for i in range(start + 1, end):
        body, mark, comment = lines[i].partition("#")
        left, equals, _ = body.partition("=")
        if not equals or not left.strip():
            continue
        keys.append(i)
        if left.strip().strip('"') == name:
            updated = f"{left.rstrip()} = {word}"
            if mark:  # 行尾注释留在原来的列上；放不下就往后挪两格
                updated = updated.ljust(max(len(body), len(updated) + 2)) + "#" + comment
            lines[i] = updated
            return "\n".join(lines) + "\n"
    lines.insert((keys[-1] if keys else start) + 1, f"{name} = {word}")  # 紧跟在这一段已有的键后面
    return "\n".join(lines) + "\n"


@contextlib.contextmanager
def _lock(wait: float = 5.0) -> Iterator[None]:
    """同一时间只允许一个进程改 control.toml。"""
    target = control_path().with_name("control.lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - target.stat().st_mtime > 60:  # 残留的锁
                    target.unlink()
                    continue
            if time.monotonic() >= deadline:
                raise ControlError(
                    f"另一个进程正在改 control.toml。确认没有之后删除 {target}"
                ) from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            target.unlink()


def _with(controls: Controls, key: str, value: bool, account: str | None) -> Controls:
    from dataclasses import replace

    if account is not None:
        accounts = {k: dict(v) for k, v in controls.accounts.items()}
        accounts.setdefault(account, {})[key] = value
        return replace(controls, accounts=accounts)
    section, _, name = key.partition(".")
    return replace(controls, **{"master" if section == "master" else name: value})


def set_value(key: str, value: bool, reason: str, account: str | None = None) -> tuple[bool, bool]:
    """改一个开关，返回（旧值，新值）。文件不存在时先按模板创建。改动追加到 logs/control_changes.jsonl。

    能保留原文件的注释就保留；原文件用了改不动的写法时整份重写（开关的值不变，注释换成标准的）。
    """
    if not reason.strip():
        raise ControlError("改开关要写明原因（--reason），日后才知道当时为什么改")
    section, name = _target(key, account)
    path = control_path()
    with _lock():
        before = load(path)  # 现有文件不合法时在这里报错，不去动它
        old = before.get(key, account)
        if old is value:
            return old, value  # 已经是这个值：不动文件，也不留一条没有变化的记录
        wanted = _with(before, key, value, account)
        text = _read_text(path) if path.exists() else TEMPLATE
        updated = _edit(text, section, name, value)
        try:
            unchanged_elsewhere = parse(tomllib.loads(updated)) == wanted
        except (tomllib.TOMLDecodeError, ControlError):
            unchanged_elsewhere = False
        if not unchanged_elsewhere:
            updated = render(wanted)
        if parse(tomllib.loads(updated)) != wanted:  # 两种办法都写不对：不落盘
            raise ControlError("改写 control.toml 之后读回来的值不对，文件没有动")
        entry = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "key": f"account.{account}.{key}" if account else key,
            "old": old,
            "new": value,
            "reason": reason.strip(),
        }
        log = changes_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(
            log, "a", encoding="utf-8"
        ) as handle:  # 先留痕、后改文件：宁可多一条记录，不可改了没记
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        partial.write_text(updated, encoding="utf-8", newline="\n")
        partial.replace(path)
    return old, value


def read_changes() -> list[dict]:
    log = changes_path()
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]

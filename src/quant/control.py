"""控制面：一份文件管住「量化开不开、每个环节做不做」。

文件是 config/control.toml。没有这个文件时全部按打开处理。文件里出现不认识的键、
或者值不是 true / false 时直接报错，不带着猜测运行。

开关分三层：

- 总开关 master.enabled：关掉后每日流程什么都不做。
- 环节开关 stages.*：联网更新、数据校验、记账、信号、执行、日报。
- 账户开关 account.<名字>.*：对单个账户再覆盖 enabled、signal、execution。

其中 signal 和 execution 会改变账面，所以每个交易日实际生效的值要写进当天的日志，
重放核对时用日志里记下的值，不看现在的开关（见 paper/ledger.py）。
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from quant import paths

STAGES = ("fetch", "validate", "advance", "signal", "execution", "report")
ACCOUNT_KEYS = ("enabled", "signal", "execution")

MEANING = {
    "master.enabled": "总开关。关掉后每日流程什么都不做；再打开时把漏掉的交易日按顺序补上",
    "stages.fetch": "联网更新数据。关掉后只用本地已有的数据",
    "stages.validate": "数据校验这道闸。关掉后校验出的错误不再拦住账户（只有已确认的行情才参与计算，这一点不变）",
    "stages.advance": "推进账户记账。关掉后所有账户停在原处",
    "stages.signal": "信号日产生新委托。关掉后照常记账和估值、已有的委托照常执行，但不再调仓",
    "stages.execution": "执行挂着的委托。关掉后模拟盘不撮合、委托顺延；实盘不出调仓清单、不发起委托",
    "stages.report": "生成日报",
    "account.enabled": "这个账户是否记账",
    "account.signal": "这个账户是否产生新委托",
    "account.execution": "这个账户是否执行委托",
}


class ControlError(ValueError):
    pass


@dataclass(frozen=True)
class AccountControls:
    """对一个账户最终生效的开关。"""

    enabled: bool = True
    signal: bool = True
    execution: bool = True

    def step_flags(self) -> dict[str, bool]:
        """会改变账面的两项，逐日写进日志。"""
        return {"signal": self.signal, "execution": self.execution}


@dataclass(frozen=True)
class Controls:
    master: bool = True
    fetch: bool = True
    validate: bool = True
    advance: bool = True
    signal: bool = True
    execution: bool = True
    report: bool = True
    accounts: dict[str, dict[str, bool]] = field(default_factory=dict)

    def for_account(self, name: str) -> AccountControls:
        own = self.accounts.get(name, {})
        return AccountControls(
            enabled=self.master and self.advance and own.get("enabled", True),
            signal=self.signal and own.get("signal", True),
            execution=self.execution and own.get("execution", True),
        )

    def get(self, key: str, account: str | None = None) -> bool:
        section, _, name = key.partition(".")
        if account is not None:
            return self.accounts.get(account, {}).get(key, True)
        return self.master if section == "master" else getattr(self, name)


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
    if set(master) - {"enabled"}:
        raise ControlError(f"[master] 里只能有 enabled，实际有 {sorted(master)}")
    stages = raw.get("stages", {})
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


def load(path: Path | None = None) -> Controls:
    target = path or control_path()
    if not target.exists():
        return Controls()
    try:
        with open(target, "rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ControlError(f"{target} 不是合法的 TOML：{exc}") from None
    return parse(raw)


# ---------------------------------------------------------------- 修改

TEMPLATE = """\
# 控制面：量化开不开、每个环节做不做，都在这里。改完立刻生效（下一次执行命令时读取）。
# 也可以用命令改：quant control set stages.signal false --reason "..."，改动会留痕。
# 只能写 true 或 false；写错了所有命令都会报错退出，不会带着猜测运行。

[master]
enabled = true      # 总开关。false：每日流程什么都不做，账户停在原处

[stages]
fetch = true        # 联网更新数据。false：只用本地已有的数据
validate = true     # 数据校验这道闸。false：校验出的错误不再拦住账户（不建议关）
advance = true      # 推进账户记账。false：所有账户停在原处
signal = true       # 信号日产生新委托。false：持仓不动、不再调仓（已有的委托照常执行）
execution = true    # 执行挂着的委托。false：模拟盘不撮合、委托顺延；实盘不出清单、不发起委托
report = true       # 生成日报

# 对单个账户再覆盖，例如：
# [account.paper1]
# enabled = true    # 这个账户是否记账
# signal = true     # 这个账户是否产生新委托
# execution = true  # 这个账户是否执行委托
"""


def _target(key: str, account: str | None) -> tuple[str, str]:
    """返回（段名，键名），键不合法时报错。"""
    if account is not None:
        if key not in ACCOUNT_KEYS:
            raise ControlError(f"账户开关只有 {list(ACCOUNT_KEYS)}，没有 {key!r}")
        return f"account.{account}", key
    section, _, name = key.partition(".")
    valid = (section == "master" and name == "enabled") or (section == "stages" and name in STAGES)
    if not valid:
        choices = ["master.enabled", *[f"stages.{s}" for s in STAGES]]
        raise ControlError(f"没有 {key!r} 这个开关。可用的：{choices}")
    return section, name


def _edit(text: str, section: str, name: str, value: bool) -> str:
    """在保留注释的前提下把 [section] 里的 name 改成 value；段或键不存在就补上。"""
    word = "true" if value else "false"
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == f"[{section}]"), None)
    if start is None:
        tail = [] if not lines or not lines[-1].strip() else [""]
        return "\n".join([*lines, *tail, f"[{section}]", f"{name} = {word}"]) + "\n"
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines)
    )
    for i in range(start + 1, end):
        body, mark, comment = lines[i].partition("#")
        left, equals, _ = body.partition("=")
        if equals and left.strip() == name:
            updated = f"{left.rstrip()} = {word}"
            if mark:  # 行尾注释留在原来的列上；放不下就往后挪两格
                updated = updated.ljust(max(len(body), len(updated) + 2)) + "#" + comment
            lines[i] = updated
            return "\n".join(lines) + "\n"
    last = max((i for i in range(start, end) if lines[i].strip()), default=start)
    lines.insert(last + 1, f"{name} = {word}")
    return "\n".join(lines) + "\n"


def set_value(key: str, value: bool, reason: str, account: str | None = None) -> tuple[bool, bool]:
    """改一个开关，返回（旧值，新值）。文件不存在时先按模板创建。改动追加到 logs/control_changes.jsonl。"""
    if not reason.strip():
        raise ControlError("改开关要写明原因（--reason），日后才知道当时为什么改")
    section, name = _target(key, account)
    path = control_path()
    before = load(path)  # 现有文件不合法时在这里报错，不去动它
    old = before.get(key, account)
    text = path.read_text(encoding="utf-8") if path.exists() else TEMPLATE
    updated = _edit(text, section, name, value)
    try:
        after = parse(tomllib.loads(updated))
    except (tomllib.TOMLDecodeError, ControlError) as exc:  # 改坏了就不落盘
        raise ControlError(f"改写 control.toml 失败，文件没有动：{exc}") from None
    if after.get(key, account) is not value:
        raise ControlError("改写 control.toml 之后读回来的值不对，文件没有动")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_text(updated, encoding="utf-8")
    partial.replace(path)
    log = changes_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "key": f"account.{account}.{key}" if account else key,
        "old": old,
        "new": value,
        "reason": reason.strip(),
    }
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return old, value


def read_changes() -> list[dict]:
    log = changes_path()
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]

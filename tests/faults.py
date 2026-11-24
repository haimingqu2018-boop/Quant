"""第 9 轮故障注入台架。

原则：**生产代码里不留任何注入开关**。所有"坏情况"都靠 monkeypatch 把现成的函数换掉，
所以这些故障在 CI 里可复现，也不需要真断电、真杀进程。

用法约定：

- `Crash` 是"进程死在这里"的替身。它故意不继承 `SystemExit`，也不继承 quant 自己的
  `LedgerError`/`ValidationError`——那些会被业务代码的 `except` 吃掉，注入就白做了。
  用例里要断言的是"死之前已经落盘的东西自不自洽"，不是异常本身。
- 注入一次性的：`times=1` 表示第 N 次命中就死，之后的调用恢复正常，方便"崩了以后重跑一遍"。
- 需要"崩在某个阶段之后"用 `crash_after_stage`：阶段的落盘在 `StagesLog.add` 里做，
  add 返回之后就是这条阶段记录已经写完了的那一刻——正是"进程死在两个阶段之间"。
"""

from __future__ import annotations

import builtins
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest


class Crash(BaseException):
    """注入用的"进程在这里死掉"。

    **故意继承 BaseException，不继承 Exception**：业务代码里到处是 `except Exception`
    （"一个账户出错只停它自己"、"日报生成失败不该把整个流程带走"），注入的崩溃如果继承
    Exception 就会被这些兜底吃掉，测试看到的"命令正常返回"其实是假绿。
    真断电、真 SIGKILL 也不是 Exception。用例因此要写成 `pytest.raises(faults.Crash)`。
    """

    def __init__(self, where: str) -> None:
        super().__init__(f"注入的崩溃：{where}")
        self.where = where


def crash_after_stage(monkeypatch: pytest.MonkeyPatch, after: str, times: int = 1) -> list[str]:
    """让流程在记完阶段 `after` 之后立刻死掉（模拟进程死在两个阶段之间）。

    返回一个列表，里面是命中过的阶段名，用来断言"确实崩在了那里"而不是根本没走到。
    """
    from quant.ops import stages

    hits: list[str] = []
    real = stages.StagesLog.add

    def add(self, name, *args, **kwargs):  # type: ignore[no-untyped-def]
        out = real(self, name, *args, **kwargs)
        if name == after and len(hits) < times:
            hits.append(name)
            raise Crash(f"阶段 {after} 已记录，下一个阶段之前")
        return out

    monkeypatch.setattr(stages.StagesLog, "add", add)
    return hits


def crash_after_journal_writes(
    monkeypatch: pytest.MonkeyPatch, times: int = 1, where: str = "记账日志写完之后"
) -> list[dict]:
    """让 `ledger.append_journal` 写完 `times` 条之后、下一条要写之前死掉。

    一天一条日志，`record` / `state` / `inputs` 全在同一行里，写完 `flush` + `os.fsync`
    （`ledger.append_journal`）。所以"崩在记账中途"只可能是"某几天已经整行落盘、剩下的没有"，
    不存在半天的账。返回写成功的那几条。

    **只崩一次**：抛出之后注入自动解除，等于"人重启电脑再跑一遍"，用例不用再手工关掉。
    """
    from quant.paper import ledger

    seen: list[dict] = []
    state = {"armed": True}
    real = ledger.append_journal

    def append(name, entry):  # type: ignore[no-untyped-def]
        if state["armed"] and len(seen) >= times:
            state["armed"] = False
            raise Crash(where)
        real(name, entry)
        seen.append({"name": name, "date": entry.get("date"), "kind": entry.get("kind")})
        return None

    monkeypatch.setattr(ledger, "append_journal", append)
    return seen


def crash_before_journal_writes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """一条日志都没写成就死掉（记账算完了、这一天等于没发生过）。"""
    return crash_after_journal_writes(monkeypatch, times=0, where="第一条日志落盘之前")


def truncate_journal_last_line(name: str) -> str:
    """模拟断电时最后一行只写进去一半：把日志最后一条**非空**记录截掉一半字符。

    注意文件末尾通常带一个换行，`rpartition("\\n")` 拿到的"最后一行"会是空串——
    按 splitlines 取最后一条才对，否则这个注入等于什么都没做（第 9 轮第一版就踩在这里）。
    """
    from quant.paper import ledger

    target = ledger.journal_path(name)
    lines = target.read_text(encoding="utf-8").splitlines()
    assert lines and lines[-1].strip(), "日志里至少要有一条记录"
    lines[-1] = lines[-1][: max(1, len(lines[-1]) // 2)]
    target.write_text("\n".join(lines), encoding="utf-8")  # 不带结尾换行，和断电时一模一样
    return str(target)


def corrupt_journal_middle_line(name: str, index: int = 0) -> str:
    """把中间某一行改成非法 JSON，模拟"日志被外部程序动过"（最后一行以外的损坏）。"""
    from quant.paper import ledger

    target = ledger.journal_path(name)
    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) > index
    lines[index] = '{"kind": "day", "date": "2026-'
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(target)


def append_garbage_tail(name: str) -> str:
    """往日志末尾追加半行垃圾（有人手工编辑过、或磁盘写了脏块）。"""
    from quant.paper import ledger

    target = ledger.journal_path(name)
    with open(target, "a", encoding="utf-8") as handle:
        handle.write('{"kind": "day", "date": "2026-')
    return str(target)


def die_mid_write(
    monkeypatch: pytest.MonkeyPatch, needle: str, chars: int = 200, times: int = 1
) -> list[str]:
    """模拟"文件开好了、内容只写进去 chars 个字符，进程就死了"。

    这是 `fail_writes_to` 的另一半：写入在打开之前就失败不会留下半个文件，只有写了一半才失败。
    `Path.write_text` 的实现是先打开再写，所以顶替它就够（本项目的日报走这条路）。
    已经写进去的那 chars 个字符会留在文件里——这正是"原子替换"要防的事。

    和台架里其它注入一样是**一次性**的：命中 `times` 次之后就恢复正常写入，
    这样"崩了以后重跑一遍"的用例不必手工解除注入（第一版没有这条，重跑时被自己的注入再崩一次）。

    返回命中过的路径列表；**用例必须断言它非空**，否则等于故障没注入成功。
    """
    hit: list[str] = []
    real_write_text = Path.write_text

    def write_text(self, data, *args, **kwargs):  # type: ignore[no-untyped-def]
        if (str(self) == needle or needle in str(self)) and len(hit) < times:
            hit.append(str(self))
            self.parent.mkdir(parents=True, exist_ok=True)
            with open(self, "w", encoding="utf-8") as handle:
                handle.write(str(data)[:chars])
                handle.flush()
                os.fsync(handle.fileno())
            raise Crash(f"写到 {chars} 个字符时死掉：{self}")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    return hit


def fail_writes_to(
    monkeypatch: pytest.MonkeyPatch,
    needle: str | Callable[[str], bool],
    exc: type[BaseException] = PermissionError,
) -> list[str]:
    """让写到匹配路径的一切操作失败，读不受影响。

    `needle` 给字符串就按"路径里含这个子串"匹配，给函数就自己判断。
    覆盖 `open(..., 写模式)`、`os.replace`、`Path.write_text`、`Path.touch`——
    这四条是本项目"只追加 / 临时文件加原子替换"两种写法的全部落盘入口，
    漏掉任何一条都会让用例假绿（比如只 patch 了 open，`os.replace` 还是写得进去）。

    返回命中过的路径列表，用例要断言它非空：**没有命中就等于这个故障根本没注入成功**。
    """
    matches = (lambda p: needle in p) if isinstance(needle, str) else needle
    hit: list[str] = []

    def mark(target: Any) -> str:
        path = str(target)
        hit.append(path)
        raise exc(f"注入的写入失败：{path}")

    real_open = builtins.open

    def open(file, mode="r", *args, **kwargs):  # noqa: A001 - 就是要顶替 builtins.open
        if matches(str(file)) and any(char in mode for char in "wxa+"):
            mark(file)
        return real_open(file, mode, *args, **kwargs)

    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        if matches(str(dst)):
            mark(dst)
        return real_replace(src, dst, *args, **kwargs)

    real_write_text = Path.write_text
    real_touch = Path.touch

    def write_text(self, data, *args, **kwargs):
        if matches(str(self)):
            mark(self)
        return real_write_text(self, data, *args, **kwargs)

    def touch(self, *args, **kwargs):
        if matches(str(self)):
            mark(self)
        return real_touch(self, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "touch", touch)
    return hit


def recorder(monkeypatch: pytest.MonkeyPatch, owner: Any, func_name: str) -> list[tuple]:
    """记录某个函数被调了几次、参数是什么（幂等断言用）。"""
    real = getattr(owner, func_name)
    calls: list[tuple] = []

    def wrapper(*args, **kwargs):
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, func_name, wrapper)
    return calls


def write_stale_lock(name: str, older_than_hours: int = 2) -> Path:
    """留下一个"上次运行异常退出"的锁文件，并把它的 mtime 推到指定小时之前。"""
    from quant.paper import ledger

    target = ledger.account_dir(name) / ".lock"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{os.getpid()} 2026-01-01T00:00:00")
    old = time.time() - older_than_hours * 3600
    os.utime(target, (old, old))
    return target


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def journal_dates(name: str) -> list[str]:
    """账面上已经处理过的交易日（直接读文件，不经过 ledger 的校验，好让"记了两遍"看得见）。

    坏行跳过而不抛错：这个函数的用处正是在 ledger 已经不肯读的时候数一数物理上有什么，
    自己先崩掉就什么都看不见了（第 9 轮第一版踩在这里）。连坏行一起数用 `journal_line_count`。
    """
    dates = []
    for entry in journal_entries(name):
        if entry and entry.get("kind", "day") == "day":
            dates.append(entry.get("date", "«没有日期»"))
    return dates


def journal_entries(name: str) -> list[dict | None]:
    """逐行的解析结果，坏行给 None（行数与物理行一一对应）。"""
    from quant.paper import ledger

    path = ledger.journal_path(name)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append(None)
    return out


def journal_line_count(name: str) -> int:
    """日志的物理行数（空行除外，坏行也算一行）：用来断言"报错的那次没有又往里追加"。"""
    return len(journal_entries(name))

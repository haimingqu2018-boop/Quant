"""config/control.toml：手工编辑后的各种合法写法、改写、并发、账户名。"""

from __future__ import annotations

import re

import pytest
from r1util import account, runner

from quant import control
from quant.ops.cli import app


def _write(text: str, encoding: str = "utf-8") -> None:
    path = control.control_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)


STAGE_FORMS = {
    "段名后带注释": "[stages]  # 各环节\nsignal = true\n",
    "段名里有空格": "[ stages ]\nsignal = true\n",
    "点号键": "stages.signal = true\n",
    "内联表": "stages = { signal = true }\n",
    "带引号的键": '[stages]\n"signal" = true\n',
}


@pytest.mark.parametrize("form", STAGE_FORMS)
def test_set_works_on_every_file_that_load_accepts(quant_home, form):
    """手工编辑同样有效——那么手工写出的合法文件，control set 也应当改得动。

    实际：_edit 只认「整行恰好是 [stages]」和「键名不带引号」两种写法，其余情况会再补一个同名的段或键，
    得到不合法的 TOML，然后报「改写失败」。文件确实没动，但开关也改不了（只能回去手工改）。
    """
    _write(STAGE_FORMS[form])
    assert control.load().signal is True  # 文件本身是合法的
    control.set_value("stages.signal", False, "测试")
    assert control.load().signal is False


def test_file_saved_with_a_bom_is_accepted(quant_home):
    """Windows 上用记事本另存为 UTF-8 可能带 BOM。应当照常读取；实际所有命令都报「不是合法的 TOML」。"""
    _write("[stages]\nsignal = false\n", encoding="utf-8-sig")
    assert control.load().signal is False


ACCOUNT_FORMS = {
    "中文账户名": ("模拟盘", ""),
    "带点的账户名": ("etf.v2", ""),
    "已有带引号的段": ("etf.v2", '[account."etf.v2"]\nsignal = true\n'),
    "点号键写的账户段": ("paper1", "[account]\npaper1.signal = true\n"),
}


@pytest.mark.parametrize("form", ACCOUNT_FORMS)
def test_account_switch_can_be_set_for_any_legal_account_name(quant_home, form):
    """ledger.account_dir 允许中文和带点的账户名，但 control set 生成的段名 [account.<名字>] 不加引号：

    中文名不是合法的裸键，带点的名字会被拆成两层。这类账户的开关用命令改不了。
    """
    name, text = ACCOUNT_FORMS[form]
    if text:
        _write(text)
        assert control.load().for_account(name).signal is True
    control.set_value("signal", False, "测试", account=name)
    assert control.load().for_account(name).signal is False


def test_override_for_an_account_that_does_not_exist_is_reported(quant_home):
    """手工编辑时把账户名拼错：[account.papre1] enabled = false。

    规格：值不合法时所有命令报错退出，不带着猜测运行。应当至少在 quant control 里指出这一段没有对应的账户。
    实际：解析通过，quant control 只列真实存在的账户，这一段完全看不见；用户以为 paper1 已经停了。
    """
    account("paper1")
    _write("[account.papre1]\nenabled = false\n")
    shown = runner.invoke(app, ["control"])
    assert "papre1" in shown.output, shown.output


def test_two_sets_at_the_same_time_do_not_lose_a_change(quant_home, monkeypatch):
    """两个进程同时 control set（例如计划任务里的脚本和人手工各改一项）。

    评审的原始用例在同一个线程里嵌套调用来模拟交错；加了锁之后那种写法会自己等自己，
    这里改成两个线程：第一个在「读完文件、写回之前」停一下，第二个在这期间发起修改。
    两项改动都要留在文件里，留痕与文件一致。
    """
    import threading
    import time

    control.set_value("stages.report", False, "先建文件")
    original, inside = control._edit, threading.Event()

    def slow(text, section, name, value):
        if name == "signal":
            inside.set()
            time.sleep(0.3)
        return original(text, section, name, value)

    monkeypatch.setattr(control, "_edit", slow)
    first = threading.Thread(target=control.set_value, args=("stages.signal", False, "这个进程"))
    first.start()
    assert inside.wait(5)
    control.set_value("stages.execution", False, "另一个进程")  # 等第一个写完才轮到它
    first.join()
    loaded = control.load()
    logged = {c["key"]: c["new"] for c in control.read_changes()}
    assert logged["stages.execution"] is False and logged["stages.signal"] is False
    assert (loaded.signal, loaded.execution) == (False, False), (
        f"留痕里两项都改成了 false，文件里 signal={loaded.signal} execution={loaded.execution}"
    )


def test_new_key_goes_next_to_the_other_keys_not_under_the_commented_example(quant_home):
    """[stages] 里缺一个键时，补上的那一行应当挨着其他键。

    实际：补在「段内最后一个非空行」之后，而模板里 [stages] 段尾是一段被注释掉的 [account.paper1] 例子，
    新的一行落在 `# execution = true  # 这个账户是否执行委托` 下面，看上去像是账户例子的一部分。
    """
    _write(re.sub(r"(?m)^report = .*\n", "", control.TEMPLATE))
    control.set_value("stages.report", False, "测试")
    lines = control.control_path().read_text(encoding="utf-8").splitlines()
    added = next(i for i, line in enumerate(lines) if line.startswith("report ="))
    example = next(i for i, line in enumerate(lines) if line.startswith("# 对单个账户再覆盖"))
    assert added < example, "\n".join(lines[example - 2 :])

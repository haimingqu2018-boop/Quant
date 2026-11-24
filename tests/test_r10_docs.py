"""第 10 轮交付物 B/G：操作手册的命令表与真实命令一一对得上（`scripts/check_docs.py`）。

起因是一条实测撞出来的缺陷：**`quant inference`（第 4 轮交付的命令）在 `docs/操作手册.md`
里一个字都没有**——41 条可敲的命令只写了 40 条，而"这个策略到底能不能相信"那条判断的入口
恰好就是它。手册是给"换个人也能用起来"的人看的接口，命令表漏一条就等于那个功能对使用者不存在；
第 5 到第 9 轮谁都没有发现，因为没有人拿手册和命令清单逐项对过。

所以这一节钉四件事：

1. 命令清单从 `typer` 的注册项里取（子命令组 `control` / `control set` / `control history` 展开），
   **数量本身**要有下限——防止哪天注册方式变了、清单塌成一半还以为"没缺口"；
2. 每条命令在手册里都要有出处；
3. 手册里不许出现不存在的命令名（拼错的命令名对用户来说就是走不通的那一步）；
4. `inference` 那一节不能只在表里挂个名：要写清输入从哪来、不足 60 天会拒、封存期怎么挡、
   报告落在哪。光有表没有读法，使用者照样不会用它。

本文件不跑任何会写盘的命令，也不联网。
"""

from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "docs" / "操作手册.md"


@lru_cache(maxsize=1)
def checker():
    """按文件路径加载自查脚本（不把它塞进 sys.path，免得和 tests 里的同名模块混）。"""
    path = ROOT / "scripts" / "check_docs.py"
    spec = importlib.util.spec_from_file_location("check_docs", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_命令清单从注册项里取且包含子命令组() -> None:
    commands = checker().list_commands()
    assert len(commands) >= 40, f"清单只有 {len(commands)} 条，多半是注册方式变了：{commands}"
    # `control` 是 add_typer 的子命令组，名字存在 TyperInfo.name 上而不是 info.name 上，
    # 读错属性会静默少三条命令——这条断言就是防止那种"清单看起来挺全"的漏。
    for name in ("control", "control set", "control history", "inference", "run-daily"):
        assert name in commands, f"{name} 不在命令清单里：注册项读法有问题"


def test_每条命令在手册里都有出处() -> None:
    lines = MANUAL.read_text(encoding="utf-8").splitlines()
    missing = [
        name for name in checker().list_commands() if not checker().find_in_manual(name, lines)
    ]
    assert not missing, (  # fmt: skip
        f"手册漏了 {len(missing)} 条命令：{'、'.join(missing)}。"
        "补进 docs/操作手册.md 第 7 节的命令表，并在正文里说明什么时候用、输出落在哪"
    )


def test_手册不引用不存在的命令名() -> None:
    lines = MANUAL.read_text(encoding="utf-8").splitlines()
    commands = checker().list_commands()
    known = {name.split(" ")[0] for name in commands} | set(commands)
    odd = checker().reverse_check(lines, known)
    assert not odd, "手册里出现了命令清单里没有的名字（拼错或参数被当成命令）：" + "；".join(
        f"第 {line} 行 {text}" for line, text in odd
    )  # fmt: skip


def test_文档引用的文件不是死链() -> None:
    """把人往不存在的文件上带，和漏写一条命令是同一种缺陷。

    第 10 轮做文档对齐时实测撞出来的两类：`review\\R9_fault_matrix.md` 把
    `src\\quant\\data\\versions.py` 写成 `data/versions.py`（照着敲打不开）；手册与
    撮合规则里"重复导入会被拒绝/覆盖"的说法各有出处（已按实现改掉）。所以这条不靠人眼扫，
    交给 `check_docs.py --links`：`docs\\`、`review\\`、`src\\`、`tests\\`、`scripts\\` 下
    被反引号引用出来的文件必须真的在。跑出来的产物（`data\\`、`runs\\`、`reports\\`、
    `logs\\`、`alerts\\`、`research\\`）和两个可以不写的配置文件不算死链，脚本另列。
    """
    broken, absent = checker().dead_links()
    assert broken == [], "死链：" + "；".join(
        f"{path}（{doc} 第 {line} 行）" for doc, path, line in broken
    )
    # 认出的引用数也要有下限：正则写坏了会拿"0 死链"绿过去
    total = len(checker().referenced_paths())
    assert total >= 100, f"只认出 {total} 处文件引用，扫描多半没跑对"


def test_写漏前缀的源码引用要报死链(monkeypatch) -> None:
    """`data/actions.py` 这种写法漏了 `src/quant/`，文件开不了，但它坐在"运行时目录"的前缀里。

    没有 `SOURCE_SUFFIXES` 那条判断，扫描器会把它归进「可以不存在」那一堆，
    于是这一类错引用**永远不出警报**（第 10 轮就是这么漏掉 `R9_fault_matrix.md` 那一处的）。
    """
    mod = checker()
    fake = [
        ("a.md", "data/actions.py", 1),  # src/quant/data/actions.py 真的在 → 死链
        ("a.md", "docs/这个文件不存在.md", 2),  # 常规死链
        ("a.md", "runs/daily/20261124_162219.json", 3),  # 跑出来的产物 → 不算
        ("a.md", "data/没有这个文件.py", 4),  # 前缀像源码但别名不存在 → 只能算「当前没有」
    ]
    monkeypatch.setattr(mod, "referenced_paths", lambda: fake)
    broken, absent = mod.dead_links()
    assert [path for _, path, _ in broken] == ["data/actions.py", "docs/这个文件不存在.md"]
    assert [path for _, path, _ in absent] == [
        "runs/daily/20261124_162219.json",
        "data/没有这个文件.py",
    ]


def test_inference_那一节写的是能照着用的话() -> None:
    """光进命令表不算补上：这一节必须回答"什么时候跑、跑什么、结果在哪、怎么读"。"""
    text = MANUAL.read_text(encoding="utf-8")
    start = text.find("### 这个结论有多可信")
    assert start != -1, "手册里要有 `inference` 的专门小节，不能只在第 7 节的表里挂个名"
    section = text[start : start + 3000]
    for needle in (
        "inference --list",  # 先能看见有哪些网格
        "grid_returns_",  # 输入是谁产的
        "60 个交易日",  # 数据不足会拒，不给半份报告
        "--unseal",  # 封存期那道门
        "runs\\inference_",  # 报告落在哪
        "n_trials_total",  # DSR 折扣的口径要说清取全部试验数
    ):
        assert needle in section, f"`inference` 那一节没写「{needle}」"
    assert "config\\research.toml" in section, "推断口径由研究规程事先写定，这一句不能丢"

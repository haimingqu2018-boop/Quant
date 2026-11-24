"""第 10 轮遗留项 3：`docs/撮合规则.md` 第 4.1 节的理由码表与两边代码不许漂。

「这笔为什么没成交」这句话，引擎写在 `rejected` 里、参考实现写在 `Day.deferred` 里，
两边各说各的口径时，报表按原因汇总和引擎对账都会各说各话。这一轮先把码定下来（只定文档口径，
不把码写进记录，理由见该节末尾的口径说明），然后由本文件把表和代码锁在一起：

- 表里每段抄录的中文，都要在 `simulator.py` 里找得到（改措辞必须同时改表）；
- `simulator.py` 里每处产生理由的字符串，静态片段都要在表里出现（新增一种不成交原因必须加行）；
- 参考实现给出的 `deferred` 码集合与表第三列不差一个。

方向二的提取靠正则，所以另外钉了一个下限：真从 `simulator.py` 里抓到不少于 15 处，
防止哪天写法变了、正则一条没命中还以为「没有可漂的」。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "撮合规则.md"
SIMULATOR = ROOT / "src" / "quant" / "backtest" / "simulator.py"
REFERENCE = ROOT / "tests" / "r9_reference.py"

DOTS = "…"  # 表里代表代码插值的省略号
PUNCT = "（）()、，。；;：:「」 ,×"


@lru_cache(maxsize=1)
def section() -> str:
    text = DOC.read_text(encoding="utf-8")
    start = text.index("### 4.1 理由码")
    end = text.index("\n## ", start)
    return text[start:end]


@lru_cache(maxsize=1)
def table_rows() -> list[dict[str, str]]:
    rows = []
    for line in section().splitlines():
        line = line.strip()
        if not line.startswith("|") or line.startswith("| ---"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 5 or cells[0] == "码":
            continue
        rows.append(
            {
                "code": cells[0].strip("`"),
                "engine": cells[1].strip("`"),
                "reference": cells[2].strip("`"),
                "meaning": cells[3],
                "then": cells[4],
            }
        )  # fmt: skip
    assert len(rows) >= 15, f"表只解析出 {len(rows)} 行，解析方式或表结构出问题了"
    return rows


def fragments(text: str, *, keep_punctuation: bool) -> list[str]:
    """把带插值占位的文案切成静态片段；空片段和纯标点丢掉。"""
    parts = text.split(DOTS) if not keep_punctuation else re.split(r"\{[^{}]*\}", text)
    out = []
    for part in parts:
        if keep_punctuation:
            if part:
                out.append(part)
            continue
        bare = part.strip(PUNCT)
        if bare:
            out.append(bare)
    return out


def test_码表本身成形():
    rows = table_rows()
    codes = [row["code"] for row in rows]
    assert len(set(codes)) == len(codes), f"码重复：{sorted(codes)}"
    assert all(re.fullmatch(r"[a-z_]+", code) for code in codes), codes
    for row in rows:
        assert row["engine"], f"{row['code']} 没抄引擎的理由原文"
        assert row["meaning"] and row["then"], f"{row['code']} 的含义或处置栏是空的"


def test_表里抄的理由在引擎里找得到():
    source = SIMULATOR.read_text(encoding="utf-8")
    bad = {
        row["code"]: [frag for frag in fragments(row["engine"], keep_punctuation=False)
                      if frag not in source]
        for row in table_rows()
    }  # fmt: skip
    bad = {code: frags for code, frags in bad.items() if frags}
    assert not bad, f"表里的措辞和 simulator.py 对不上（改代码要同步改表）：{bad}"


@lru_cache(maxsize=1)
def engine_reason_literals() -> list[str]:
    """引擎里所有直接写进记录的中文（`defer("…")` 与 `"reason": "…"` 两种写法）。"""
    source = SIMULATOR.read_text(encoding="utf-8")
    found = re.findall(r'(?:defer\(|"reason":\s*)(f?)"((?:[^"\\]|\\.)*)"', source)
    assert len(found) >= 15, f"只从 simulator.py 抓到 {len(found)} 处理由文案，提取正则失效了"
    return [text for _prefix, text in found]


def test_引擎里的每处理由都在表里():
    text = section()
    missing = []
    for literal in engine_reason_literals():
        missing += [frag for frag in fragments(literal, keep_punctuation=True) if frag not in text]
    assert not missing, f"引擎新增了「为什么没成交」的说法，表里没有对应的行：{missing}"


def test_参考实现的码与表第三列不差一个():
    source = REFERENCE.read_text(encoding="utf-8")
    used = set(re.findall(r'f"([a-z_]+)/\{', source))
    documented = {
        row["reference"].split("/")[0] for row in table_rows() if row["reference"] not in ("—", "", "-")
    }  # fmt: skip
    assert used, "没能从 r9_reference.py 里提取到 deferred 码，提取正则失效了"
    assert used == documented, (
        f"只有代码有：{sorted(used - documented)}；只有表里有：{sorted(documented - used)}"
    )

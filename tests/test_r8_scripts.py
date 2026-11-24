"""第 8 轮 §4：两段调度脚本（`scripts\\pre_market.ps1`、`register_task.ps1`）的静态契约。

这里只钉三件事，全部是**不碰系统**的检查：

- 文件存在、内容纯 ASCII（PowerShell 5.1 读无 BOM 的 UTF-8 中文会错码，本仓库踩过）、能被 PowerShell
  自己的解析器读成 0 错误；
- 关键契约写在文本里：盘前脚本调的是只读的 `quant pre-market`、把 `$LASTEXITCODE` 原样 `exit` 出去、
  非交易日不留 `pre_*.log` 只追加 `pre_last.txt`；注册脚本有 pre/post/both 三个分支与固定任务名，
  **不带 `-Phase` 时仍走老的 `QuantDaily` + 18:30**（完成标准第 5 条"既有 -Time 行为不破"）；
- 测试绝不注册、修改、删除、启用或停用任何计划任务。现有 `QuantDaily` 是用户在升级期间手动停用的，
  怎么改由用户决定，所以这一整节只做字符串与解析检查，一次注册调用都不发。

Python 侧的行为（退出码含义、四件检查）由 `tests/test_r8_pre_market.py` 负责，不在本文件重复。
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

PRE_SCRIPT = SCRIPTS / "pre_market.ps1"
REGISTER_SCRIPT = SCRIPTS / "register_task.ps1"
RUN_SCRIPT = SCRIPTS / "run_daily.ps1"

# 动词名由字母拼出来，这样本文件里不会出现可直接执行的调度调用（见最后那节自证）。
SCHEDULING_VERBS = [
    verb + "ScheduledTask" for verb in ("Register-", "Set-", "Unregister-", "Enable-", "Disable-")
]


def _find_powershell() -> str | None:
    """Windows PowerShell 5.1 的绝对路径。

    本机 PATH 里没有 powershell.exe（Task Scheduler 也因为同样的原因找不到过，见注册脚本注释），
    所以按 SystemRoot 拼；拼不到就返回 None，让上层 skip 而不是假绿灯。
    """
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.exists():
        return str(candidate)
    for extra in (r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",):
        if Path(extra).exists():
            return extra
    return None


POWERSHELL = _find_powershell()
needs_powershell = pytest.mark.skipif(
    POWERSHELL is None,
    reason="Windows PowerShell 5.1 not found via SystemRoot; cannot run PSParser check",
)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_comments_and_strings(text: str) -> str:
    """去掉整行注释和字符串字面量，只留"代码骨架"。

    文档里的退注册示例、以及脚本输出的中文措辞都不该被算成"脚本会删任务"，
    所以这一类断言一律在骨架上做。
    """
    lines = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        lines.append(re.sub(r"'[^']*'|\"[^\"]*\"", " ", line))
    return "\n".join(lines)


def _run_powershell(command: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    assert POWERSHELL is not None, "guarded by needs_powershell"
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ps_quote(path: Path) -> str:
    """安全地塞进 PowerShell 单引号字符串。"""
    assert "'" not in str(path), "path with a single quote needs different quoting"
    return f"'{path}'"


def _branch_of(text: str, phase_value: str | None) -> str:
    """取 `if/elseif ($Phase -eq "<value>") { ... }` 那一段花括号内容（嵌套按深度数）。

    phase_value 传 None 表示最后那个不带条件的 `else` 分支（both）。脚本里到处都是
    `$name = if (...) { ... } else { ... }` 这种内联三元，所以必须用带 `elseif` / 行首缩进的
    精确标记，不能只找 "-eq" 或 "} else {"。
    """
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    if phase_value is None:
        marker = "\n} else {"
    elif phase_value == "":
        # ValidateSet 允许空串：老行为走第一条分支，写法是 `if ($Phase -eq "") {`
        marker = 'if ($Phase -eq "") {'
    else:
        marker = f'elseif ($Phase -eq "{phase_value}") {{'
    start = body.find(marker)
    assert start != -1, f"no branch keyed on -Phase {phase_value!r}"
    brace = body.find("{", start + len(marker) - 1)
    assert brace != -1, f"branch for {phase_value!r} has no block"
    depth = 0
    for index in range(brace, len(body)):
        char = body[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return body[brace : index + 1]
    raise AssertionError(f"unbalanced braces after -Phase {phase_value!r}")


# ---------------------------------------------------------------- 存在性与可解析性


@pytest.mark.parametrize(
    "path",
    [PRE_SCRIPT, REGISTER_SCRIPT, RUN_SCRIPT],
    ids=["pre_market", "register_task", "run_daily"],
)
def test_script_files_exist(path: Path):
    assert path.is_file(), f"{path.name} missing"


@pytest.mark.parametrize(
    "path",
    [PRE_SCRIPT, REGISTER_SCRIPT, RUN_SCRIPT],
    ids=["pre_market", "register_task", "run_daily"],
)
def test_scripts_are_pure_ascii(path: Path):
    """逐字节 > 127 检查。PS 5.1 读无 BOM 的 UTF-8 中文会乱码，脚本必须全 ASCII。"""
    raw = path.read_bytes()
    bad = sorted({byte for byte in raw if byte > 0x7F})
    assert not bad, f"{path.name} has non-ASCII bytes: {[hex(b) for b in bad][:5]}"
    assert raw.strip(), f"{path.name} is empty"


@needs_powershell
@pytest.mark.parametrize(
    "path",
    [PRE_SCRIPT, REGISTER_SCRIPT, RUN_SCRIPT],
    ids=["pre_market", "register_task", "run_daily"],
)
def test_scripts_parse_without_errors(path: Path):
    """PSParser::Tokenize 的 errors 计数必须是 0。解析不了的东西谈不上注册成功。"""
    result = _run_powershell(
        "$errs = $null; "
        f"[void][System.Management.Automation.PSParser]::Tokenize((Get-Content -Raw {_ps_quote(path)}), "
        "[ref] $errs); "
        '"errors=" + @($errs).Count'
    )
    out = (result.stdout or "").strip()
    assert result.returncode == 0, f"powershell call failed: {result.stdout} {result.stderr}"
    assert "errors=0" in out, f"{path.name} did not parse cleanly: {out!r} {result.stderr!r}"


@needs_powershell
def test_register_script_param_block_is_valid():
    """用 AST 读出 param() 里的参数名，确认 Phase / Time / PreTime / TaskName 都在。"""
    script = _ps_quote(REGISTER_SCRIPT)
    command = (
        "$tokens = $null; $errors = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile({script}, "
        "[ref] $tokens, [ref] $errors); "
        '"parse_errors=" + @($errors).Count + ";"; '
        "$blocks = @($ast.FindAll({ param($node) "
        "$node -is [System.Management.Automation.Language.ParamBlockAst] }, $true)); "
        "$names = @(); foreach ($b in $blocks) { foreach ($p in $b.Parameters) { "
        '$names += ("[" + $p.Name.VariablePath.UserPath + "]") } }; '
        '"names=" + ($names -join ",")'
    )
    result = _run_powershell(command)
    out = (result.stdout or "").strip()
    assert result.returncode == 0, f"powershell call failed: {result.stdout} {result.stderr}"
    assert "parse_errors=0" in out, f"AST parse reported errors: {out!r} {result.stderr!r}"
    # 方括号包住每个名字：PSParser 在 PS 5.1 上取不到裸名字（返回空串），不能靠它判缺参
    line = next((row for row in out.splitlines() if "names=" in row), "")
    names = [part.strip("[]").lower() for part in line.split("names=", 1)[1].split(",")]
    assert any(names), f"no parameters found via AST, raw output: {out!r}"
    for wanted in ("phase", "time", "pretime", "taskname"):
        assert wanted in names, f"-{wanted} missing from param(), got {names}"


# ---------------------------------------------------------------- pre_market.ps1 契约


def test_pre_market_script_exists_and_calls_the_read_only_command():
    text = _read_text(PRE_SCRIPT)
    assert "pre-market" in text, "must invoke `quant pre-market`"
    assert re.search(r"\$arguments\s*=\s*@\(\s*" + re.escape('"pre-market"') + r"\s*\)", text), (
        "argument array must start with the literal 'pre-market'"
    )


def test_pre_market_script_passes_the_exit_code_through():
    """退出码是这个脚本唯一的产出通道：0 = 不用人管，1 = 要人管。"""
    text = _read_text(PRE_SCRIPT)
    assert "$LASTEXITCODE" in text, "must capture quant's exit code"
    assert re.search(r"^\s*exit\s+\$code\s*$", text, re.MULTILINE), "must end with `exit $code`"
    assert re.search(r"\$code\s*=\s*\$LASTEXITCODE", text), "$code must come from $LASTEXITCODE"


def test_pre_market_script_does_not_run_the_daily_pipeline():
    """盘前只查不动手：不许顺手把 run-daily 跑起来（那会出清单、撮合、记账）。"""
    text = _read_text(PRE_SCRIPT)
    assert "run-daily" not in text
    assert "run_daily" not in text, "pre_market.ps1 must not reference the post-close script"


def test_pre_market_script_writes_logs_under_logs_daily_with_the_agreed_names():
    text = _read_text(PRE_SCRIPT)
    assert "logs\\daily" in text, "log directory must be logs\\daily"
    assert "pre_$stamp.log" in text, "per-run log name must be pre_<yyyyMMdd_HHmmss>.log"
    assert "pre_last.txt" in text, "quiet case must leave one timestamp line in pre_last.txt"


def test_pre_market_log_rule_is_documented_in_the_script():
    """规则要和文档/测试一致，所以直接钉在脚本头注释里，别只存在于口头约定。"""
    head = "\n".join(_read_text(PRE_SCRIPT).splitlines()[:24])
    assert "LOG RULE" in head
    assert "NO pre_*.log" in head, "non-trading-day rule: no per-run log file"
    assert "pre_last.txt" in head


def test_pre_market_quiet_branch_decides_before_calling_quant():
    """非交易日那条分支必须在调 quant 之前判完，否则日志噪音已经写下去了。"""
    text = _read_text(PRE_SCRIPT)
    quiet = text.find("not $isTradingDay")
    call = text.find("& $quant")
    assert quiet != -1 and call != -1, "quiet branch or the quant call is missing"
    assert quiet < call, "the trading-day decision must happen before `& $quant ...`"
    assert "$dayText" in text[:quiet], "the decision must use the date it was given"


def test_pre_market_calendar_probe_uses_the_project_calendar():
    """是不是交易日要用项目自己的日历，并且区分"日历没延伸到这天"和"这天放假"。"""
    text = _read_text(PRE_SCRIPT)
    assert "from quant.data import calendar" in text
    assert "require_covered" in text, "an expired calendar must not read as 'holiday'"
    assert "is_trading_day" in text


def test_pre_market_never_touches_task_scheduler():
    """调度是 register_task.ps1 的事；盘前脚本自己绝不注册任何东西。"""
    skeleton = _strip_comments_and_strings(_read_text(PRE_SCRIPT))
    for verb in SCHEDULING_VERBS:
        assert verb not in skeleton, f"pre_market.ps1 must not reference {verb}"


def test_pre_market_does_not_hide_a_probe_failure_as_a_holiday():
    """探针输出只有整段是一个 no 才算放假；崩溃/未知一律当交易日处理，保证留日志。"""
    text = _read_text(PRE_SCRIPT)
    assert re.search(r"\$answer\.Trim\(\)\.ToLower\(\)\s*-ne\s*\"no\"", text), (
        'quiet decision must compare the whole trimmed answer against exactly "no"'
    )


# ---------------------------------------------------------------- register_task.ps1 契约


def test_register_script_has_the_two_new_task_names():
    text = _read_text(REGISTER_SCRIPT)
    assert "QuantDailyPre" in text
    assert "QuantDailyPost" in text


def test_register_script_declares_phase_parameter():
    text = _read_text(REGISTER_SCRIPT)
    assert re.search(r"\[string\]\$Phase\b", text), "param() must declare $Phase"
    assert re.search(r'"pre",\s*"post",\s*"both"', text), "ValidateSet must list pre/post/both"


def test_register_script_default_phase_still_registers_the_legacy_task():
    """完成标准第 5 条：不写 -Phase 时行为与升级前完全一致——任务名仍是 QuantDaily。"""
    text = _read_text(REGISTER_SCRIPT)
    assert re.search(r'\[string\]\$Phase\s*=\s*""', text), (
        "empty string must stay the default Phase"
    )
    chunk = _branch_of(text, "")
    assert '"QuantDaily"' in chunk, "legacy branch must still use the QuantDaily task name"
    assert "run_daily.ps1" in chunk, "legacy branch must still run run_daily.ps1"


def test_register_script_keeps_the_time_parameter_default():
    """老脚本 `-Time` 的含义与默认值不变（18:30 收盘后），盘前时间另给一个参数。"""
    text = _read_text(REGISTER_SCRIPT)
    assert '[string]$Time = "18:30"' in text, "-Time default must stay 18:30"
    assert '[string]$PreTime = "09:05"' in text, "-PreTime carries the 09:05 pre-market default"
    # 老的调用方式 `register_task.ps1 -Time "19:00"` 走的还是那条分支，改的只是盘后时间
    assert "$At" in text and "-At $Time" in text, "-Time must feed the post-close trigger"


def test_register_script_maps_each_phase_to_its_script():
    text = _read_text(REGISTER_SCRIPT)
    assert "pre_market.ps1" in _branch_of(text, "pre")
    assert "run_daily.ps1" in _branch_of(text, "post")
    both = _branch_of(text, None)
    assert "pre_market.ps1" in both and "run_daily.ps1" in both, "both = two tasks"
    assert "QuantDailyPre" in _branch_of(text, "pre"), "pre keeps the fixed task name"
    assert "QuantDailyPost" in _branch_of(text, "post"), "post keeps the fixed task name"


def test_register_script_only_creates_tasks_it_is_asked_for():
    """只许注册被点名的任务：骨架里除了 Register 那一个，别的调度 cmdlet 一个都不许出现。

    注释里的退注册指引是给人看的（尤其是不许动老的 QuantDaily），不算调用，所以断言在骨架上做。
    """
    skeleton = _strip_comments_and_strings(_read_text(REGISTER_SCRIPT))
    register_verb = SCHEDULING_VERBS[0]
    assert register_verb in skeleton, "the script must actually register something"
    for verb in SCHEDULING_VERBS[1:]:
        assert verb not in skeleton, (
            f"register_task.ps1 must not call {verb} - retiring a task is the user's call"
        )


def test_no_test_here_runs_a_scheduling_cmdlet():
    """自证：本文件不执行任何调度相关 cmdlet，计划任务归用户管。

    动词名由字母拼出来（见模块顶部），检查时再剥掉所有字符串字面量，
    所以断言的是"没有可执行的调度调用"，不是"没出现过这个词"。
    """
    source = Path(__file__).read_text(encoding="utf-8")
    skeleton = _strip_comments_and_strings(source)
    for verb in SCHEDULING_VERBS:
        assert verb not in skeleton, f"{verb} must never appear in executable test code"


# ---------------------------------------------------------------- run_daily.ps1 保持原样


def test_run_daily_script_is_untouched_by_this_round():
    """盘后脚本已经在跑，本轮只引用不修改：它的调用口径必须还是 run-daily。"""
    text = _read_text(RUN_SCRIPT)
    assert '"run-daily"' in text
    assert "logs\\daily" in text and "run_$stamp.log" in text
    assert re.search(r"^\s*exit\s+\$code\s*$", text, re.MULTILINE)

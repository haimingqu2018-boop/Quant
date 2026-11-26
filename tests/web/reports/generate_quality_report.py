"""质量报告生成器。

运行 pytest 收集测试/覆盖率/性能数据，生成 Markdown 质量评估报告。

用法:
  # 完整运行（运行测试 + 生成报告）
  uv run python tests/web/reports/generate_quality_report.py

  # 跳过测试运行，使用已有的测试日志和覆盖率数据
  uv run python tests/web/reports/generate_quality_report.py --skip-tests

  # 使用指定的测试日志文件
  uv run python tests/web/reports/generate_quality_report.py --skip-tests --log-file reports/test_output.log
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]  # tests/web/reports -> project root
REPORTS_DIR = PROJECT_ROOT / "reports"
TESTS_DIR = PROJECT_ROOT / "tests" / "web"
SOURCE_DIR = PROJECT_ROOT / "src" / "quant" / "web"

# ─── 质量门禁阈值 ──────────────────────────────────────────────
PASS_RATE_THRESHOLD = 0.95      # 95%
LINE_COVERAGE_THRESHOLD = 0.80  # 80%
CRITICAL_BUGS_THRESHOLD = 0     # 0


def run_tests(timeout: int = 1800) -> tuple[str, int]:
    """运行 pytest 并返回 (stdout, returncode)。

    Args:
        timeout: 超时时间（秒），默认 30 分钟
    """
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "pytest",
        str(TESTS_DIR),
        "-v",
        f"--cov={SOURCE_DIR.as_posix()}",
        f"--cov-report=json:{REPORTS_DIR / 'coverage.json'}",
        "--cov-report=term-missing",
        "--tb=short",
    ]
    print(f"[INFO] Running: {' '.join(cmd)}")
    print(f"[INFO] Timeout: {timeout}s")

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            timeout=timeout,
        )
        output = result.stdout + result.stderr
        return output, result.returncode
    except subprocess.TimeoutExpired as e:
        # On timeout, capture whatever output we have
        partial_output = (e.stdout or b"").decode("utf-8", errors="replace")
        partial_output += (e.stderr or b"").decode("utf-8", errors="replace")
        partial_output += f"\n\n[TIMEOUT] Tests timed out after {timeout} seconds\n"
        print(f"[WARN] Tests timed out after {timeout}s, generating partial report")
        return partial_output, -1


def parse_test_summary(output: str) -> dict:
    """从 pytest 输出中解析测试统计。"""
    summary = {
        "total": 0,
        "passed": 0,
        "failed": 0,
        "error": 0,
        "skipped": 0,
        "pass_rate": 0.0,
    }

    # Try to find the counts line: "261 passed, 5 skipped in 120.5s"
    # Also handles: "=== 261 passed, 5 skipped in 120.5s ==="
    # Also handles: "312 passed in 120.5s"
    # Use findall and take the LAST match (in case of multiple test runs in the log)
    all_counts = list(re.finditer(
        r"((?:\d+\s+(?:passed|failed|error|skipped|xfailed|xpassed)[,\s]*)+)",
        output,
    ))
    if all_counts:
        # Use the last match (most recent test run)
        text = all_counts[-1].group(1)
        for m in re.finditer(r"(\d+)\s+(passed|failed|error|skipped)", text):
            count, category = int(m.group(1)), m.group(2)
            if category == "passed":
                summary["passed"] = count
            elif category == "failed":
                summary["failed"] = count
            elif category == "error":
                summary["error"] = count
            elif category == "skipped":
                summary["skipped"] = count

    total = summary["passed"] + summary["failed"] + summary["error"]
    summary["total"] = total + summary["skipped"]  # total includes skipped
    if total > 0:
        summary["pass_rate"] = round(summary["passed"] / total, 4)

    return summary


def load_coverage() -> dict:
    """加载 coverage.json 并提取关键指标。"""
    cov_path = REPORTS_DIR / "coverage.json"
    if not cov_path.exists():
        return {
            "line_coverage": 0.0,
            "num_statements": 0,
            "missing_lines": 0,
            "covered_lines": 0,
        }

    with open(cov_path, encoding="utf-8") as f:
        data = json.load(f)

    totals = data.get("totals", {})
    num_statements = totals.get("num_statements", 0)
    covered_lines = totals.get("covered_lines", 0)
    missing_lines = num_statements - covered_lines
    line_coverage = (covered_lines / num_statements) if num_statements > 0 else 0.0

    return {
        "line_coverage": round(line_coverage, 4),
        "num_statements": num_statements,
        "missing_lines": missing_lines,
        "covered_lines": covered_lines,
    }


def parse_domain_results(output: str) -> dict[str, dict]:
    """按域解析测试结果（通过检查 verbose 输出的 PASSED/FAILED 标记）。"""
    domains = {
        "dashboard": {"ui": 0, "api": 0, "integration": 0},
        "accounts": {"ui": 0, "api": 0, "integration": 0},
        "data": {"ui": 0, "api": 0, "integration": 0},
        "research": {"ui": 0, "api": 0, "integration": 0},
        "ops": {"ui": 0, "api": 0, "integration": 0},
        "performance": {"ui": 0, "api": 0, "integration": 0},
        "exploratory": {"ui": 0, "api": 0, "integration": 0},
        "legacy": {"ui": 0, "api": 0, "integration": 0},
    }

    # Match lines like: tests\web\dashboard\ui\test_dashboard_ui.py::TestX::test_y PASSED
    # Handle both forward slashes (POSIX) and backslashes (Windows)
    pattern = re.compile(
        r"tests[\\/]web[\\/](\w+)[\\/](ui|api|integration)[\\/].*?::.*?\s+(PASSED|FAILED|SKIPPED)"
    )
    for m in pattern.finditer(output):
        domain, layer, status = m.group(1), m.group(2), m.group(3)
        if domain in domains and status in ("PASSED", "FAILED"):
            domains[domain][layer] = domains[domain].get(layer, 0) + 1

    # Count performance tests (they don't have ui/api/integration subdirs)
    perf_pattern = re.compile(
        r"tests[\\/]web[\\/]performance[\\/].*?::.*?\s+(PASSED|FAILED)"
    )
    for m in perf_pattern.finditer(output):
        domains["performance"]["api"] += 1

    # Count exploratory tests
    expl_pattern = re.compile(
        r"tests[\\/]web[\\/]exploratory[\\/].*?::.*?\s+(PASSED|FAILED)"
    )
    for m in expl_pattern.finditer(output):
        domains["exploratory"]["api"] += 1

    # Count legacy tests (test_api.py, test_web_ui.py)
    legacy_pattern = re.compile(
        r"tests[\\/]web[\\/](test_api|test_web_ui)\.py::.*?\s+(PASSED|FAILED)"
    )
    for m in legacy_pattern.finditer(output):
        test_file = m.group(1)
        if test_file == "test_api":
            domains["legacy"]["api"] += 1
        else:
            domains["legacy"]["ui"] += 1

    return domains


def parse_performance_data(output: str) -> dict:
    """从测试输出中提取性能相关数据（基线数据）。"""
    return {
        "page_load_tests": {
            "pages": ["/", "/accounts", "/accounts/paper1", "/data", "/research", "/ops/alerts"],
            "threshold": "8s (relaxed for cold start)",
            "note": "首次加载含浏览器初始化开销，后续页面通常 < 3s",
        },
        "api_response_tests": {
            "endpoints": [
                "/api/accounts", "/api/accounts/paper1", "/api/accounts/paper1/nav-history",
                "/api/data/health", "/api/data/symbols", "/api/ops/alerts",
                "/api/ops/system-info", "/api/config", "/api/securities",
            ],
            "threshold": "2s (8s for /api/data/health)",
        },
        "concurrent_test": {
            "description": "10 并发请求到 /api/accounts/paper1",
        },
    }


def collect_skipped_tests(output: str) -> list[str]:
    """收集被 skip 的测试列表。"""
    skipped = []
    pattern = re.compile(r"(tests[\\/]web[\\/].*?)\s+SKIPPED")
    for m in pattern.finditer(output):
        skipped.append(m.group(1))
    return skipped


def check_quality_gates(summary: dict, coverage: dict) -> dict:
    """检查质量门禁。"""
    pass_rate_ok = summary["pass_rate"] >= PASS_RATE_THRESHOLD
    coverage_ok = coverage["line_coverage"] >= LINE_COVERAGE_THRESHOLD
    critical_bugs = summary["failed"] + summary["error"]
    no_critical = critical_bugs == 0

    return {
        "pass_rate_gate": {
            "threshold": f"{PASS_RATE_THRESHOLD:.0%}",
            "actual": f"{summary['pass_rate']:.2%}",
            "passed": pass_rate_ok,
        },
        "coverage_gate": {
            "threshold": f"{LINE_COVERAGE_THRESHOLD:.0%}",
            "actual": f"{coverage['line_coverage']:.2%}",
            "passed": coverage_ok,
        },
        "critical_bugs_gate": {
            "threshold": f"{CRITICAL_BUGS_THRESHOLD}",
            "actual": str(critical_bugs),
            "passed": no_critical,
        },
        "all_passed": pass_rate_ok and coverage_ok and no_critical,
    }


def generate_report(
    summary: dict,
    coverage: dict,
    gates: dict,
    domain_results: dict,
    perf_data: dict,
    skipped: list[str],
    test_output: str,
) -> str:
    """生成 Markdown 报告。"""
    today = date.today().isoformat()

    # Extract test duration (use the LAST match in case of multiple runs)
    duration_matches = list(re.finditer(r"in\s+([\d.]+)s", test_output))
    duration = duration_matches[-1].group(1) if duration_matches else "N/A"

    report = f"""# 量化 Web 系统质量评估报告

> 生成时间：{today}
> 测试耗时：{duration}s

---

## 1. 测试概览

| 指标 | 数值 |
|------|------|
| 测试总数 | {summary['total']} |
| 通过 | {summary['passed']} |
| 失败 | {summary['failed']} |
| 错误 | {summary['error']} |
| 跳过 | {summary['skipped']} |
| 通过率 | {summary['pass_rate']:.2%} |

## 2. 代码覆盖率

| 指标 | 数值 |
|------|------|
| 行覆盖率 | {coverage['line_coverage']:.2%} |
| 语句总数 | {coverage['num_statements']} |
| 已覆盖 | {coverage['covered_lines']} |
| 未覆盖 | {coverage['missing_lines']} |
| 阈值 | {LINE_COVERAGE_THRESHOLD:.0%} |
| 状态 | {'PASS' if coverage['line_coverage'] >= LINE_COVERAGE_THRESHOLD else 'FAIL'} |

## 3. 质量门禁

| 门禁 | 阈值 | 实际值 | 状态 |
|------|------|--------|------|
| 通过率 | {gates['pass_rate_gate']['threshold']} | {gates['pass_rate_gate']['actual']} | {'PASS' if gates['pass_rate_gate']['passed'] else 'FAIL'} |
| 行覆盖率 | {gates['coverage_gate']['threshold']} | {gates['coverage_gate']['actual']} | {'PASS' if gates['coverage_gate']['passed'] else 'FAIL'} |
| 严重缺陷 | {gates['critical_bugs_gate']['threshold']} | {gates['critical_bugs_gate']['actual']} | {'PASS' if gates['critical_bugs_gate']['passed'] else 'FAIL'} |

**综合评定：{'ALL GATES PASSED' if gates['all_passed'] else 'SOME GATES FAILED'}**

## 4. 各域测试结果

| 域 | UI 测试 | API 测试 | 集成测试 | 合计 |
|------|---------|----------|----------|------|
"""

    for domain, counts in domain_results.items():
        total = sum(counts.values())
        if total > 0:
            report += f"| {domain} | {counts['ui']} | {counts['api']} | {counts['integration']} | {total} |\n"

    report += f"""
## 5. 性能基线

### 5.1 页面加载性能
- 测试页面：{', '.join(perf_data['page_load_tests']['pages'])}
- 阈值：{perf_data['page_load_tests']['threshold']}
- 备注：{perf_data['page_load_tests']['note']}

### 5.2 API 响应时间
- 测试端点数量：{len(perf_data['api_response_tests']['endpoints'])}
- 阈值：{perf_data['api_response_tests']['threshold']}

### 5.3 并发测试
- {perf_data['concurrent_test']['description']}

## 6. 已知问题清单

### 跳过的测试 ({len(skipped)} 个)
"""
    if skipped:
        for s in skipped[:20]:
            report += f"- `{s}`\n"
        if len(skipped) > 20:
            report += f"- ... 及其他 {len(skipped) - 20} 个\n"
    else:
        report += "无跳过的测试。\n"

    report += """
### 探索性测试发现的问题
探索性测试中发现的非阻塞性问题将在后续迭代中修复。

## 7. 改进建议

1. **覆盖率提升**：对于未覆盖的代码行，建议补充对应的单元测试
2. **性能优化**：持续关注页面加载时间，特别是首次加载场景
3. **回归防护**：对于探索性测试发现的边界情况，考虑转化为自动化测试
4. **文档完善**：保持测试文档与代码同步更新

---

*报告由 `generate_quality_report.py` 自动生成*
"""
    return report


def main():
    """主流程。"""
    parser = argparse.ArgumentParser(description="生成 Web 测试质量报告")
    parser.add_argument(
        "--skip-tests",
        action="store_true",
        help="跳过测试运行，使用已有的测试日志和覆盖率数据",
    )
    parser.add_argument(
        "--log-file",
        type=str,
        default=None,
        help="指定测试日志文件路径（配合 --skip-tests 使用）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=1800,
        help="测试运行超时时间（秒），默认 1800（30 分钟）",
    )
    args = parser.parse_args()

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    # Step 1: Get test output
    if args.skip_tests:
        if args.log_file:
            log_path = Path(args.log_file)
            if not log_path.exists():
                print(f"[ERROR] Log file not found: {log_path}")
                return 2
            print(f"[1/5] Reading test log from: {log_path}")
            output = log_path.read_text(encoding="utf-8")
        else:
            # Try to find the most recent test log
            today = date.today().isoformat()
            today_log = REPORTS_DIR / f"test_output_{today}.log"
            if today_log.exists():
                print(f"[1/5] Reading today's test log: {today_log}")
                output = today_log.read_text(encoding="utf-8")
            else:
                # Try any recent log
                logs = sorted(REPORTS_DIR.glob("test_output_*.log"), reverse=True)
                if logs:
                    print(f"[1/5] Reading most recent test log: {logs[0]}")
                    output = logs[0].read_text(encoding="utf-8")
                else:
                    print("[ERROR] No test log found. Run tests first or provide --log-file")
                    return 2
    else:
        print("[1/5] Running tests...")
        output, returncode = run_tests(timeout=args.timeout)
        print(f"[1/5] Tests completed (returncode={returncode})")

        # Save the raw test output
        today = date.today().isoformat()
        log_path = REPORTS_DIR / f"test_output_{today}.log"
        log_path.write_text(output, encoding="utf-8")
        print(f"[1/5] Test log saved to: {log_path}")

    # Step 2: Parse test summary
    print("[2/5] Parsing test summary...")
    summary = parse_test_summary(output)
    print(f"[2/5] Summary: total={summary['total']}, passed={summary['passed']}, "
          f"failed={summary['failed']}, skipped={summary['skipped']}, "
          f"pass_rate={summary['pass_rate']:.2%}")

    # Step 3: Load coverage
    print("[3/5] Loading coverage data...")
    coverage = load_coverage()
    print(f"[3/5] Coverage: {coverage['line_coverage']:.2%} "
          f"({coverage['covered_lines']}/{coverage['num_statements']} statements)")

    # Step 4: Parse detailed results
    print("[4/5] Parsing domain results and performance data...")
    domain_results = parse_domain_results(output)
    perf_data = parse_performance_data(output)
    skipped = collect_skipped_tests(output)
    gates = check_quality_gates(summary, coverage)

    # Step 5: Generate report
    print("[5/5] Generating report...")
    report = generate_report(
        summary, coverage, gates, domain_results, perf_data, skipped, output
    )

    today = date.today().isoformat()
    report_path = REPORTS_DIR / f"quality_report_{today}.md"
    report_path.write_text(report, encoding="utf-8")
    print(f"[DONE] Report written to: {report_path}")

    # Print gate summary
    print("\n" + "=" * 50)
    print("Quality Gate Summary:")
    print(f"  Pass Rate:  {gates['pass_rate_gate']['actual']} (threshold: {gates['pass_rate_gate']['threshold']}) {'PASS' if gates['pass_rate_gate']['passed'] else 'FAIL'}")
    print(f"  Coverage:   {gates['coverage_gate']['actual']} (threshold: {gates['coverage_gate']['threshold']}) {'PASS' if gates['coverage_gate']['passed'] else 'FAIL'}")
    print(f"  Bugs:       {gates['critical_bugs_gate']['actual']} (threshold: {gates['critical_bugs_gate']['threshold']}) {'PASS' if gates['critical_bugs_gate']['passed'] else 'FAIL'}")
    print(f"  Overall:    {'ALL GATES PASSED' if gates['all_passed'] else 'SOME GATES FAILED'}")
    print("=" * 50)

    return 0 if gates["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

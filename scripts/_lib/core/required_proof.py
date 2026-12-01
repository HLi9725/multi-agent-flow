# -*- coding: utf-8 -*-
"""冻结验收条件到必测套件的映射，并用收集数、执行数而不是退出码下结论。"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence


_COLLECTED = re.compile(r"(?i)collected\s+(\d+)\s+items?")
_NO_TESTS = re.compile(r"(?i)\bno tests (?:ran|found)\b")
_COUNT = {
    "passed": re.compile(r"(?i)\b(\d+)\s+passed\b"),
    "failed": re.compile(r"(?i)\b(\d+)\s+failed\b"),
    "errors": re.compile(r"(?i)\b(\d+)\s+errors?\b"),
    "skipped": re.compile(r"(?i)\b(\d+)\s+skipped\b"),
}
_COMPILE = re.compile(
    r"(?i)(SyntaxError|IndentationError|CompilationError|errors during collection|"
    r"error: compilation|could not compile|failed to compile|compilation failed|"
    r"build failed|BUILD FAILURE|error TS\d+|error\[[A-Z]\d+\])"
)
_MAVEN = re.compile(
    r"(?i)Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)"
)
_JEST = re.compile(r"(?im)^Tests:\s*(.+)$")
_VITEST = re.compile(r"(?im)^\s*Tests\s+(?!run\b)(.+)$")
_GO_CASE = re.compile(r"(?m)^--- (PASS|FAIL|SKIP):")
_BUILD = re.compile(
    r"(?i)(?:^|[;&|]\s*)(?:npm|pnpm|yarn|bun)(?:\.cmd)?\s+(?:run\s+)?build\b"
    r"|\b(?:tsc|go\s+build|cargo\s+build|dotnet\s+build)\b"
    r"|\bmvn(?:\.cmd)?\b[^\n]*\b(?:compile|package)\b"
)
_TESTISH = re.compile(
    r"(?i)\b(?:pytest|vitest|jest|go\s+test|mvn(?:\.cmd)?\s+test|unittest)\b"
    r"|(?:^|[;&|]\s*)(?:npm|pnpm|yarn|bun)(?:\.cmd)?\s+(?:run\s+)?test\b"
)


def _last_int(pattern: re.Pattern, text: str) -> Optional[int]:
    found = pattern.findall(text or "")
    if not found:
        return None
    return int(found[-1])


def _labeled_counts(body: str) -> Dict[str, int]:
    found: Dict[str, int] = {}
    for name, pattern in _COUNT.items():
        value = _last_int(pattern, body)
        if value is not None:
            found[name] = value
    return found


def is_build_command(suite_id: str) -> bool:
    """构建命令只看退出码和编译错误，不要求 collected/executed。"""
    text = suite_id or ""
    if _TESTISH.search(text):
        return False
    return bool(_BUILD.search(text))


def parse_suite_counts(output: str) -> Dict[str, Any]:
    """从 pytest / Vitest / Jest / Go / Maven 输出读取计数。解析不到不把缺测当成 0。"""
    text = output or ""
    counts: Dict[str, Optional[int]] = {name: _last_int(pattern, text) for name, pattern in _COUNT.items()}
    collected = _last_int(_COLLECTED, text)
    if _NO_TESTS.search(text):
        collected = 0
    maven = list(_MAVEN.finditer(text))
    go_cases = _GO_CASE.findall(text)
    jest = list(_JEST.finditer(text))
    vitest = list(_VITEST.finditer(text))
    if maven:
        run, failures, errors, skipped = (int(item) for item in maven[-1].groups())
        counts = {
            "passed": max(0, run - failures - errors - skipped),
            "failed": failures,
            "errors": errors,
            "skipped": skipped,
        }
        collected = run
    elif go_cases:
        passed = sum(1 for kind in go_cases if kind == "PASS")
        failed = sum(1 for kind in go_cases if kind == "FAIL")
        skipped = sum(1 for kind in go_cases if kind == "SKIP")
        counts = {"passed": passed, "failed": failed, "errors": 0, "skipped": skipped}
        collected = passed + failed + skipped
    elif jest:
        body = jest[-1].group(1)
        labeled = _labeled_counts(body)
        if labeled:
            counts = labeled
        total = _last_int(re.compile(r"(?i)(\d+)\s+total\b"), body)
        if total is not None:
            collected = total
    elif vitest:
        body = vitest[-1].group(1)
        labeled = _labeled_counts(body)
        if labeled:
            counts = labeled
        totals = re.findall(r"\((\d+)\)", body)
        if totals:
            collected = int(totals[-1])
        elif collected is None and labeled:
            collected = sum(int(labeled.get(name) or 0) for name in ("passed", "failed", "errors", "skipped"))
    executed_parts = [counts[name] for name in ("passed", "failed", "errors") if counts.get(name) is not None]
    executed = sum(executed_parts) if executed_parts else None
    if collected is None and executed is not None:
        collected = executed + int(counts.get("skipped") or 0)
    return {
        "collected": collected,
        "executed": executed,
        "compile_failed": bool(_COMPILE.search(text)),
        "counts": {key: value for key, value in counts.items() if value is not None},
    }


def freeze_required_proof(
    criterion_ids: Sequence[str],
    commands: Sequence[str],
    optional_offline: Iterable[str] = (),
    *,
    candidate_commit: str = "",
) -> Dict[str, Any]:
    """测试开始前冻结：验收条件 → 必测套件 → 是否允许离线跳过。"""
    optional = set(optional_offline)
    suites: List[Dict[str, Any]] = []
    for command in commands:
        text = str(command)
        if text.startswith("git diff --check"):
            continue
        offline = text in optional or text.startswith("optional-offline:")
        suites.append({
            "suite_id": text,
            "criterion_ids": list(criterion_ids),
            "required": not offline,
            "optional_offline": offline,
        })
    return {
        "candidate_commit": candidate_commit,
        "criterion_ids": list(criterion_ids),
        "suites": suites,
    }


def _observed(item: Mapping[str, Any]) -> Dict[str, Any]:
    collected = item.get("collected")
    executed = item.get("executed")
    parsed = parse_suite_counts(str(item.get("output") or item.get("summary") or ""))
    if collected is None:
        collected = parsed["collected"]
    if executed is None:
        executed = parsed["executed"]
    failed = (item.get("counts") or {}).get("failed", item.get("failed"))
    errors = (item.get("counts") or {}).get("errors", item.get("errors"))
    if failed is None:
        failed = parsed["counts"].get("failed")
    if errors is None:
        errors = parsed["counts"].get("errors")
    return {
        "suite_id": str(item.get("suite_id") or item.get("command") or ""),
        "exit_code": item.get("exit_code"),
        "collected": collected,
        "executed": executed,
        "compile_failed": bool(item.get("compile_failed")) or bool(parsed["compile_failed"]),
        "failed": failed,
        "errors": errors,
    }


def judge_required_proof(
    frozen: Mapping[str, Any],
    observations: Sequence[Mapping[str, Any]],
    *,
    candidate_commit: str,
    reviewer_passed: bool = False,
    pm_summary: str = "",
    frontend_passed: bool = False,
) -> Dict[str, Any]:
    """核对候选、收集数和执行数。审查通过、前端全绿和总结文本不能代替必测项。"""
    del reviewer_passed, pm_summary, frontend_passed
    reasons: List[str] = []
    expected = str(frozen.get("candidate_commit") or "")
    if expected and expected != candidate_commit:
        reasons.append("候选标识与冻结契约不一致")
    seen = {_observed(item)["suite_id"]: _observed(item) for item in observations}
    for suite in frozen.get("suites") or []:
        if suite.get("optional_offline"):
            continue
        suite_id = str(suite.get("suite_id") or "")
        observed = seen.get(suite_id)
        if observed is None:
            reasons.append(f"必测套件未运行: {suite_id}")
            continue
        collected = observed["collected"]
        executed = observed["executed"]
        exit_code = observed["exit_code"]
        if is_build_command(suite_id):
            if observed["compile_failed"] or exit_code not in (None, 0):
                reasons.append(f"构建失败: {suite_id}")
            continue
        if exit_code not in (None, 0):
            reasons.append(f"必测项退出码非零: {suite_id}")
        if observed["compile_failed"] and (executed in (0, None) or collected in (0, None)):
            reasons.append(f"编译或收集失败导致目标测试未运行: {suite_id}")
            continue
        if collected is None or executed is None:
            reasons.append(f"必测项缺少收集数或执行数: {suite_id}")
            continue
        if collected <= 0 or executed <= 0:
            reasons.append(f"必测项收集或执行为 0: {suite_id}")
            continue
        failed = int(observed.get("failed") or 0)
        errors = int(observed.get("errors") or 0)
        if failed or errors:
            reasons.append(f"必测项存在失败: {suite_id}")
    return {
        "allowed": not reasons,
        "reasons": reasons,
        "candidate_commit": candidate_commit,
        "collected": {key: value["collected"] for key, value in seen.items()},
        "executed": {key: value["executed"] for key, value in seen.items()},
    }

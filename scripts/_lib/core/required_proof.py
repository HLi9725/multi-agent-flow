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
    r"error: compilation|could not compile)"
)


def _last_int(pattern: re.Pattern, text: str) -> Optional[int]:
    found = pattern.findall(text or "")
    if not found:
        return None
    return int(found[-1])


def parse_suite_counts(output: str) -> Dict[str, Any]:
    """从 pytest 风格输出读取 collected / executed。解析不到不把缺测当成 0。"""
    text = output or ""
    counts = {name: _last_int(pattern, text) for name, pattern in _COUNT.items()}
    collected = _last_int(_COLLECTED, text)
    if _NO_TESTS.search(text):
        collected = 0
    executed_parts = [counts[name] for name in ("passed", "failed", "errors") if counts[name] is not None]
    executed = sum(executed_parts) if executed_parts else None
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
    if collected is None or executed is None:
        parsed = parse_suite_counts(str(item.get("output") or item.get("summary") or ""))
        if collected is None:
            collected = parsed["collected"]
        if executed is None:
            executed = parsed["executed"]
    return {
        "suite_id": str(item.get("suite_id") or item.get("command") or ""),
        "exit_code": item.get("exit_code"),
        "collected": collected,
        "executed": executed,
        "compile_failed": bool(item.get("compile_failed")),
        "failed": (item.get("counts") or {}).get("failed", item.get("failed")),
        "errors": (item.get("counts") or {}).get("errors", item.get("errors")),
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

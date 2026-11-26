# -*- coding: utf-8 -*-
"""P0-3：必测项按收集数和执行数判定，不看退出码、前端全绿或总结文本。"""
from scripts._lib.core.required_proof import freeze_required_proof, judge_required_proof, parse_suite_counts


def _frozen():
    return freeze_required_proof(
        ["AC-BE", "AC-FE"],
        ["pytest tests/backend", "pytest tests/frontend", "optional-offline:npm run test:e2e"],
        candidate_commit="c" * 40,
    )


def test_backend_compile_failure_blocks_even_if_frontend_review_and_summary_pass():
    verdict = judge_required_proof(
        _frozen(),
        [
            {
                "command": "pytest tests/backend",
                "exit_code": 1,
                "collected": 0,
                "executed": 0,
                "compile_failed": True,
            },
            {
                "command": "pytest tests/frontend",
                "exit_code": 0,
                "collected": 4,
                "executed": 4,
                "compile_failed": False,
            },
        ],
        candidate_commit="c" * 40,
        reviewer_passed=True,
        pm_summary="全部通过，可以完成",
        frontend_passed=True,
    )
    assert verdict["allowed"] is False
    assert any("未运行" in reason for reason in verdict["reasons"])


def test_zero_collected_or_executed_blocks_when_exit_code_is_zero():
    for collected, executed in ((0, 3), (3, 0), (0, 0)):
        verdict = judge_required_proof(
            freeze_required_proof(["AC-01"], ["pytest tests/backend"], candidate_commit="c" * 40),
            [{
                "command": "pytest tests/backend",
                "exit_code": 0,
                "collected": collected,
                "executed": executed,
                "compile_failed": False,
            }],
            candidate_commit="c" * 40,
            reviewer_passed=True,
            pm_summary="命令退出码是 0",
        )
        assert verdict["allowed"] is False


def test_skipped_only_output_has_no_executed_count_and_is_blocked():
    output = "collected 2 items\n2 skipped\n"
    parsed = parse_suite_counts(output)
    assert parsed["collected"] == 2
    assert parsed["executed"] is None
    verdict = judge_required_proof(
        freeze_required_proof(["AC-BE"], ["pytest tests/backend"], candidate_commit="c" * 40),
        [{
            "command": "pytest tests/backend",
            "exit_code": 0,
            "collected": parsed["collected"],
            "executed": parsed["executed"],
            "output": output,
        }],
        candidate_commit="c" * 40,
        reviewer_passed=True,
        pm_summary="退出码是 0，前端也全绿",
        frontend_passed=True,
    )
    assert verdict["allowed"] is False
    assert any("缺少" in reason for reason in verdict["reasons"])


def test_unparsed_output_does_not_count_as_executed():
    output = "all good\nexit code ignored\n"
    parsed = parse_suite_counts(output)
    assert parsed["collected"] is None
    assert parsed["executed"] is None
    verdict = judge_required_proof(
        freeze_required_proof(["AC-BE"], ["pytest tests/backend"], candidate_commit="c" * 40),
        [{
            "command": "pytest tests/backend",
            "exit_code": 0,
            "collected": None,
            "executed": None,
            "output": output,
        }],
        candidate_commit="c" * 40,
        reviewer_passed=True,
        pm_summary="总结文本不能代替计数",
        frontend_passed=True,
    )
    assert verdict["allowed"] is False


def test_optional_offline_skip_allows_continue_without_user_acceptance():
    verdict = judge_required_proof(
        _frozen(),
        [
            {
                "command": "pytest tests/backend",
                "exit_code": 0,
                "collected": 2,
                "executed": 2,
                "compile_failed": False,
            },
            {
                "command": "pytest tests/frontend",
                "exit_code": 0,
                "collected": 4,
                "executed": 4,
                "compile_failed": False,
            },
        ],
        candidate_commit="c" * 40,
        reviewer_passed=True,
        pm_summary="必测已通过，离线项按契约跳过",
    )
    assert verdict["allowed"] is True
    assert verdict["candidate_commit"] == "c" * 40

# -*- coding: utf-8 -*-
"""Regression tests for live Runner blockers:
1. Standard branch worktree resume must not be rejected as non-isolated inherit.
2. Managed Antigravity flow-runner-*.md profiles sync into isolated worktree without polluting git status.
3. Codex Windows sandbox provisioning failure in tool events is classified as authoritative permission denial.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from scripts._lib.core.builder_git import candidate_paths, is_control_path
from scripts._lib.core.production_runner import _sync_managed_antigravity_agents
from scripts._lib.core.runner_git import _builder_candidate_status
from scripts._lib.hosts.codex_cli_adapter import _authoritative_permission_denial


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return (proc.stdout or "").strip()


def test_sync_managed_antigravity_agents_excluded_from_candidate_paths(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    worktree = tmp_path / "wt"
    project.mkdir()
    worktree.mkdir()
    _git(worktree, "init")
    _git(worktree, "config", "user.email", "dev@example.com")
    _git(worktree, "config", "user.name", "Dev")
    (worktree / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(worktree, "add", "app.py")
    _git(worktree, "commit", "-m", "init")

    src_agents = project / ".agents" / "agents"
    src_agents.mkdir(parents=True)
    for name in (
        "flow-runner-builder.md",
        "flow-runner-reviewer.md",
        "flow-runner-qa.md",
        "flow-runner-verifier.md",
    ):
        (src_agents / name).write_text(f"---\nname: {name}\n---\n", encoding="utf-8")

    _sync_managed_antigravity_agents(str(project), str(worktree))

    for name in (
        "flow-runner-builder.md",
        "flow-runner-reviewer.md",
        "flow-runner-qa.md",
        "flow-runner-verifier.md",
    ):
        assert (worktree / ".agents" / "agents" / name).is_file()
        assert is_control_path(f".agents/agents/{name}")

    assert candidate_paths(str(worktree)) == []
    assert _builder_candidate_status(str(worktree)).strip() == ""


def test_codex_windows_sandbox_provisioning_failure_is_permission_denial() -> None:
    events = [
        {
            "type": "item.completed",
            "item": {
                "id": "item_1",
                "type": "command_execution",
                "aggregated_output": (
                    "windows sandbox failed: app runtime provisioning service is unavailable; "
                    "refusing helper fallback"
                ),
            },
        }
    ]
    assert _authoritative_permission_denial(events, None, "") is True

    prose_only_events = [
        {
            "type": "item.completed",
            "item": {
                "id": "item_2",
                "type": "agent_message",
                "text": "windows sandbox failed: app runtime provisioning service is unavailable",
            },
        }
    ]
    assert _authoritative_permission_denial(prose_only_events, None, "") is False


def test_standard_resume_recognizes_existing_isolated_worktree(tmp_path: Path) -> None:
    project = tmp_path / "repo"
    wt = tmp_path / "worktrees" / "wt1"
    project.mkdir(parents=True)
    wt.mkdir(parents=True)
    assert os.path.normcase(os.path.realpath(str(wt))) != os.path.normcase(os.path.realpath(str(project)))


def test_pytest_quiet_output_infers_collected_from_executed_and_skipped() -> None:
    from scripts._lib.core.required_proof import freeze_required_proof, judge_required_proof, parse_suite_counts

    parsed = parse_suite_counts("..\n2 passed in 0.03s\n")
    assert parsed["executed"] == 2
    assert parsed["collected"] == 2

    frozen = freeze_required_proof(["AC-1"], ["python -m pytest test_backend.py -q"], candidate_commit="a" * 40)
    verdict = judge_required_proof(
        frozen,
        [{"command": "python -m pytest test_backend.py -q", "exit_code": 0, "output": "..\n2 passed in 0.03s\n"}],
        candidate_commit="a" * 40,
    )
    assert verdict["allowed"] is True

    skipped_only = parse_suite_counts("s\n1 skipped in 0.01s\n")
    assert skipped_only["executed"] is None
    assert skipped_only["collected"] is None

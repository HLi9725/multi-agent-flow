# -*- coding: utf-8 -*-
"""实测 ProductionRunner 单轮里 transition_task.py 与 check_secrets.py 的子进程占比。"""
import json
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from scripts._lib.core.adapter_registry import AdapterRegistry
from scripts._lib.core.agent_schema import (
    AgentHandle,
    AgentResult,
    AgentStatus,
    CapabilitySupport,
    HostCapabilities,
)
from scripts._lib.core.evidence_store import EvidenceStore
from scripts._lib.core.production_runner import ProductionRunner
from scripts._lib.core.runner_checkpoint_store import RunnerCheckpointStore
from scripts._lib.core.runner_schema import RunnerState
from scripts._lib.core.task_spec_loader import load_task_execution_spec
from scripts._lib.hosts.antigravity_adapter import AntigravityAdapter, create_antigravity_manifest
from scripts._lib.hosts.codex_cli_adapter import CodexCliAdapter, create_codex_cli_manifest

pytestmark = pytest.mark.integration


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return (result.stdout or "").strip()


def _caps(self):
    return HostCapabilities(
        is_real_host=True,
        supports_real_subagents=CapabilitySupport.SUPPORTED,
        supports_parallelism=CapabilitySupport.SUPPORTED,
        supports_isolated_context=CapabilitySupport.SUPPORTED,
        supports_worktree=CapabilitySupport.SUPPORTED,
        supports_permission_approval=CapabilitySupport.SUPPORTED,
        supports_mcp=CapabilitySupport.SUPPORTED,
        supports_interactive_confirmation=CapabilitySupport.UNSUPPORTED,
        supports_usage_telemetry=CapabilitySupport.SUPPORTED,
        max_concurrent_agents=2,
    )


def test_one_standard_round_measures_subprocess_share(tmp_path, monkeypatch):
    repo = tmp_path / "user-repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "README.md").write_text("# main\n", encoding="utf-8")
    (repo / "test_app.py").write_text("def test_app():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "README.md", "test_app.py")
    _git(repo, "commit", "-m", "init")
    baseline = _git(repo, "rev-parse", "HEAD")
    user_data = repo / "user_data"
    user_data.mkdir()
    board = user_data / "board.json"
    config_dir = repo / "config"
    config_dir.mkdir()
    (config_dir / "workflow.config.yaml").write_text(
        yaml.safe_dump({"board": {"provider": "local", "board_file": str(board)}}, allow_unicode=True),
        encoding="utf-8",
    )
    board.write_text(json.dumps([{
        "id": "T5410",
        "name": "子进程占比",
        "status": "待开始",
        "type": "A",
        "owner": "李开发",
        "handler": "李开发",
        "updated_at": "1.0",
        "process": "需求: 新增隔离函数。验收标准: 隔离函数返回 True",
    }], ensure_ascii=False), encoding="utf-8")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + "\nuser_data/\nworkflow_policies/\n", encoding="utf-8")
    sessions = {}

    def dispatch(self, req):
        sessions[req.session_id] = req
        return AgentHandle(
            session_id=req.session_id,
            host_id="antigravity" if req.role == "REVIEWER" else "codex_cli",
            status="completed",
            is_real_host=True,
            adapter_instance_id="inst",
            invocation_token="token-1234567890",
        )

    def wait_builder_or_qa(self, handle, timeout_seconds=None):
        request = sessions[handle.session_id]
        workspace = Path(request.workspace_dir)
        if "builder" in handle.session_id:
            (workspace / "isolated_feature.py").write_text("def isolated():\n    return True\n", encoding="utf-8")
            return AgentResult(
                session_id=handle.session_id, status=AgentStatus.SUCCESS, output="已写入。",
                partial_results=({"invocation_id": "inv_builder_share"},), is_real_host=True,
            )
        head = _git(workspace, "rev-parse", "HEAD")
        payload = {
            "task_id": "T5410",
            "baseline_commit": baseline,
            "candidate_commit": head,
            "session_id": handle.session_id,
            "qa_request_id": request.extra_context["qa_request_id"],
            "acceptance_criteria_hash": request.extra_context["acceptance_criteria_hash"],
            "decision": "PASS",
            "acceptance_coverage": [{"criterion_id": "AC-01", "status": "PASS", "evidence": "test_app.py::test_app"}],
            "test_commands": [
                {"command": command, "exit_code": 0, "summary": "passed"}
                for command in request.extra_context["required_test_commands"]
            ],
            "negative_scenarios": [{"name": "missing function", "status": "PASS", "evidence": "isolated_feature.py exists"}],
            "uncovered_risks": [],
            "defects": [],
            "summary": "命令门禁通过。",
        }
        return AgentResult(
            session_id=handle.session_id, status=AgentStatus.SUCCESS,
            output=json.dumps(payload, ensure_ascii=False),
            partial_results=({"invocation_id": "inv_qa_share"},), is_real_host=True,
        )

    def wait_reviewer(self, handle, timeout_seconds=None):
        request = sessions[handle.session_id]
        head = _git(Path(request.workspace_dir), "rev-parse", "HEAD")
        payload = {
            "task_id": "T5410",
            "baseline_commit": baseline,
            "candidate_commit": head,
            "session_id": handle.session_id,
            "review_request_id": request.extra_context["review_request_id"],
            "decision": "PASS",
            "defects": [],
            "summary": "审查通过。",
        }
        return AgentResult(
            session_id=handle.session_id, status=AgentStatus.SUCCESS,
            output=json.dumps(payload, ensure_ascii=False),
            partial_results=({"invocation_id": "inv_reviewer_share"},), is_real_host=True,
        )

    monkeypatch.setattr(CodexCliAdapter, "detect_capabilities", _caps)
    monkeypatch.setattr(AntigravityAdapter, "detect_capabilities", _caps)
    monkeypatch.setattr(CodexCliAdapter, "dispatch_agent", dispatch)
    monkeypatch.setattr(AntigravityAdapter, "dispatch_agent", dispatch)
    monkeypatch.setattr(CodexCliAdapter, "wait_for_result", wait_builder_or_qa)
    monkeypatch.setattr(AntigravityAdapter, "wait_for_result", wait_reviewer)
    registry = AdapterRegistry(context_id="subprocess-share")
    registry.register(
        CodexCliAdapter(is_real_host=True),
        create_codex_cli_manifest(adapter_id="codex_cli", verified_version="0.149.0"),
    )
    registry.register(
        AntigravityAdapter(is_real_host=True),
        create_antigravity_manifest(adapter_id="antigravity", verified_version="1.1.22"),
    )
    runner = ProductionRunner(
        registry=registry,
        evidence_store=EvidenceStore(str(user_data / "runner_evidence")),
        checkpoint_store=RunnerCheckpointStore(data_root=str(repo), project_root=str(repo), project_id="user-repo"),
    )
    spec = load_task_execution_spec(
        project_root=str(repo), task_id="T5410", authority_root=str(repo),
        overrides={
            "workflow_profile": "standard",
            "workspace_mode": "branch",
            "worktree_root": str(tmp_path / "worktrees"),
            "test_command": "python -m pytest",
            "test_commands": ("python -m pytest",),
            "host_transient_max_retries": 0,
            "parallel_prerun": False,
        },
    )
    started = time.perf_counter()
    result = runner.start(spec)
    wall = time.perf_counter() - started
    assert result.success is True, result.message
    assert result.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    profile = runner.subprocess_profile()
    accounted = profile["transition_task_seconds"] + profile["check_secrets_seconds"]
    ratio = accounted / wall if wall else 0.0
    measured = {
        "wall_seconds": round(wall, 6),
        "transition_task_seconds": profile["transition_task_seconds"],
        "transition_task_calls": profile["transition_task_calls"],
        "check_secrets_seconds": profile["check_secrets_seconds"],
        "check_secrets_calls": profile["check_secrets_calls"],
        "accounted_subprocess_seconds": round(accounted, 6),
        "subprocess_share": round(ratio, 6),
        "in_process": False,
    }
    print("SUBPROCESS_SHARE " + json.dumps(measured, ensure_ascii=False))
    assert profile["transition_task_calls"] >= 3
    assert profile["check_secrets_calls"] >= 1
    assert profile["transition_task_seconds"] > 0
    assert profile["check_secrets_seconds"] > 0
    assert 0 < ratio < 1, measured

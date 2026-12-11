# -*- coding: utf-8 -*-
"""Standard 正向准出：隔离 worktree 上形成候选，停在待用户验收。"""
import json
import subprocess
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


def _git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return (result.stdout or "").strip()


@pytest.mark.parametrize("recover_precommit", [False, True], ids=["normal", "t0001-precommit-resume"])
def test_standard_branch_reaches_completed_and_waits_for_user(tmp_path, monkeypatch, recover_precommit):
    task_id = "T0001" if recover_precommit else "T2202"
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
    main_branch = _git(repo, "branch", "--show-current")

    user_data = repo / "user_data"
    user_data.mkdir()
    board = user_data / "board.json"
    config_dir = repo / "config"
    config_dir.mkdir()
    (config_dir / "workflow.config.yaml").write_text(
        yaml.safe_dump(
            {"board": {"provider": "local", "board_file": str(board)}},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    board.write_text(json.dumps([{
        "id": task_id,
        "name": "实现隔离候选",
        "status": "待开始",
        "type": "A",
        "owner": "李开发",
        "handler": "李开发",
        "updated_at": "1.0",
        "process": "需求: 新增隔离函数。验收标准: 隔离函数返回 True",
    }], ensure_ascii=False), encoding="utf-8")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(
        exclude.read_text(encoding="utf-8") + "\nuser_data/\nworkflow_policies/\nrunner_checkpoints/\n",
        encoding="utf-8",
    )

    sessions = {}
    reviews = {}
    dispatched = []

    def caps(self):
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

    def dispatch(self, req):
        dispatched.append(req.role)
        sessions[req.session_id] = req
        if req.role != "QA":
            reviews[req.session_id] = (req.extra_context or {}).get("review_request_id")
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
                session_id=handle.session_id,
                status=AgentStatus.SUCCESS,
                output="已在隔离工作区写入文件。",
                partial_results=({"invocation_id": f"inv_builder_standard_{len(dispatched)}"},),
                is_real_host=True,
            )
        head = _git(workspace, "rev-parse", "HEAD")
        qa_json = {
            "task_id": task_id,
            "baseline_commit": baseline,
            "candidate_commit": head,
            "session_id": handle.session_id,
            "qa_request_id": request.extra_context["qa_request_id"],
            "acceptance_criteria_hash": request.extra_context["acceptance_criteria_hash"],
            "decision": "PASS",
            "acceptance_coverage": [{
                "criterion_id": "AC-01",
                "status": "PASS",
                "evidence": "test_app.py::test_app",
            }],
            "test_commands": [
                {"command": command, "exit_code": 0, "summary": "passed"}
                for command in request.extra_context["required_test_commands"]
            ],
            "negative_scenarios": [{
                "name": "missing function",
                "status": "PASS",
                "evidence": "isolated_feature.py exists",
            }],
            "uncovered_risks": [],
            "defects": [],
            "summary": "必测通过，等待用户验收。",
        }
        return AgentResult(
            session_id=handle.session_id,
            status=AgentStatus.SUCCESS,
            output=json.dumps(qa_json, ensure_ascii=False),
            partial_results=({"invocation_id": "inv_qa_standard"},),
            is_real_host=True,
        )

    def wait_reviewer(self, handle, timeout_seconds=None):
        request = sessions[handle.session_id]
        workspace = Path(request.workspace_dir)
        head = _git(workspace, "rev-parse", "HEAD")
        payload = {
            "task_id": task_id,
            "baseline_commit": baseline,
            "candidate_commit": head,
            "session_id": handle.session_id,
            "review_request_id": reviews[handle.session_id],
            "decision": "PASS",
            "defects": [],
            "summary": "审查通过。",
        }
        return AgentResult(
            session_id=handle.session_id,
            status=AgentStatus.SUCCESS,
            output=json.dumps(payload, ensure_ascii=False),
            partial_results=({"invocation_id": "inv_reviewer_standard"},),
            is_real_host=True,
        )

    monkeypatch.setattr(CodexCliAdapter, "detect_capabilities", caps)
    monkeypatch.setattr(AntigravityAdapter, "detect_capabilities", caps)
    monkeypatch.setattr(CodexCliAdapter, "dispatch_agent", dispatch)
    monkeypatch.setattr(AntigravityAdapter, "dispatch_agent", dispatch)
    monkeypatch.setattr(CodexCliAdapter, "wait_for_result", wait_builder_or_qa)
    monkeypatch.setattr(AntigravityAdapter, "wait_for_result", wait_reviewer)

    registry = AdapterRegistry(context_id="standard-success")
    registry.register(CodexCliAdapter(is_real_host=True), create_codex_cli_manifest(adapter_id="codex_cli", verified_version="0.149.0"))
    registry.register(AntigravityAdapter(is_real_host=True), create_antigravity_manifest(adapter_id="antigravity", verified_version="1.1.22"))

    evidence = EvidenceStore(str(user_data / "runner_evidence"))
    runner = ProductionRunner(
        registry=registry,
        evidence_store=evidence,
        checkpoint_store=RunnerCheckpointStore(
            data_root=str(repo),
            project_root=str(repo),
            project_id="user-repo",
        ),
    )
    spec = load_task_execution_spec(
        project_root=str(repo),
        task_id=task_id,
        authority_root=str(repo),
        overrides={
            "workflow_profile": "standard",
            "workspace_mode": "branch",
            "worktree_root": str(tmp_path / "isolated-worktrees"),
            "test_command": "python -m pytest",
            "test_commands": ("python -m pytest",),
        },
    )
    if recover_precommit:
        finalize = runner._finalize_builder_candidate

        def failed_check(*args, **kwargs):
            raise RuntimeError("Pre-commit pytest did not pass. Full output: simulated-pytest.log")

        monkeypatch.setattr(runner, "_finalize_builder_candidate", failed_check)
        stopped = runner.start(spec)
        assert stopped.state == RunnerState.NEEDS_USER_INPUT.value, stopped.message
        paused = runner.checkpoint_store.load_checkpoint(task_id)
        assert paused.current_role == "BUILDER"
        assert not paused.evidence_ids
        partial = Path(paused.worktree_path) / "isolated_feature.py"
        original = partial.read_bytes()
        denied = runner.resume(str(repo), task_id, authority_root=str(repo))
        assert denied.diagnostics["blocker"]["kind"] == "BUILDER_PRECOMMIT_TEST_FAILED"
        assert runner.checkpoint_store.load_checkpoint(task_id).total_attempts == paused.total_attempts
        assert dispatched == ["BUILDER"] and partial.read_bytes() == original

        monkeypatch.setattr(runner, "_finalize_builder_candidate", finalize)
        result = runner.resume(str(repo), task_id, authority_root=str(repo),
                               overrides={"recover_partial_builder_changes": True})
    else:
        result = runner.start(spec)

    assert result.success is True, result.message
    assert result.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    assert result.candidate_commit
    assert result.candidate_commit != baseline
    cards = json.loads(board.read_text(encoding="utf-8"))
    assert cards[0]["status"] == "已完成"
    assert cards[0]["status"] != "已验收"
    checkpoint = runner.checkpoint_store.load_checkpoint(task_id)
    assert checkpoint.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    assert checkpoint.state != RunnerState.ACCEPTED.value
    assert _git(repo, "rev-parse", "HEAD") == baseline
    assert _git(repo, "branch", "--show-current") == main_branch
    worktree = Path(checkpoint.worktree_path)
    assert worktree.resolve() != repo.resolve()
    assert _git(worktree, "rev-parse", "HEAD") == result.candidate_commit
    assert (worktree / "isolated_feature.py").is_file()
    policy = json.loads((repo / "workflow_policies" / f"{task_id}.json").read_text(encoding="utf-8"))
    assert policy["execution_mode"] == "standard"

    if recover_precommit:
        assert dispatched == ["BUILDER", "BUILDER", "REVIEWER", "QA"]
        records = [evidence.read(key) for key in result.evidence_ids]
        by_role = {r.metadata.actor_role: r for r in records}
        roles = [by_role[name] for name in ("BUILDER", "REVIEWER", "QA")]
        assert len({r.metadata.host_session_id for r in roles}) == 3
        assert len({r.metadata.host_invocation_id for r in roles}) == 3
        assert roles[0].metadata.host_invocation_id != paused.builder_invocation_id
        assert all(r.result_commit == result.candidate_commit and r.metadata.task_id == task_id for r in roles)
        assert all(r.metadata.host_session_id in sessions for r in roles)
        assert by_role["QA"].metadata.extra["runner_test_results"][0]["exit_code"] == 0

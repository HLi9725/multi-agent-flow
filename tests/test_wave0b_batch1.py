# -*- coding: utf-8 -*-
"""Wave 0-B 第一批：必测判定、Lite/Policy 与通用边界。平台：Windows win32。"""
import json
import subprocess

from scripts._lib.core.agent_schema import AgentHandle, AgentResult, AgentStatus, HostCapabilities
from scripts._lib.core.production_runner import (
    lite_builder_rejection_skips_user_recovery,
    session_belongs_to_task,
    standard_review_gate_needed,
    _porcelain_z_paths,
)
from scripts._lib.core.required_proof import (
    freeze_required_proof,
    judge_required_proof,
    parse_suite_counts,
)
from scripts._lib.core.runner_schema import RunnerCheckpoint, RunnerState, TaskExecutionSpec
from scripts._lib.core.workflow_policy import (
    completion_context,
    freeze_policy,
    resume_policy,
    select_profile,
    subprocess_diff,
)


def _frozen(commands):
    return freeze_required_proof(["AC-01"], commands, candidate_commit="c" * 40)


def test_nonzero_exit_blocks_even_when_counts_are_positive():
    verdict = judge_required_proof(
        _frozen(["pytest tests/backend"]),
        [{
            "command": "pytest tests/backend",
            "exit_code": 1,
            "collected": 3,
            "executed": 3,
            "failed": 0,
            "compile_failed": False,
        }],
        candidate_commit="c" * 40,
    )
    assert verdict["allowed"] is False
    assert any("退出码" in reason for reason in verdict["reasons"])


def test_build_command_uses_exit_code_not_missing_counts():
    allowed = judge_required_proof(
        _frozen(["npm run build"]),
        [{"command": "npm run build", "exit_code": 0, "output": "built ok"}],
        candidate_commit="c" * 40,
    )
    assert allowed["allowed"] is True
    blocked = judge_required_proof(
        _frozen(["npm run build"]),
        [{"command": "npm run build", "exit_code": 1, "output": "error TS2304: missing"}],
        candidate_commit="c" * 40,
    )
    assert blocked["allowed"] is False


def test_vitest_jest_go_and_maven_counts_are_observed():
    vitest = parse_suite_counts(" Test Files  1 passed (1)\n      Tests  3 passed (3)\n")
    assert vitest["collected"] == 3
    assert vitest["executed"] == 3
    jest = parse_suite_counts("Tests:       1 failed, 2 passed, 3 total\n")
    assert jest["collected"] == 3
    assert jest["executed"] == 3
    assert jest["counts"]["failed"] == 1
    go = parse_suite_counts("--- PASS: TestA (0.00s)\n--- FAIL: TestB (0.00s)\n--- SKIP: TestC (0.00s)\n")
    assert go["collected"] == 3
    assert go["executed"] == 2
    maven = parse_suite_counts("Tests run: 5, Failures: 1, Errors: 0, Skipped: 2\n")
    assert maven["collected"] == 5
    assert maven["executed"] == 3
    assert maven["counts"]["failed"] == 1


def test_pytest_zero_and_optional_offline_semantics_stay():
    blocked = judge_required_proof(
        _frozen(["pytest tests/backend"]),
        [{"command": "pytest tests/backend", "exit_code": 0, "collected": 0, "executed": 0}],
        candidate_commit="c" * 40,
    )
    assert blocked["allowed"] is False
    offline = freeze_required_proof(
        ["AC-01"],
        ["pytest tests/backend", "optional-offline:npm run test:e2e"],
        candidate_commit="c" * 40,
    )
    allowed = judge_required_proof(
        offline,
        [{"command": "pytest tests/backend", "exit_code": 0, "collected": 2, "executed": 2}],
        candidate_commit="c" * 40,
    )
    assert allowed["allowed"] is True


def _policy(profile):
    return freeze_policy(select_profile(
        task_type="A", requested=profile, files=[{"path": "a.py", "content": "x = 1\n"}],
        requirement_hash="req", acceptance_criteria_hash="acc",
    ), "T1")


def test_authorized_downgrade_returns_target_and_rechecks_risk():
    low = resume_policy(
        _policy("standard"), requirement_hash="req", acceptance_criteria_hash="acc",
        candidate_commit=None, files=[{"path": "a.py", "content": "x = 1\n"}],
        budget_consumed=0, requested_profile="lite", downgrade_authorization="USER-OK",
    )
    assert low["ok"] is True
    assert low["profile_id"] == "lite"
    high = resume_policy(
        _policy("standard"), requirement_hash="req", acceptance_criteria_hash="acc",
        candidate_commit="c" * 40, files=[{"path": "pay.py", "content": "balance -= amount\n"}],
        budget_consumed=0, requested_profile="lite", downgrade_authorization="USER-OK",
    )
    assert high["ok"] is False


def test_resume_auto_is_rejected_and_upgrade_keeps_base_gates():
    auto = resume_policy(
        _policy("lite"), requirement_hash="req", acceptance_criteria_hash="acc",
        candidate_commit=None, files=[{"path": "a.py", "content": "x = 1\n"}],
        budget_consumed=0, requested_profile="auto",
    )
    assert auto["ok"] is False
    assert auto.get("profile_id") != "auto"
    upgraded = resume_policy(
        _policy("lite"), requirement_hash="req", acceptance_criteria_hash="acc",
        candidate_commit="c" * 40, files=[{"path": "a.py", "content": "x = 1\n"}],
        budget_consumed=1, requested_profile="standard",
    )
    assert "independent_review" in upgraded["added_gates"]
    assert "safety_rules_complete" in upgraded["gates"]
    assert "independent_review" in upgraded["gates"]


def test_checkpoint_glob_matches_bracket_directory(tmp_path):
    root = tmp_path / "proj[wave]"
    dest = root / "runner_checkpoints" / "pid"
    dest.mkdir(parents=True)
    payload = {
        "execution_spec_snapshot": {},
        "candidate_commit": "",
        "execution_options": {"workflow_policy": {"profile_id": "standard"}},
    }
    (dest / "T1.json").write_text(json.dumps(payload), encoding="utf-8")
    found = completion_context(str(root), "T1")
    assert found.get("policy", {}).get("profile_id") == "standard"


def test_cancel_matches_task_boundary_not_prefix():
    assert session_belongs_to_task("sess_builder_t1_1", "T1") is True
    assert session_belongs_to_task("sess_builder_t10_1", "T1") is False
    assert session_belongs_to_task("sess_builder_t10_1", "T10") is True


def test_standard_resume_backfills_review_gate_and_lite_rejection_is_distinct():
    assert standard_review_gate_needed("进行中", "standard", "c" * 40, False) is True
    assert standard_review_gate_needed("进行中", "lite", "c" * 40, False) is False
    assert standard_review_gate_needed("审查中", "standard", "c" * 40, False) is False
    assert lite_builder_rejection_skips_user_recovery("BUILDER", "", "进行中") is True
    assert lite_builder_rejection_skips_user_recovery("PM", "", "已完成") is False


def test_porcelain_z_keeps_unicode_and_rename_paths():
    blob = "?? 说明.txt\0R  old.txt\0新.txt\0"
    assert _porcelain_z_paths(blob) == ["说明.txt", "old.txt", "新.txt"]


def test_candidate_materials_keep_unicode_names_when_quotepath_is_on(tmp_path):
    from scripts._lib.core.lightweight_profile import candidate_materials

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init")
    git("config", "user.email", "dev@example.com")
    git("config", "user.name", "dev")
    git("config", "core.quotepath", "true")
    (repo / "说明.txt").write_text("一", encoding="utf-8")
    git("add", "--", "说明.txt")
    git("commit", "-m", "add unicode")
    baseline = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "说明.txt").write_text("二", encoding="utf-8")
    git("add", "--", "说明.txt")
    git("commit", "-m", "edit unicode")
    candidate = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    files = candidate_materials(str(repo), baseline, candidate)
    assert [item["path"] for item in files] == ["说明.txt"]


def test_git_path_commands_disable_octal_quoting(monkeypatch):
    seen = {}

    def fake_check_output(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        return "说明.txt\0"

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    assert subprocess_diff(".", ["diff", "-z", "--name-only", "a", "b"]) == "说明.txt\0"
    assert seen["cmd"][:3] == ["git", "-c", "core.quotepath=false"]
    assert "-z" in seen["cmd"]


def test_lite_command_strips_host_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "super-secret-value")
    captured = {}

    def fake_run(argv, **kwargs):
        captured["env"] = kwargs.get("env") or {}
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    from scripts._lib.core.lightweight_profile import _run_lite_command

    _run_lite_command(["python", "-c", "print(1)"], cwd=str(tmp_path), timeout=5)
    assert "AWS_SECRET_ACCESS_KEY" not in captured["env"]
    assert "super-secret-value" not in json.dumps(captured["env"])


def test_lite_verifier_reject_does_not_reclaim_when_budget_is_exhausted(tmp_path):
    from scripts._lib.core.lightweight_profile import _reject_lite

    transitions = []

    class Store:
        def __init__(self):
            self.saved = None

        def save_checkpoint(self, checkpoint):
            self.saved = checkpoint

    store = Store()

    class Runner:
        checkpoint_store = store
        evidence_store = type("S", (), {"append": staticmethod(lambda record: None)})()
        evidence_gate = type("G", (), {"validate_lite_verifier": staticmethod(lambda *args, **kwargs: None)})()

        def _do_state_transition(self, *args, **kwargs):
            transitions.append(args[3:5])
            return True, None

    spec = TaskExecutionSpec(
        project_id="p", project_root=str(tmp_path), authority_root=str(tmp_path),
        task_id="T1", task_name="lite", requirement_text="需求",
        acceptance_criteria="验收标准: 通过", acceptance_criteria_hash="a" * 64,
        task_version="1", status_at_read="进行中", requirement_hash="b" * 64,
        baseline_commit="c" * 40, max_total_attempts=1,
        workflow_profile="lite", workflow_policy_payload={"profile_id": "lite", "budget": {}},
    )
    checkpoint = RunnerCheckpoint(
        task_id="T1", project_id="p", state=RunnerState.VERIFYING.value, current_role="VERIFIER",
    )
    handle = AgentHandle(session_id="sess_verifier_t1", host_id="local", is_real_host=True)
    result = AgentResult(
        session_id="sess_verifier_t1", status=AgentStatus.SUCCESS, output="{}", is_real_host=True,
    )
    adapter = type("A", (), {"detect_capabilities": staticmethod(lambda: HostCapabilities(is_real_host=True))})()
    action, payload = _reject_lite(
        Runner(), spec, checkpoint, {"profile_id": "lite", "budget": {}}, "d" * 40, [],
        1, "进行中", "sess_verifier_t1", result, handle, adapter, {"summary": "fail"},
    )
    assert action == "return"
    assert payload.state == RunnerState.NEEDS_USER_INPUT.value
    assert ("已退回", "进行中") not in transitions
    assert ("进行中", "已退回") in transitions
    assert store.saved.state == RunnerState.NEEDS_USER_INPUT.value

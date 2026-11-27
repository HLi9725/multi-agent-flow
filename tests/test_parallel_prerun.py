# -*- coding: utf-8 -*-
"""Standard 候选冻结后的并行预跑：五态都走假宿主和本地命令。"""
import json
import os
import pytest
import subprocess
import threading
import time
from pathlib import Path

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
from scripts._lib.core.parallel_prerun import ParallelPrerunCoordinator
from scripts._lib.core.production_runner import ProductionRunner
from scripts._lib.core.runner_checkpoint_store import RunnerCheckpointStore
from scripts._lib.core.runner_schema import RunnerState
from scripts._lib.core.task_spec_loader import load_task_execution_spec
from scripts._lib.hosts.antigravity_adapter import AntigravityAdapter, create_antigravity_manifest
from scripts._lib.hosts.codex_cli_adapter import CodexCliAdapter, create_codex_cli_manifest

import scripts._lib.core.parallel_prerun as prerun_mod
import scripts._lib.core.production_runner as runner_mod

pytestmark = [pytest.mark.integration, pytest.mark.slow]


FAST_TEST = """
import os
import time
from pathlib import Path

def test_ok():
    marker = os.environ.get("YY_PRERUN_MARKER")
    if marker:
        Path(marker).write_text(os.getcwd(), encoding="utf-8")
    time.sleep(0.3)
    assert True
"""

HOLD_TEST = """
import os
import time
from pathlib import Path

def test_observed():
    gate = os.environ.get("YY_PRERUN_GATE")
    if gate:
        deadline = time.time() + 45
        while not Path(gate).is_file():
            if time.time() > deadline:
                raise AssertionError("prerun gate timeout")
            time.sleep(0.05)
    marker = os.environ.get("YY_PRERUN_MARKER")
    if marker:
        Path(marker).write_text(os.getcwd(), encoding="utf-8")
    assert True
"""

SKIP_TEST = """
import pytest

@pytest.mark.skip(reason="required case skipped")
def test_required():
    assert True
"""

COMPILE_TEST = """
def test_broken(
"""


def _git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=check, capture_output=True, text=True, encoding="utf-8", errors="replace",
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


def _prepare_repo(tmp_path: Path, task_id: str, test_body: str) -> tuple:
    repo = tmp_path / "user-repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "test_app.py").write_text(test_body, encoding="utf-8")
    (repo / "README.md").write_text("# main\n", encoding="utf-8")
    _git(repo, "add", "README.md", "test_app.py")
    _git(repo, "commit", "-m", "init")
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
        "id": task_id,
        "name": "并行预跑",
        "status": "待开始",
        "type": "A",
        "owner": "李开发",
        "handler": "李开发",
        "updated_at": "1.0",
        "process": "需求: 新增隔离函数。验收标准: 隔离函数返回 True",
    }], ensure_ascii=False), encoding="utf-8")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + "\nuser_data/\nworkflow_policies/\n", encoding="utf-8")
    return repo, board, _git(repo, "rev-parse", "HEAD")


def _reviewer_json(task_id, baseline, head, session_id, review_request_id, decision):
    defects = [] if decision == "PASS" else [{
        "defect_id": "DEF-REVIEW", "severity": "P1", "description": "需要修复",
    }]
    return {
        "task_id": task_id,
        "baseline_commit": baseline,
        "candidate_commit": head,
        "session_id": session_id,
        "review_request_id": review_request_id,
        "decision": decision,
        "defects": defects,
        "summary": "审查通过。" if decision == "PASS" else "审查退回。",
    }


def _qa_json(task_id, baseline, request):
    return {
        "task_id": task_id,
        "baseline_commit": baseline,
        "candidate_commit": request.extra_context.get("candidate_commit", ""),
        "session_id": request.session_id,
        "qa_request_id": request.extra_context["qa_request_id"],
        "acceptance_criteria_hash": request.extra_context["acceptance_criteria_hash"],
        "decision": "PASS",
        "acceptance_coverage": [{"criterion_id": "AC-01", "status": "PASS", "evidence": "test_app.py::test_ok"}],
        "test_commands": [
            {"command": command, "exit_code": 0, "summary": "passed"}
            for command in request.extra_context["required_test_commands"]
        ],
        "negative_scenarios": [{"name": "missing function", "status": "PASS", "evidence": "feature file exists"}],
        "uncovered_risks": [],
        "defects": [],
        "summary": "独立测试结论。",
    }


def _install_hosts(monkeypatch, sessions, reviewer_wait, builder_rounds):
    reviews = {}

    def dispatch(self, req):
        sessions[req.session_id] = req
        if req.role == "REVIEWER":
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
            builder_rounds["n"] += 1
            name = "first_feature.py" if builder_rounds["n"] == 1 else "second_feature.py"
            (workspace / name).write_text(f"def feature():\n    return {builder_rounds['n']}\n", encoding="utf-8")
            return AgentResult(
                session_id=handle.session_id, status=AgentStatus.SUCCESS, output="已写入隔离文件。",
                partial_results=({"invocation_id": "inv_builder_prerun"},), is_real_host=True,
            )
        head = _git(workspace, "rev-parse", "HEAD")
        payload = _qa_json(request.extra_context.get("task_id", ""), "", request)
        payload["task_id"] = payload["task_id"] or sessions.get("_task_id", "")
        payload["baseline_commit"] = sessions["_baseline"]
        payload["candidate_commit"] = head
        payload["task_id"] = sessions["_task_id"]
        return AgentResult(
            session_id=handle.session_id, status=AgentStatus.SUCCESS,
            output=json.dumps(payload, ensure_ascii=False),
            partial_results=({"invocation_id": "inv_qa_prerun"},), is_real_host=True,
        )

    def wait_reviewer(self, handle, timeout_seconds=None):
        request = sessions[handle.session_id]
        workspace = Path(request.workspace_dir)
        head = _git(workspace, "rev-parse", "HEAD")
        decision = reviewer_wait(workspace, head)
        payload = _reviewer_json(
            sessions["_task_id"], sessions["_baseline"], head, handle.session_id, reviews[handle.session_id], decision,
        )
        return AgentResult(
            session_id=handle.session_id, status=AgentStatus.SUCCESS,
            output=json.dumps(payload, ensure_ascii=False),
            partial_results=({"invocation_id": "inv_reviewer_prerun"},), is_real_host=True,
        )

    monkeypatch.setattr(CodexCliAdapter, "detect_capabilities", _caps)
    monkeypatch.setattr(AntigravityAdapter, "detect_capabilities", _caps)
    monkeypatch.setattr(CodexCliAdapter, "dispatch_agent", dispatch)
    monkeypatch.setattr(AntigravityAdapter, "dispatch_agent", dispatch)
    monkeypatch.setattr(CodexCliAdapter, "wait_for_result", wait_builder_or_qa)
    monkeypatch.setattr(AntigravityAdapter, "wait_for_result", wait_reviewer)


def _runner(repo: Path, task_id: str, baseline: str, *, parallel: bool, review_cycles: int = 1, qa_cycles: int = 1):
    evidence = EvidenceStore(str(repo / "user_data" / "runner_evidence"))
    runner = ProductionRunner(
        registry=_registry(),
        evidence_store=evidence,
        checkpoint_store=RunnerCheckpointStore(data_root=str(repo), project_root=str(repo), project_id="user-repo"),
    )
    spec = load_task_execution_spec(
        project_root=str(repo), task_id=task_id, authority_root=str(repo),
        overrides={
            "workflow_profile": "standard",
            "workspace_mode": "branch",
            "worktree_root": str(repo.parent / "worktrees"),
            "test_command": "python -m pytest",
            "test_commands": ("python -m pytest",),
            "parallel_prerun": parallel,
            "host_transient_max_retries": 0,
            "max_review_cycles": review_cycles,
            "max_qa_cycles": qa_cycles,
            "max_total_attempts": 6,
            "builder_timeout_seconds": 60,
            "reviewer_timeout_seconds": 60,
            "qa_timeout_seconds": 60,
        },
    )
    return runner, spec, evidence


def _registry():
    registry = AdapterRegistry(context_id="parallel-prerun")
    registry.register(CodexCliAdapter(is_real_host=True), create_codex_cli_manifest(adapter_id="codex_cli", verified_version="0.149.0"))
    registry.register(AntigravityAdapter(is_real_host=True), create_antigravity_manifest(adapter_id="antigravity", verified_version="1.1.22"))
    return registry


def _bind_sessions(sessions, task_id, baseline):
    sessions["_task_id"] = task_id
    sessions["_baseline"] = baseline


def _pytest_counter(monkeypatch):
    started = threading.Event()
    counts = {"popen": 0, "run": 0, "run_cmds": []}
    real_popen = prerun_mod.subprocess.Popen
    real_run = runner_mod.subprocess.run

    def _is_pytest(args):
        if not isinstance(args, (list, tuple)):
            return False
        tokens = [os.path.basename(str(item)).lower() for item in args]
        return any(token in {"pytest", "pytest.exe"} for token in tokens)

    def popen(args, *args_rest, **kwargs):
        env = kwargs.get("env") or {}
        if _is_pytest(args) and env.get("YY_PRERUN_CANDIDATE"):
            counts["popen"] += 1
            started.set()
        return real_popen(args, *args_rest, **kwargs)

    def run(args, *args_rest, **kwargs):
        if _is_pytest(args):
            counts["run"] += 1
            counts["run_cmds"].append(" ".join(str(item) for item in args) if isinstance(args, (list, tuple)) else str(args))
            started.set()
        return real_run(args, *args_rest, **kwargs)

    monkeypatch.setattr(prerun_mod.subprocess, "Popen", popen)
    monkeypatch.setattr(runner_mod.subprocess, "run", run)
    return started, counts


def _record(report, candidate):
    found = [item for item in report["records"] if item["candidate_commit"] == candidate]
    assert found, report
    return found[0]


def test_prerun_starts_after_freeze_and_binds_isolated_commands(tmp_path, monkeypatch):
    task_id = "T5401"
    repo, board, baseline = _prepare_repo(tmp_path, task_id, FAST_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    started, counts = _pytest_counter(monkeypatch)
    seen = {}

    def reviewer_wait(workspace, head):
        assert started.wait(8), "预跑测试没有在审查返回前启动"
        live = json.loads((repo / "user_data" / "runner_prerun" / f"{task_id}.live.json").read_text(encoding="utf-8"))
        entry = live[head]
        seen["entry"] = entry
        assert os.path.normcase(entry["work_dir"]) != os.path.normcase(str(workspace))
        assert os.path.normcase(entry["database_path"]).startswith(os.path.normcase(entry["temp_dir"]))
        assert int(entry["port"]) > 0
        assert entry["reviewer_work_dir"]
        time.sleep(0.4)
        return "PASS"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True)
    assert spec.parallel_prerun is True
    result = runner.start(spec)
    assert result.success is True, result.message
    assert result.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    report = runner.parallel_prerun_report(task_id)
    record = _record(report, result.candidate_commit)
    assert record["status"] == "READY"
    assert record["dependency_fingerprint"]
    assert record["environment_id"]
    assert record["commands"]
    assert result.candidate_commit in " ".join(record["commands"])
    pytest_rows = [item for item in record["observations"] if "pytest" in str(item["command"])]
    assert pytest_rows[0]["collected"] >= 1
    assert pytest_rows[0]["executed"] >= 1
    assert pytest_rows[0]["exit_code"] == 0
    assert os.path.normcase(pytest_rows[0]["cwd"]) != os.path.normcase(seen["entry"]["reviewer_work_dir"])
    assert counts["popen"] == 1
    marker = Path(seen["entry"]["marker"])
    assert marker.is_file()
    assert os.path.normcase(marker.read_text(encoding="utf-8").strip()) != os.path.normcase(seen["entry"]["reviewer_work_dir"])
    assert "net_seconds" not in report
    assert report["user_wait_seconds"] > 0
    assert report["machine_seconds_reused"] > 0
    cards = json.loads(board.read_text(encoding="utf-8"))
    assert cards[0]["status"] == "已完成"
    assert cards[0]["status"] != "已验收"


def test_reviewer_pass_reuses_bound_prerun_without_rerun(tmp_path, monkeypatch):
    task_id = "T5402"
    repo, _board, baseline = _prepare_repo(tmp_path, task_id, FAST_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    _started, counts = _pytest_counter(monkeypatch)

    def reviewer_wait(workspace, head):
        return "PASS"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True)
    result = runner.start(spec)
    assert result.success is True, result.message
    assert result.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    qa_sessions = [item for item in sessions.values() if getattr(item, "role", "") == "QA"]
    assert qa_sessions, "QA 必须独立给出结论"
    report = runner.parallel_prerun_report(task_id)
    record = _record(report, result.candidate_commit)
    assert record["reused"] is True
    assert record["status"] == "READY"
    assert counts["popen"] == 1
    assert counts["run"] == 0
    assert report["machine_seconds_reused"] > 0
    assert "saved_seconds" not in report


def test_reviewer_reject_marks_prerun_invalidated(tmp_path, monkeypatch):
    task_id = "T5403"
    repo, board, baseline = _prepare_repo(tmp_path, task_id, FAST_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    _pytest_counter(monkeypatch)

    def reviewer_wait(workspace, head):
        return "REJECT"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True, review_cycles=1)
    result = runner.start(spec)
    assert result.state != RunnerState.PENDING_USER_ACCEPTANCE.value
    runner._prerun.join(task_id, 20)
    report = runner.parallel_prerun_report(task_id)
    assert report["records"]
    record = report["records"][0]
    assert record["status"] == "INVALIDATED"
    assert record["invalidated_reason"] == "reviewer_reject"
    assert record["reused"] is False
    assert report["machine_seconds_invalidated"] >= 0
    assert json.loads(board.read_text(encoding="utf-8"))[0]["status"] != "已完成"


def test_late_prerun_success_stays_on_rejected_candidate(tmp_path, monkeypatch):
    task_id = "T5404"
    repo, _board, baseline = _prepare_repo(tmp_path, task_id, HOLD_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    rejected = {"done": False}

    def reviewer_wait(workspace, head):
        if not rejected["done"]:
            rejected["done"] = True
            return "REJECT"
        return "PASS"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True, review_cycles=3, qa_cycles=2)
    box = {}

    def _run():
        box["result"] = runner.start(spec)

    worker = threading.Thread(target=_run)
    worker.start()
    live_path = repo / "user_data" / "runner_prerun" / f"{task_id}.live.json"
    deadline = time.time() + 40
    keys = []
    while time.time() < deadline:
        if live_path.is_file():
            live = json.loads(live_path.read_text(encoding="utf-8"))
            keys = list(live)
            if len(keys) >= 2:
                break
        time.sleep(0.05)
    assert len(keys) >= 2, "候选 B 的预跑没有启动"
    first, second = keys[0], keys[1]
    live = json.loads(live_path.read_text(encoding="utf-8"))
    Path(live[second]["gate"]).write_text("go", encoding="utf-8")
    worker.join(50)
    result = box["result"]
    assert result.success is True, result.message
    assert result.candidate_commit == second
    assert result.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    before = runner.parallel_prerun_report(task_id)
    rejected_record = _record(before, first)
    assert rejected_record["status"] == "INVALIDATED"
    assert rejected_record["reused"] is False
    Path(live[first]["gate"]).write_text("late", encoding="utf-8")
    runner._prerun.join(task_id, 20)
    after = runner.parallel_prerun_report(task_id)
    late = _record(after, first)
    assert late["status"] == "INVALIDATED"
    assert late["late_archive"]["preserved_status"] == "INVALIDATED"
    assert late["late_archive"]["outcome"] == "success"
    assert late["reused"] is False
    assert _record(after, second)["reused"] is True
    checkpoint = runner.checkpoint_store.load_checkpoint(task_id)
    assert checkpoint.candidate_commit == second
    assert checkpoint.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    reloaded = ParallelPrerunCoordinator()
    reloaded.configure(str(repo / "user_data" / "runner_prerun"))
    again = reloaded.report(task_id)
    assert again["machine_seconds_invalidated"] == after["machine_seconds_invalidated"]
    assert again["machine_seconds_reused"] == after["machine_seconds_reused"]
    stale = reloaded.take_for_qa(task_id, first, tuple(late["commands"]), timeout_seconds=1)
    assert stale["reusable"] is False
    assert any(item["exit_code"] != 0 for item in stale["command_results"])
    final = reloaded.report(task_id)
    assert final["machine_seconds_invalidated"] == after["machine_seconds_invalidated"]
    assert final["machine_seconds_reused"] == after["machine_seconds_reused"]
    assert "net_seconds" not in final


def test_compile_failure_blocks_standard_completion(tmp_path, monkeypatch):
    task_id = "T5405"
    repo, board, baseline = _prepare_repo(tmp_path, task_id, COMPILE_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    _install_hosts(monkeypatch, sessions, lambda workspace, head: "PASS", {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True, qa_cycles=1)
    result = runner.start(spec)
    assert result.state != RunnerState.PENDING_USER_ACCEPTANCE.value, result.message
    runner._prerun.join(task_id, 20)
    report = runner.parallel_prerun_report(task_id)
    record = report["records"][0]
    assert record["status"] == "FAILED"
    assert any(item.get("compile_failed") for item in record["observations"])
    assert record["reused"] is False
    assert json.loads(board.read_text(encoding="utf-8"))[0]["status"] != "已完成"


def test_required_skip_blocks_standard_completion(tmp_path, monkeypatch):
    task_id = "T5406"
    repo, board, baseline = _prepare_repo(tmp_path, task_id, SKIP_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    _install_hosts(monkeypatch, sessions, lambda workspace, head: "PASS", {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True, qa_cycles=1)
    result = runner.start(spec)
    assert result.state != RunnerState.PENDING_USER_ACCEPTANCE.value, result.message
    runner._prerun.join(task_id, 20)
    record = runner.parallel_prerun_report(task_id)["records"][0]
    assert record["status"] == "NOT_EXECUTED"
    pytest_rows = [item for item in record["observations"] if "pytest" in str(item["command"])]
    assert pytest_rows[0]["executed"] in (0, None)
    assert record["reused"] is False
    assert json.loads(board.read_text(encoding="utf-8"))[0]["status"] != "已完成"


def test_cancel_records_blocked_prerun(tmp_path, monkeypatch):
    task_id = "T5407"
    repo, board, baseline = _prepare_repo(tmp_path, task_id, HOLD_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)

    def reviewer_wait(workspace, head):
        time.sleep(30)
        return "PASS"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True)
    box = {}

    def _run():
        box["result"] = runner.start(spec)

    worker = threading.Thread(target=_run)
    worker.start()
    live_path = repo / "user_data" / "runner_prerun" / f"{task_id}.live.json"
    deadline = time.time() + 30
    while time.time() < deadline and not live_path.is_file():
        time.sleep(0.05)
    assert live_path.is_file()
    cancelled = runner.cancel(str(repo), task_id)
    assert cancelled.state == RunnerState.CANCELLED.value
    worker.join(30)
    result = box["result"]
    assert result.state == RunnerState.CANCELLED.value
    runner._prerun.join(task_id, 20)
    record = runner.parallel_prerun_report(task_id)["records"][0]
    assert record["status"] == "BLOCKED"
    assert record["reused"] is False
    assert record.get("late_archive", {}) is None or record["late_archive"].get("outcome") != "success" or record["status"] == "BLOCKED"
    assert json.loads(board.read_text(encoding="utf-8"))[0]["status"] != "已完成"


def test_parallel_prerun_disabled_keeps_serial_execution(tmp_path, monkeypatch):
    task_id = "T5408"
    repo, board, baseline = _prepare_repo(tmp_path, task_id, FAST_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)
    started, counts = _pytest_counter(monkeypatch)
    during = []

    def reviewer_wait(workspace, head):
        during.append(started.is_set())
        time.sleep(0.2)
        during.append(started.is_set())
        return "PASS"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=False)
    assert spec.parallel_prerun is False
    result = runner.start(spec)
    assert result.success is True, result.message
    assert result.state == RunnerState.PENDING_USER_ACCEPTANCE.value
    assert during == [False, False]
    assert counts["popen"] == 0
    assert counts["run"] >= 1
    report = runner.parallel_prerun_report(task_id)
    assert report["records"] == []
    assert "parallel_prerun" not in (result.diagnostics or {})
    assert json.loads(board.read_text(encoding="utf-8"))[0]["status"] == "已完成"


def test_timing_buckets_are_recorded_separately(tmp_path, monkeypatch):
    task_id = "T5409"
    repo, _board, baseline = _prepare_repo(tmp_path, task_id, FAST_TEST)
    sessions = {}
    _bind_sessions(sessions, task_id, baseline)

    def reviewer_wait(workspace, head):
        time.sleep(0.45)
        return "PASS"

    _install_hosts(monkeypatch, sessions, reviewer_wait, {"n": 0})
    runner, spec, _evidence = _runner(repo, task_id, baseline, parallel=True)
    result = runner.start(spec)
    assert result.success is True, result.message
    report = result.diagnostics["parallel_prerun"]
    assert report["user_wait_seconds"] > 0
    assert report["machine_seconds_reused"] > 0
    assert "net_seconds" not in report
    assert "saved_seconds" not in report
    stored = set(report)
    assert "user_wait_seconds" in stored
    assert "machine_seconds_reused" in stored
    assert "machine_seconds_invalidated" in stored

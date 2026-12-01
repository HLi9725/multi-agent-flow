# -*- coding: utf-8 -*-
"""P0-1 / P0-2：执行模式在领取前持久化，Standard 不能无证据流转。"""
import json
from pathlib import Path

import pytest
import yaml

from scripts._lib.core.native_receipt import NativeReceiptRejected, verify_cursor_task_receipt
from scripts._lib.core.production_runner import builder_dispatch_baseline_problem
from scripts._lib.core.runner_schema import RunnerCheckpoint
from scripts._lib.core.runner_transition_gate import validate_managed_transition
from scripts._lib.core.workflow_policy import PolicyError, record_execution_mode
from scripts._lib.mcp.auth import AuthContext
from scripts._lib.mcp.registry import ProjectRecord
from scripts._lib.mcp.service import _create_task, _read_card, _transition_task, task_version
from scripts.transition_task import transition_task_pipeline

ROOT = Path(__file__).resolve().parents[1]


def _board(tmp_path: Path) -> dict:
    tmp_path.mkdir(parents=True, exist_ok=True)
    board = tmp_path / "board.json"
    cfg = tmp_path / "workflow.config.yaml"
    with open(ROOT / "config" / "workflow.config.template.yaml", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    data["board"]["board_file"] = str(board)
    cfg.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return {"board": board, "cfg": cfg, "root": tmp_path}


def _status(env) -> str:
    cards = json.loads(env["board"].read_text(encoding="utf-8"))
    return cards[0]["status"]


def _create_waiting(env, monkeypatch) -> str:
    monkeypatch.setenv("YY_FLOW_PROJECT_ROOT", str(env["root"]))
    created = {}
    assert transition_task_pipeline(
        config_path=str(env["cfg"]),
        current_role="PM",
        assignee="李开发",
        task_name="执行模式门禁",
        task_type="A",
        create_only=True,
        created_state=created,
    )
    task_id = created["task_id"]
    assert _status(env) == "待开始"
    return task_id


def test_execution_mode_is_sticky_and_blocks_silent_change(tmp_path, monkeypatch):
    env = _board(tmp_path)
    task_id = _create_waiting(env, monkeypatch)
    record_execution_mode(str(env["root"]), task_id, "standard")
    with pytest.raises(PolicyError, match="不能改成"):
        record_execution_mode(str(env["root"]), task_id, "lite")
    assert _status(env) == "待开始"


def test_unmarked_advance_is_rejected_on_cli_mcp_and_runner(tmp_path, monkeypatch):
    env = _board(tmp_path)
    task_id = _create_waiting(env, monkeypatch)
    monkeypatch.setenv("YY_FLOW_PROJECT_ROOT", str(env["root"]))

    assert transition_task_pipeline(
        config_path=str(env["cfg"]),
        task_id=task_id,
        current_role="DEV",
        from_status="待开始",
        to_status="进行中",
        assignee="李开发",
        task_type="A",
    ) is False
    assert _status(env) == "待开始"

    with pytest.raises(Exception, match="执行契约"):
        validate_managed_transition(str(env["root"]), task_id, "待开始", "进行中")
    assert _status(env) == "待开始"

    project = ProjectRecord(
        project_id="alpha",
        display_name="alpha",
        org_id="org",
        data_root=str(env["root"]),
        board_file=str(env["board"]),
        board_config=str(env["cfg"]),
        evidence_root=str(env["root"] / "evidence"),
        board_kind="offline",
    )
    card = _read_card(project, task_id)
    principal = AuthContext(
        principal_id="os-user",
        org_id="org",
        grants={},
        disabled=False,
        role="DEV",
        token_scopes=frozenset({"task.transition"}),
    )
    with pytest.raises(Exception):
        _transition_task(
            {
                "task_id": task_id,
                "from_status": "待开始",
                "to_status": "进行中",
                "assignee": "李开发",
                "task_type": "A",
                "expected_version": task_version(card),
            },
            project,
            principal,
        )
    assert _status(env) == "待开始"


def test_registered_standard_without_checkpoint_keeps_status(tmp_path, monkeypatch):
    env = _board(tmp_path)
    task_id = _create_waiting(env, monkeypatch)
    record_execution_mode(str(env["root"]), task_id, "standard")
    monkeypatch.setenv("YY_FLOW_PROJECT_ROOT", str(env["root"]))
    assert transition_task_pipeline(
        config_path=str(env["cfg"]),
        task_id=task_id,
        current_role="DEV",
        from_status="进行中",
        to_status="审查中",
        assignee="周审查",
        task_type="A",
    ) is False
    assert _status(env) == "待开始"
    with pytest.raises(Exception, match="检查点"):
        validate_managed_transition(str(env["root"]), task_id, "进行中", "审查中")
    policy = env["root"] / "workflow_policies" / f"{task_id}.json"
    policy.write_text("{", encoding="utf-8")
    assert transition_task_pipeline(
        config_path=str(env["cfg"]),
        task_id=task_id,
        current_role="DEV",
        from_status="待开始",
        to_status="进行中",
        assignee="李开发",
        task_type="A",
    ) is False
    assert _status(env) == "待开始"


def test_standard_checkpoint_contradiction_does_not_downgrade(tmp_path):
    data = tmp_path / "data"
    record_execution_mode(str(data), "T2001", "standard")
    folder = data / "runner_checkpoints" / "demo"
    folder.mkdir(parents=True)
    checkpoint = RunnerCheckpoint(
        task_id="T2001",
        project_id="demo",
        state="BUILDING",
        current_role="BUILDER",
        execution_options={"workflow_policy": {"execution_mode": "lite", "profile_id": "lite"}},
    )
    (folder / "T2001.json").write_text(json.dumps(checkpoint.to_dict()), encoding="utf-8")
    with pytest.raises(Exception, match="互相矛盾"):
        validate_managed_transition(str(data), "T2001", "进行中", "审查中")


def test_previous_receipt_cannot_be_reused(tmp_path):
    data = tmp_path / "data"
    record_execution_mode(str(data), "T2002", "standard")
    folder = data / "runner_checkpoints" / "demo"
    folder.mkdir(parents=True)
    checkpoint = RunnerCheckpoint(
        task_id="T2002",
        project_id="demo",
        state="REVIEWING",
        current_role="REVIEWER",
        reviewer_invocation_id="inv-current",
        evidence_ids=("evi-old",),
        execution_options={"workflow_policy": {"execution_mode": "standard", "profile_id": "standard"}},
        execution_spec_snapshot={"project_root": str(tmp_path), "baseline_commit": "b" * 40},
    )
    (folder / "T2002.json").write_text(json.dumps(checkpoint.to_dict()), encoding="utf-8")
    from scripts._lib.core.evidence_schema import EvidenceMetadata, EvidenceRecord, EvidenceType
    from scripts._lib.core.evidence_store import EvidenceStore

    store = EvidenceStore(str(tmp_path / "user_data" / "runner_evidence"))
    store.append(EvidenceRecord(
        evidence_id="evi-old",
        evidence_type=EvidenceType.TASK_TRANSITION,
        baseline_commit="b" * 40,
        result_commit="c" * 40,
        artifacts=(),
        metadata=EvidenceMetadata(
            project_id="demo",
            task_id="T2002",
            actor_role="REVIEWER",
            host_id="host",
            adapter="host",
            host_session_id="sess-old",
            host_invocation_id="inv-old",
            is_real_host=True,
            workspace_mode="workspace_read",
            transition_from="REVIEWING",
            transition_to="TESTING",
            created_at=1.0,
            extra={"dispatch_round": "1"},
        ),
    ))
    with pytest.raises(Exception, match="上一轮"):
        validate_managed_transition(str(data), "T2002", "审查中", "测试中", "evi-old")


def test_builder_dispatch_rejects_prewritten_head_and_native_receipt_stays_unverified():
    assert builder_dispatch_baseline_problem("a" * 40, "b" * 40, None)
    assert builder_dispatch_baseline_problem("b" * 40, "b" * 40, None) is None
    assert builder_dispatch_baseline_problem("c" * 40, "b" * 40, "c" * 40) is None
    with pytest.raises(NativeReceiptRejected) as raised:
        verify_cursor_task_receipt({"role": "DEV", "done": True})
    assert raised.value.reason == "RECEIPT_UNVERIFIED"
    assert "Runner" in raised.value.guidance
    assert "legacy-single" in raised.value.guidance


def test_checkpoint_without_any_mode_rejects_protected_transitions(tmp_path):
    data = tmp_path / "data"
    folder = data / "runner_checkpoints" / "demo"
    folder.mkdir(parents=True)
    checkpoint = RunnerCheckpoint(
        task_id="T2003",
        project_id="demo",
        state="REVIEWING",
        current_role="REVIEWER",
        evidence_ids=("evi-old",),
    )
    (folder / "T2003.json").write_text(json.dumps(checkpoint.to_dict()), encoding="utf-8")
    for source, target in (
        ("进行中", "审查中"),
        ("审查中", "测试中"),
        ("测试中", "已完成"),
        ("已完成", "已验收"),
        ("进行中", "已完成"),
    ):
        with pytest.raises(Exception, match="执行契约"):
            validate_managed_transition(str(data), "T2003", source, target, "evi-old")


def test_three_entries_record_the_same_contract_before_claim(tmp_path, monkeypatch):
    env = _board(tmp_path / "cli")
    monkeypatch.setenv("YY_FLOW_PROJECT_ROOT", str(env["root"]))
    created = {}
    assert transition_task_pipeline(
        config_path=str(env["cfg"]),
        current_role="PM",
        assignee="李开发",
        task_name="命令行领取前登记",
        task_type="A",
        create_only=True,
        created_state=created,
        execution_mode="standard",
    )
    task_id = created["task_id"]
    assert _status(env) == "待开始"
    policy = json.loads((env["root"] / "workflow_policies" / f"{task_id}.json").read_text(encoding="utf-8"))
    assert policy["execution_mode"] == "standard"
    with pytest.raises(Exception, match="检查点"):
        validate_managed_transition(str(env["root"]), task_id, "进行中", "审查中")

    mcp_root = tmp_path / "mcp"
    mcp_env = _board(mcp_root)
    monkeypatch.setenv("YY_FLOW_PROJECT_ROOT", str(mcp_env["root"]))
    project = ProjectRecord(
        project_id="alpha",
        display_name="alpha",
        org_id="org",
        data_root=str(mcp_env["root"]),
        board_file=str(mcp_env["board"]),
        board_config=str(mcp_env["cfg"]),
        evidence_root=str(mcp_env["root"] / "evidence"),
        board_kind="offline",
    )
    principal = AuthContext(
        principal_id="os-user",
        org_id="org",
        grants={},
        disabled=False,
        role="PM",
        token_scopes=frozenset({"task.transition"}),
    )

    class Ledger:
        def bind(self, **kwargs):
            self.kwargs = kwargs

    created_mcp = _create_task(
        {
            "idempotency_key": "create-mode-001",
            "name": "MCP领取前登记",
            "type": "A",
            "assignee": "李开发",
            "execution_mode": "lite",
        },
        project,
        principal,
        frozenset({"task.transition"}),
        Ledger(),
        "digest",
        {},
    )
    mcp_id = created_mcp["task_id"]
    cards = json.loads(mcp_env["board"].read_text(encoding="utf-8"))
    assert cards[0]["status"] == "待开始"
    mcp_policy = json.loads((mcp_env["root"] / "workflow_policies" / f"{mcp_id}.json").read_text(encoding="utf-8"))
    assert mcp_policy["execution_mode"] == "lite"

    unmarked = _create_task(
        {
            "idempotency_key": "create-mode-002",
            "name": "MCP未登记",
            "type": "A",
            "assignee": "李开发",
        },
        project,
        principal,
        frozenset({"task.transition"}),
        Ledger(),
        "digest-2",
        {},
    )
    with pytest.raises(Exception, match="执行契约"):
        validate_managed_transition(str(mcp_env["root"]), unmarked["task_id"], "待开始", "进行中")


def test_runner_start_records_explicit_contract_and_keeps_status_on_conflict(tmp_path, monkeypatch):
    env = _board(tmp_path / "runner")
    monkeypatch.setenv("YY_FLOW_PROJECT_ROOT", str(env["root"]))
    created = {}
    assert transition_task_pipeline(
        config_path=str(env["cfg"]),
        current_role="PM",
        assignee="李开发",
        task_name="Runner契约冲突",
        task_type="A",
        create_only=True,
        created_state=created,
        execution_mode="lite",
    )
    task_id = created["task_id"]
    cards = json.loads(env["board"].read_text(encoding="utf-8"))
    cards[0]["process"] = "需求: 冲突检查。验收标准: 保持原状态"
    cards[0]["updated_at"] = "1.0"
    env["board"].write_text(json.dumps(cards, ensure_ascii=False), encoding="utf-8")
    config_dir = env["root"] / "config"
    config_dir.mkdir(exist_ok=True)
    (config_dir / "workflow.config.yaml").write_text(env["cfg"].read_text(encoding="utf-8"), encoding="utf-8")
    from scripts._lib.core.production_runner import ProductionRunner
    from scripts._lib.core.runner_checkpoint_store import RunnerCheckpointStore
    from scripts._lib.core.task_spec_loader import load_task_execution_spec
    from dataclasses import replace

    spec = load_task_execution_spec(
        project_root=str(env["root"]),
        task_id=task_id,
        authority_root=str(env["root"]),
        overrides={"workflow_profile": "standard"},
    )
    spec = replace(spec, workflow_profile="standard")
    runner = ProductionRunner(checkpoint_store=RunnerCheckpointStore(
        data_root=str(env["root"]),
        project_root=str(env["root"]),
        project_id="demo",
    ))
    result = runner.start(spec)
    assert result.success is False
    assert "不能改成" in result.message
    assert _status(env) == "待开始"
    kept = json.loads((env["root"] / "workflow_policies" / f"{task_id}.json").read_text(encoding="utf-8"))
    assert kept["execution_mode"] == "lite"


def test_isolated_worktree_requirement_is_stated_for_standard_inherit():
    source = (ROOT / "scripts" / "_lib" / "core" / "production_runner.py").read_text(encoding="utf-8")
    assert "不能按 Standard 自动准出" in source
    assert 'workspace_mode != "branch"' in source

"""Evidence replay for Runner-managed tasks; standalone workflows remain compatible."""
import glob
import json
import os
from dataclasses import fields

from .agent_schema import AgentHandle, HostCapabilities, ConfirmationResult
from .evidence_gate import EvidenceGate, EvidenceValidationContext
from .evidence_schema import EvidenceType, EvidenceGateError
from .evidence_store import EvidenceStore
from .runner_schema import RunnerCheckpoint


def _reject_previous_receipt(checkpoint, record, role):
    """本轮派发标识不一致时，禁止复用上一轮回执。"""
    invocation = {
        "BUILDER": checkpoint.builder_invocation_id,
        "REVIEWER": checkpoint.reviewer_invocation_id,
        "QA": checkpoint.qa_invocation_id,
    }.get(role)
    if invocation and record.metadata.host_invocation_id != invocation:
        raise EvidenceGateError("证据不是本轮角色派发的回执，禁止复用上一轮。")
    current_round = ""
    if isinstance(checkpoint.execution_options, dict) or checkpoint.execution_options:
        current_round = str((checkpoint.execution_options or {}).get("dispatch_round") or "")
    recorded_round = str((record.metadata.extra or {}).get("dispatch_round") or "")
    if current_round and recorded_round and current_round != recorded_round:
        raise EvidenceGateError("证据绑定的派发轮次与当前轮次不一致，禁止复用上一轮。")
    if record.metadata.project_id != checkpoint.project_id or record.metadata.task_id != checkpoint.task_id:
        raise EvidenceGateError("证据未绑定当前项目或任务。")


def replay_record(store, record, checkpoint, role, source, target, *, commands=None):
    meta = record.metadata
    snapshot = checkpoint.execution_spec_snapshot
    caps = {}
    for field in fields(HostCapabilities):
        if field.name != 'extra':
            key = 'capability_' + field.name
            if key not in meta.extra:
                raise EvidenceGateError('Missing recorded capability: ' + key)
            caps[field.name] = meta.extra[key]
    expected = None
    if role == 'QA':
        expected = {'acceptance_criteria_hash': snapshot.get('acceptance_criteria_hash')}
        if commands is not None:
            expected['required_test_commands'] = tuple(commands) + (
                f"git diff --check {snapshot.get('baseline_commit')}..{checkpoint.candidate_commit} --",)
    confirmation = None
    if role == 'PM':
        confirmation = ConfirmationResult(checkpoint.confirmation_request_id, 'accept', True, True)
    gate = EvidenceGate(store, checkpoint.worktree_path or snapshot['project_root'])
    return gate.validate_evidence(record.evidence_id, EvidenceValidationContext(
        project_id=checkpoint.project_id, task_id=checkpoint.task_id,
        actor_role=role, transition_from=source, transition_to=target,
        baseline_commit=snapshot.get('baseline_commit'), result_commit=checkpoint.candidate_commit,
        expected_invocation_id=meta.host_invocation_id, expected_adapter=meta.adapter,
        expected_workspace_mode='user_confirmation' if role == 'PM' else ('workspace_write' if role == 'BUILDER' else 'workspace_read'),
        expected_evidence_type=EvidenceType.USER_CONFIRMATION if role == 'PM' else EvidenceType.TASK_TRANSITION,
        host_handle=AgentHandle(meta.host_session_id, meta.host_id, is_real_host=True),
        expected_capabilities=HostCapabilities(**caps), expected_metadata=expected,
        require_qa_semantics=role == 'QA', confirmation_result=confirmation,
    ))


def _policy_api():
    try:
        from .workflow_policy import execution_mode_of, load_policy_file
    except ImportError:
        from workflow_policy import execution_mode_of, load_policy_file
    return execution_mode_of, load_policy_file


def _load_registered_policy(data_root, task_id):
    execution_mode_of, load_policy_file = _policy_api()
    try:
        policy = load_policy_file(data_root, task_id) or {}
    except json.JSONDecodeError as exc:
        raise EvidenceGateError(
            "策略文件损坏，保留原状态。恢复方式：修复 workflow_policies 中该任务的 JSON 后重试。"
            "不得静默降级或放行。"
        ) from exc
    except Exception as exc:
        if type(exc).__name__ == "PolicyError":
            raise EvidenceGateError(
                str(exc) + " 保留原状态。恢复方式：按提示修正策略文件后再流转。"
            ) from exc
        raise
    return policy, execution_mode_of(policy)


def _load_checkpoint(path):
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        return RunnerCheckpoint.from_dict(payload)
    except Exception as exc:
        raise EvidenceGateError(
            "Runner 检查点损坏或无法读取，保留原状态。恢复方式：用 Runner resume 迁移检查点，"
            "或从备份恢复该 json。不得静默放行。"
        ) from exc


def validate_managed_transition(data_root, task_id, source, target, evidence_id=None):
    protected = {
        ('进行中', '审查中'): ('BUILDER', 'BUILDING', 'REVIEWING'),
        ('审查中', '测试中'): ('REVIEWER', 'REVIEWING', 'TESTING'),
        ('测试中', '已完成'): ('QA', 'TESTING', 'PENDING_USER_ACCEPTANCE'),
        ('已完成', '已验收'): ('PM', 'PENDING_USER_ACCEPTANCE', 'ACCEPTED'),
    }
    if not task_id:
        return
    policy, mode = _load_registered_policy(data_root, task_id)
    matches = glob.glob(os.path.join(glob.escape(data_root), 'runner_checkpoints', '*', task_id + '.json'))
    if not matches:
        if mode is None:
            raise EvidenceGateError(
                "历史任务未登记执行契约，保留原状态。只读查阅不受影响。"
                "继续流转前必须显式选定并记录 standard、lite、docs-short 或 legacy-single。"
            )
        if mode == "legacy-single":
            return
        if mode in ("lite", "docs-short") and (source, target) == ("进行中", "已完成"):
            raise EvidenceGateError("轻量完成缺少已绑定的 Runner 证据，不能放行。")
        proving = (source, target) in protected or (source, target) == ("进行中", "已完成")
        if mode == "standard" and proving:
            raise EvidenceGateError(
                "已登记 standard，但缺少 Runner 检查点，保留原状态。"
                "恢复方式：用 Runner resume 重建检查点；不得静默降级为 lite 或放行。"
                "若确需旧单角色契约，必须显式改记 legacy-single。"
            )
        if not proving:
            return
        raise EvidenceGateError("已登记执行模式缺少可核验的 Runner 检查点，保留原状态。")
    if len(matches) != 1:
        raise EvidenceGateError('Ambiguous Runner checkpoint; select the correct project data root.')
    checkpoint = _load_checkpoint(matches[0])
    execution_mode_of, _load_policy = _policy_api()
    checkpoint_policy = dict(checkpoint.execution_options.get('workflow_policy') or {})
    checkpoint_mode = execution_mode_of(checkpoint_policy)
    if mode and checkpoint_mode and mode != checkpoint_mode:
        raise EvidenceGateError(
            "策略文件与 Runner 检查点的执行模式互相矛盾，保留原状态。"
            "恢复方式：以已登记的策略文件为准修正检查点，或显式重新选定同一种契约。"
            "不得静默降级或放行。"
        )
    proving = (source, target) in protected or (source, target) == ("进行中", "已完成")
    if proving and not mode and not checkpoint_mode:
        raise EvidenceGateError(
            "检查点与策略文件都未登记执行契约，保留原状态。"
            "继续流转前必须显式选定并记录 standard、lite、docs-short 或 legacy-single。"
        )
    if not policy:
        policy = checkpoint_policy
    elif checkpoint_policy and not policy.get("profile_id"):
        policy = dict(policy)
        policy.setdefault("profile_id", checkpoint_policy.get("profile_id"))
    effective = mode or checkpoint_mode
    if effective == "legacy-single":
        return
    if (source, target) == ('进行中', '已完成') and policy.get('profile_id') == 'lite':
        if checkpoint.state in ('CANCELLED', 'APPROVAL_REQUIRED', 'FAILED', 'NEEDS_USER_INPUT'):
            raise EvidenceGateError('Runner is paused or cancelled; resume through Runner before advancing.')
        if not evidence_id or evidence_id not in checkpoint.evidence_ids:
            raise EvidenceGateError('Lite completion requires persisted Verifier evidence.')
        root = checkpoint.execution_spec_snapshot.get('project_root')
        if not root:
            raise EvidenceGateError('Legacy checkpoint needs Runner resume/migration before transition.')
        store = EvidenceStore(os.path.join(root, 'user_data', 'runner_evidence'))
        record = store.read(evidence_id)
        if record.result_commit != checkpoint.candidate_commit:
            raise EvidenceGateError('Lite evidence result_commit is not the current candidate.')
        if record.metadata.host_session_id == checkpoint.builder_session_id:
            raise EvidenceGateError('Lite Verifier session matches Builder.')
        from .agent_schema import AgentHandle, HostCapabilities
        caps = {}
        for name in HostCapabilities.__dataclass_fields__:
            if name == 'extra':
                continue
            key = 'capability_' + name
            if key not in record.metadata.extra:
                raise EvidenceGateError('Lite verifier evidence is missing recorded capabilities.')
            caps[name] = record.metadata.extra[key]
        EvidenceGate(store, root).validate_lite_verifier(
            evidence_id,
            EvidenceValidationContext(
                project_id=checkpoint.project_id,
                task_id=checkpoint.task_id,
                actor_role='VERIFIER',
                transition_from=record.metadata.transition_from,
                transition_to=record.metadata.transition_to,
                baseline_commit=record.baseline_commit,
                result_commit=checkpoint.candidate_commit,
                expected_invocation_id=record.metadata.host_invocation_id,
                expected_adapter=record.metadata.adapter,
                expected_workspace_mode=record.metadata.workspace_mode,
                expected_evidence_type=record.evidence_type,
                host_handle=AgentHandle(
                    record.metadata.host_session_id,
                    record.metadata.host_id,
                    is_real_host=bool(record.metadata.is_real_host),
                ),
                expected_capabilities=HostCapabilities(**caps),
            ),
            builder_session_id=checkpoint.builder_session_id or '',
            require_pass=True,
        )
        return
    if (source, target) == ('进行中', '已完成') and policy.get('profile_id') == 'docs-short':
        if checkpoint.state in ('CANCELLED', 'APPROVAL_REQUIRED', 'FAILED', 'NEEDS_USER_INPUT'):
            raise EvidenceGateError('Runner is paused or cancelled; resume through Runner before advancing.')
        if not evidence_id or evidence_id not in checkpoint.evidence_ids:
            raise EvidenceGateError('Docs short-chain completion requires persisted check evidence.')
        root = checkpoint.execution_spec_snapshot.get('project_root')
        if not root:
            raise EvidenceGateError('Legacy checkpoint needs Runner resume/migration before transition.')
        store = EvidenceStore(os.path.join(root, 'user_data', 'runner_evidence'))
        record = store.read(evidence_id)
        if record.result_commit != checkpoint.candidate_commit or record.metadata.actor_role != 'DOCS_CHECK':
            raise EvidenceGateError('Docs evidence is not bound to the current candidate.')
        if record.metadata.extra.get('verifier_decision') != 'PASS':
            raise EvidenceGateError('Docs evidence did not pass the required checks.')
        return
    if (source, target) not in protected:
        return
    if checkpoint.state in ('CANCELLED', 'APPROVAL_REQUIRED', 'FAILED', 'NEEDS_USER_INPUT'):
        raise EvidenceGateError('Runner is paused or cancelled; resume through Runner before advancing.')
    if not evidence_id or evidence_id not in checkpoint.evidence_ids:
        raise EvidenceGateError('Runner-managed task requires its persisted transition evidence; use run_task.py.')
    root = checkpoint.execution_spec_snapshot.get('project_root')
    if not root:
        raise EvidenceGateError('Legacy checkpoint needs Runner resume/migration before transition.')
    store = EvidenceStore(os.path.join(root, 'user_data', 'runner_evidence'))
    role, before, after = protected[(source, target)]
    record = store.read(evidence_id)
    _reject_previous_receipt(checkpoint, record, role)
    replay_record(store, record, checkpoint, role, before, after,
                  commands=checkpoint.execution_options.get('test_commands') or ('python -m pytest -q',))

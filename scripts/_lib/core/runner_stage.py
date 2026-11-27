# -*- coding: utf-8 -*-
"""Builder、Reviewer、QA 与 Lite Verifier 共用的阶段执行和诊断辅助。

重试次数、暂停条件和 Evidence 字段保持原契约。
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import replace
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from .agent_schema import (
    AgentHandle,
    AgentPermissionRequiredError,
    AgentRequest,
    AgentResult,
    AgentStatus,
    AgentTimeoutError,
)
from .runner_commands import _transient_host_failure_kind
from .runner_schema import RunnerCheckpoint, RunnerState, TaskExecutionSpec


class ProductionRunnerError(Exception):
    pass


class RunnerCancelledError(ProductionRunnerError):
    pass


def _extract_capabilities_extra(caps: Any) -> Dict[str, Any]:
    if not caps:
        return {}
    extra: Dict[str, Any] = {}
    for k, v in caps.__dict__.items():
        if k != "extra":
            extra[f"capability_{k}"] = v
    return extra

def _extract_real_invocation_id(result: AgentResult, handle: AgentHandle, *, diagnostic_only: bool = False) -> Optional[str]:
    """Extract bound identity; failed-turn identity is diagnostic only, never success Evidence."""
    if not isinstance(result, AgentResult) or not isinstance(handle, AgentHandle):
        return None
    if result.status != AgentStatus.SUCCESS and not diagnostic_only:
        return None
    if result.session_id != handle.session_id:
        return None
    if not result.is_real_host or not handle.is_real_host:
        return None

    if getattr(result, "host_invocation_id", None):
        return str(result.host_invocation_id).strip()

    if getattr(result, "partial_results", None):
        for pr in result.partial_results:
            if hasattr(pr, "get"):
                inv = pr.get("invocation_id") or pr.get("host_invocation_id")
                if inv:
                    return str(inv).strip()

    return None

def session_belongs_to_task(session_id: str, task_id: str) -> bool:
    """任务编号按标识边界匹配，取消 T1 不得命中 T10。"""
    if not session_id or not task_id:
        return False
    return re.search(
        rf"(?i)(?<![A-Za-z0-9]){re.escape(task_id)}(?![A-Za-z0-9])",
        session_id,
    ) is not None

def _execution_options_from_spec(spec: TaskExecutionSpec) -> Dict[str, Any]:
    """Persist effective runtime choices so resume cannot silently change hosts or gates."""
    options = {
        "builder_adapter_id": spec.builder_adapter_id,
        "reviewer_adapter_id": spec.reviewer_adapter_id,
        "qa_adapter_id": spec.qa_adapter_id,
        "workspace_mode": spec.workspace_mode,
        "worktree_root": spec.worktree_root,
        "test_commands": list(spec.test_commands),
        "builder_timeout_seconds": spec.builder_timeout_seconds,
        "reviewer_timeout_seconds": spec.reviewer_timeout_seconds,
        "qa_timeout_seconds": spec.qa_timeout_seconds,
        "max_review_cycles": spec.max_review_cycles,
        "max_qa_cycles": spec.max_qa_cycles,
        "max_total_attempts": spec.max_total_attempts,
        "total_wall_clock_timeout_seconds": spec.total_wall_clock_timeout_seconds,
        "host_transient_max_retries": spec.host_transient_max_retries,
        "host_transient_retry_base_seconds": spec.host_transient_retry_base_seconds,
        "host_transient_retry_max_seconds": spec.host_transient_retry_max_seconds,
        "cursor_model": spec.cursor_model,
        "cursor_api_key_env": spec.cursor_api_key_env,
        "cursor_runtime": spec.cursor_runtime,
        "parallel_prerun": bool(spec.parallel_prerun),
    }
    if spec.workflow_policy_payload:
        payload = dict(spec.workflow_policy_payload)
        options["workflow_policy"] = payload
        options["workflow_profile"] = spec.workflow_profile or payload.get("profile_id")
    elif spec.workflow_profile:
        options["workflow_profile"] = spec.workflow_profile
    if spec.workflow_downgrade_authorization:
        options["workflow_downgrade_authorization"] = spec.workflow_downgrade_authorization
    return options

def _wait_retry_delay(runner, task_id: str, delay_seconds: float) -> None:
    """Wait for a host retry while remaining responsive to cancellation."""
    deadline = time.monotonic() + max(0.0, delay_seconds)
    while time.monotonic() < deadline:
        if runner._is_cancellation_requested(task_id):
            raise RunnerCancelledError(f"Task {task_id} cancelled during host retry backoff")
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))

def _dispatch_with_transient_host_retries(
    runner,
    *,
    adapter: Any,
    request: AgentRequest,
    task_id: str,
    state: str,
    role: str,
    timeout_seconds: float,
    checkpoint: RunnerCheckpoint,
    spec: TaskExecutionSpec,
    retry_guard: Optional[Callable[[], bool]] = None,
) -> Tuple[AgentHandle, AgentResult, AgentRequest, RunnerCheckpoint]:
    """Dispatch one semantic role turn with bounded infrastructure retries.

    Only explicit transient service/transport failures are retried.  Each
    retry gets a fresh host session identity, is persisted for audit, and
    does not consume Builder/Reviewer/QA business cycles.  Builder callers
    provide a guard so an ambiguous partial workspace mutation can never be
    replayed automatically.
    """
    current_request = request
    retry_index = 0
    max_retries = int(spec.host_transient_max_retries)
    while True:
        handle: Optional[AgentHandle] = None
        result: Optional[AgentResult] = None
        failure: Optional[BaseException] = None
        try:
            runner._record_pre_granted_approval(
                adapter,
                current_request,
                bool(current_request.extra_context.get("pre_granted_approval")),
            )
            handle = adapter.dispatch_agent(current_request)
            if role == "BUILDER" and hasattr(adapter, "get_agent_id"):
                try:
                    h_agent_id = adapter.get_agent_id(handle)
                    if h_agent_id and getattr(checkpoint, "builder_session_id", None) != h_agent_id:
                        checkpoint = replace(checkpoint, builder_session_id=h_agent_id)
                        runner.checkpoint_store.save_checkpoint(checkpoint)
                except Exception:
                    pass
            with runner._lock:
                runner._active_handles[task_id] = handle
            result = runner._wait_for_result_cancellable(
                adapter,
                handle,
                timeout_seconds=timeout_seconds,
                task_id=task_id,
            )
        except (RunnerCancelledError, AgentPermissionRequiredError):
            raise
        except Exception as exc:
            failure = exc
        finally:
            with runner._lock:
                runner._active_handles.pop(task_id, None)

        retry_kind = _transient_host_failure_kind(failure or result)
        proposed_delay = min(
            float(spec.host_transient_retry_max_seconds),
            float(spec.host_transient_retry_base_seconds) * (2 ** retry_index),
        )
        can_retry = retry_kind is not None and retry_index < max_retries
        blocked_outcome: Optional[str] = None
        if can_retry and retry_guard is not None and not retry_guard():
            can_retry = False
            blocked_outcome = "TRANSIENT_RETRY_BLOCKED_WORKSPACE_CHANGED"
        started_at, elapsed_base = runner._run_timing.get(
            task_id,
            (time.time(), checkpoint.active_elapsed_seconds),
        )
        active_elapsed = max(
            checkpoint.active_elapsed_seconds,
            elapsed_base + max(0.0, time.time() - started_at),
        )
        remaining_wall_clock = max(
            0.0,
            float(spec.total_wall_clock_timeout_seconds) - active_elapsed,
        )
        if can_retry and proposed_delay >= remaining_wall_clock:
            can_retry = False
            blocked_outcome = "TRANSIENT_RETRY_BLOCKED_WALL_CLOCK_BUDGET"

        if not can_retry:
            if blocked_outcome:
                history = list(checkpoint.host_attempt_history)
                history.append({
                    "role": role,
                    "session_id": current_request.session_id,
                    "host_invocation_id": (
                        _extract_real_invocation_id(result, handle)
                        if result is not None and handle is not None else None
                    ),
                    "outcome": blocked_outcome,
                    "failure_kind": retry_kind,
                    "created_at": time.time(),
                })
                checkpoint = replace(
                    checkpoint,
                    active_elapsed_seconds=active_elapsed,
                    host_attempt_history=tuple(history[-32:]),
                    updated_at=time.time(),
                )
                runner.checkpoint_store.save_checkpoint(checkpoint)
            if failure is not None:
                raise failure
            if handle is None or result is None:
                raise ProductionRunnerError("Host dispatch produced no handle or result")
            return handle, result, current_request, checkpoint

        if handle is not None and failure is not None:
            try:
                cancelled = adapter.cancel_agent(handle)
                if cancelled is False:
                    raise ProductionRunnerError("Host did not acknowledge cancellation")
            except Exception as cleanup_error:
                raise ProductionRunnerError(
                    "Cannot confirm failed host cancellation; refusing overlapping retry"
                ) from cleanup_error

        retry_index += 1
        delay = proposed_delay
        invocation_id = (
            _extract_real_invocation_id(result, handle)
            if result is not None and handle is not None else None
        )
        history = list(checkpoint.host_attempt_history)
        history.append({
            "role": role,
            "session_id": current_request.session_id,
            "host_invocation_id": invocation_id,
            "outcome": "TRANSIENT_HOST_RETRY",
            "failure_kind": retry_kind,
            "retry_index": retry_index,
            "delay_seconds": delay,
            "created_at": time.time(),
        })
        new_session_id = (
            f"{request.session_id}_hostretry{retry_index}_{int(time.time() * 1000)}"
        )
        session_field = {
            "BUILDER": "builder_session_id",
            "REVIEWER": "reviewer_session_id",
            "QA": "qa_session_id",
            "VERIFIER": "verifier_session_id",
        }[role]
        checkpoint = replace(
            checkpoint,
            **{
                session_field: new_session_id,
                "active_elapsed_seconds": active_elapsed,
                "host_attempt_history": tuple(history[-32:]),
                "last_error": None,
                "updated_at": time.time(),
            },
        )
        runner.checkpoint_store.save_checkpoint(checkpoint)
        runner._emit_progress(
            task_id=task_id,
            state=state,
            role=role,
            event="host_transient_retrying",
            message=(
                f"Transient host failure ({retry_kind}); retry "
                f"{retry_index}/{max_retries} after {delay:g}s"
            ),
        )
        runner._wait_retry_delay(task_id, delay)
        current_request = replace(
            current_request,
            session_id=new_session_id,
            prompt=current_request.prompt.replace(
                current_request.session_id,
                new_session_id,
            ),
        )

def _sanitize_diagnostic(runner, value: Any, limit: int = 4000) -> str:
    text = "" if value is None else str(value)
    try:
        if runner.evidence_store is not None:
            text = runner.evidence_store._mask_text(text)
    except Exception:
        text = "***MASKED***"
    text = re.sub(
        r"(?i)(authorization|cookie|password|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*\S+",
        r"\1=***MASKED***",
        text,
    )
    return text[-limit:]

def _status_approval_diagnostics(runner, diagnostics: Mapping[str, Any]) -> Dict[str, Any]:
    """Expose actionable denial metadata without replaying persisted host transcripts."""
    if not diagnostics:
        return {}
    result: Dict[str, Any] = {}
    for key in (
        "host_session_id",
        "host_invocation_id",
        "host_exit_code",
        "denied_command",
        "host_message",
    ):
        if key not in diagnostics:
            continue
        value = diagnostics[key]
        result[key] = value if key == "host_exit_code" else runner._sanitize_diagnostic(value, 1000)
    denied_actions = diagnostics.get("denied_actions", ())
    if isinstance(denied_actions, (list, tuple)):
        result["denied_actions"] = [
            {
                "action": runner._sanitize_diagnostic(item.get("action"), 200),
                "display_name": runner._sanitize_diagnostic(item.get("display_name"), 200),
            }
            for item in denied_actions
            if isinstance(item, Mapping)
        ]
    tool_events = diagnostics.get("tool_events")
    if tool_events:
        result["tool_events_persisted"] = True
        result["tool_events_stored_chars"] = len(str(tool_events))
    return result

def _permission_checkpoint(runner, checkpoint, error):
    """Persist bounded host diagnostics without treating permission retries as repairs."""
    diagnostic = {}
    for key, value in getattr(error, 'diagnostics', {}).items():
        if key == 'host_exit_code' and isinstance(value, int):
            diagnostic[key] = value
        elif key == 'denied_actions' and isinstance(value, (list, tuple)):
            diagnostic[key] = tuple({
                'action': runner._sanitize_diagnostic(item.get('action'), 200),
                'display_name': runner._sanitize_diagnostic(item.get('display_name'), 200),
            } for item in value if isinstance(item, Mapping))
        else:
            # Full tool streams stay bounded; the actionable denial fields
            # above remain structured and queryable.
            diagnostic[key] = runner._sanitize_diagnostic(value, 12000 if key == 'tool_events' else 4000)
    for key in tuple(diagnostic):
        if isinstance(diagnostic[key], str):
            diagnostic[key] = re.sub(r'--dangerously-skip-permissions', '[blocked bypass suggestion]', diagnostic[key])
    return replace(checkpoint,
        total_attempts=max(0, checkpoint.total_attempts - 1),
        approval_attempts=checkpoint.approval_attempts + 1,
        approval_diagnostics=diagnostic,
        review_cycle=max(0, checkpoint.review_cycle - (checkpoint.current_role == 'REVIEWER')),
        qa_cycle=max(0, checkpoint.qa_cycle - (checkpoint.current_role == 'QA')),
    )

def _is_cancellation_requested(runner, task_id: str) -> bool:
    try:
        data = runner.checkpoint_store.query_status(task_id)
    except Exception:
        return False
    return bool(data and data.get("state") == RunnerState.CANCELLED.value)

def _wait_for_result_cancellable(
    runner,
    adapter: Any,
    handle: AgentHandle,
    timeout_seconds: float,
    task_id: str,
) -> AgentResult:
    """在原 Runner 进程中轮询跨进程取消标记，并由持有真实句柄的 Adapter 取消 Host。"""
    result_box: Dict[str, Any] = {}
    done = threading.Event()

    def _wait() -> None:
        try:
            result_box["result"] = adapter.wait_for_result(handle, timeout_seconds=timeout_seconds)
        except BaseException as exc:
            result_box["error"] = exc
        finally:
            done.set()

    timeout_seconds = max(0.001, float(timeout_seconds))
    session_name = handle.session_id.lower()
    role = (
        "VERIFIER" if "verifier" in session_name
        else "REVIEWER" if "reviewer" in session_name
        else "QA" if "qa" in session_name
        else "BUILDER"
    )
    state = {
        "VERIFIER": RunnerState.VERIFYING.value,
        "REVIEWER": RunnerState.REVIEWING.value,
        "QA": RunnerState.QA_TESTING.value,
        "BUILDER": RunnerState.BUILDING.value,
    }[role]
    started_wait = time.monotonic()
    next_progress = started_wait + 15.0
    deadline = time.monotonic() + timeout_seconds
    waiter = threading.Thread(target=_wait, name=f"yy-flow-wait-{task_id}", daemon=True)
    waiter.start()
    while not done.wait(min(0.1, max(0.001, deadline - time.monotonic()))):
        if runner._is_cancellation_requested(task_id):
            try:
                adapter.cancel_agent(handle)
            finally:
                raise RunnerCancelledError(f"Task {task_id} was cancelled by user command.")
        now = time.monotonic()
        if now >= next_progress:
            elapsed = int(now - started_wait)
            timing = runner._run_timing.get(task_id)
            if timing is not None:
                try:
                    current = runner.checkpoint_store.load_checkpoint(task_id)
                    if current is not None:
                        active = max(current.active_elapsed_seconds, timing[1] + max(0.0, time.time() - timing[0]))
                        runner.checkpoint_store.save_checkpoint(replace(
                            current, active_elapsed_seconds=active, updated_at=time.time(),
                        ))
                except Exception:
                    adapter.cancel_agent(handle)
                    raise
            runner._emit_progress(
                task_id=task_id,
                state=state,
                role=role,
                event="stage_waiting",
                message=(
                    f"Waiting for {role} host session {handle.session_id}; "
                    f"elapsed={elapsed}s; no completion event received yet"
                ),
            )
            next_progress = now + 15.0
        if time.monotonic() >= deadline:
            try:
                adapter.cancel_agent(handle)
            finally:
                raise AgentTimeoutError(
                    f"Host session '{handle.session_id}' exceeded Runner deadline after {timeout_seconds}s"
                )

    if runner._is_cancellation_requested(task_id):
        try:
            adapter.cancel_agent(handle)
        finally:
            raise RunnerCancelledError(f"Task {task_id} was cancelled by user command.")
    if "error" in result_box:
        raise result_box["error"]
    result = result_box.get("result")
    if not isinstance(result, AgentResult):
        raise ProductionRunnerError("Host adapter returned an invalid AgentResult (Fail-Closed).")
    return result

def _find_bound_evidence(
    runner,
    checkpoint: RunnerCheckpoint,
    role: str,
    candidate_commit: str,
    transition_to: str,
    spec: TaskExecutionSpec,
) -> Optional[str]:
    """Find durable, integrity-checked Evidence for one exact candidate."""
    if runner.evidence_store is None:
        return None
    for evidence_id in reversed(checkpoint.evidence_ids):
        try:
            record = runner.evidence_store.read(evidence_id)
        except Exception:
            continue
        meta = record.metadata
        if (
            meta.project_id == spec.project_id
            and meta.task_id == spec.task_id
            and meta.actor_role == role
            and meta.transition_to == transition_to
            and meta.is_real_host
            and record.baseline_commit == spec.baseline_commit
            and record.result_commit == candidate_commit
        ):
            extra = dict(meta.extra)
            stored_contract = extra.get("contract_hash")
            stored_acceptance = extra.get("acceptance_criteria_hash")
            if stored_contract not in (None, spec.requirement_hash):
                continue
            if stored_acceptance not in (None, spec.acceptance_criteria_hash):
                continue
            return evidence_id
    return None

# -*- coding: utf-8 -*-
"""候选冻结后的 Standard 并行预跑。

默认不启用。开启后，Reviewer 只读审查与预先批准的本地确定性命令并行执行。
预跑使用独立工作目录、临时目录、端口和数据库文件，不与 Reviewer 工作区混用。
用户等待时间与额外机器时间分栏记录，二者不相减。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from .required_proof import is_build_command
from .runner_commands import (
    _build_qa_subprocess_env,
    _summarize_qa_command_output,
    _validate_qa_test_command,
)


_PRESERVE = {"INVALIDATED", "BLOCKED"}
_NETWORK_MARKERS = ("http://", "https://", "curl", "wget", "pip", "ssh")


def dependency_fingerprint(commands: Sequence[str]) -> str:
    body = {
        "commands": [str(item) for item in commands],
        "python": os.path.realpath(sys.executable) if sys.executable else "",
        "policy": "local-deterministic-v1",
    }
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def environment_id() -> str:
    body = {
        "python_version": platform.python_version(),
        "platform": sys.platform,
        "isolation": "workdir+temp+port+database",
        "network": "local-only",
    }
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:32]


def _empty_task() -> Dict[str, Any]:
    return {
        "user_wait_seconds": 0.0,
        "machine_seconds_reused": 0.0,
        "machine_seconds_invalidated": 0.0,
        "machine_seconds_blocked": 0.0,
        "records": {},
    }


def _placeholder(command: str, reason: str) -> Dict[str, Any]:
    return {
        "command": command,
        "exit_code": 1,
        "duration_seconds": 0.0,
        "output_hash": "",
        "summary": reason,
        "counts": {},
        "collected": 0,
        "executed": 0,
        "compile_failed": False,
        "no_tests_detected": True,
        "status": reason,
        "cwd": "",
        "output_excerpt": reason,
    }


class ParallelPrerunCoordinator:
    """按候选保存预跑记录。晚到结果只能归档，不能覆盖已作废或已阻塞的状态。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._root = ""
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._threads: Dict[str, Dict[str, threading.Thread]] = {}
        self._events: Dict[str, Dict[str, threading.Event]] = {}

    def configure(self, root: str) -> None:
        root = os.path.realpath(root)
        with self._lock:
            if self._root == root:
                return
            self._root = root
            os.makedirs(root, exist_ok=True)

    def begin(
        self,
        *,
        task_id: str,
        candidate_commit: str,
        commands: Sequence[str],
        source_worktree: str,
        baseline_commit: str,
        ledger_root: str,
        cancel_check: Callable[[], bool],
        timeout_seconds: float,
    ) -> None:
        self.configure(ledger_root)
        command_list = tuple(str(item) for item in commands)
        fingerprint = dependency_fingerprint(command_list)
        env_id = environment_id()
        with self._lock:
            task = self._load_task(task_id)
            existing = task["records"].get(candidate_commit)
            if existing and existing.get("dependency_fingerprint") == fingerprint:
                return
            event = threading.Event()
            record = {
                "candidate_commit": candidate_commit,
                "status": "RUNNING",
                "commands": list(command_list),
                "dependency_fingerprint": fingerprint,
                "environment_id": env_id,
                "baseline_commit": baseline_commit,
                "source_worktree": os.path.realpath(source_worktree),
                "reviewer_work_dir": os.path.realpath(source_worktree),
                "work_dir": "",
                "temp_dir": "",
                "database_path": "",
                "port": 0,
                "reused": False,
                "invalidated_reason": "",
                "blocked_reason": "",
                "observations": [],
                "late_archive": None,
                "machine_seconds": 0.0,
                "machine_accounted": False,
                "machine_bucket": "",
                "machine_reclassified": False,
                "user_wait_accounted": False,
                "user_wait_seconds": 0.0,
                "started_monotonic": time.monotonic(),
                "reviewer_finished_monotonic": None,
                "finished_monotonic": None,
                "generation": uuid.uuid4().hex,
            }
            task["records"][candidate_commit] = record
            self._events.setdefault(task_id, {})[candidate_commit] = event
            self._persist(task_id, task)
            generation = record["generation"]
        thread = threading.Thread(
            target=self._run,
            name=f"yy-prerun-{task_id}",
            args=(
                task_id,
                candidate_commit,
                generation,
                command_list,
                source_worktree,
                baseline_commit,
                cancel_check,
                event,
                float(timeout_seconds),
            ),
            daemon=False,
        )
        with self._lock:
            self._threads.setdefault(task_id, {})[candidate_commit] = thread
        thread.start()

    def note_reviewer_finished(self, task_id: str, candidate_commit: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            record = task["records"].get(candidate_commit)
            if not record:
                return
            if record.get("reviewer_finished_monotonic") is None:
                record["reviewer_finished_monotonic"] = time.monotonic()

    def invalidate(self, task_id: str, candidate_commit: str, reason: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            record = task["records"].get(candidate_commit)
            if not record or record.get("reused"):
                return
            if record["status"] not in _PRESERVE:
                record["status"] = "INVALIDATED"
            record["invalidated_reason"] = reason or record.get("invalidated_reason") or ""
            if record.get("reviewer_finished_monotonic") is None:
                record["reviewer_finished_monotonic"] = time.monotonic()
            self._book_user_wait(task, record, self._reviewer_wait(record))
            if record.get("finished_monotonic") is not None:
                self._book_machine(task, record, "invalidated", float(record.get("machine_seconds") or 0.0))
            self._persist(task_id, task)

    def request_cancel(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            events = []
            for record in task["records"].values():
                if record.get("reused"):
                    continue
                if record["status"] == "RUNNING":
                    record["status"] = "BLOCKED"
                    record["blocked_reason"] = "cancelled"
                elif record["status"] == "READY":
                    record["status"] = "BLOCKED"
                    record["blocked_reason"] = "cancelled"
                if record.get("reviewer_finished_monotonic") is None:
                    record["reviewer_finished_monotonic"] = time.monotonic()
                self._book_user_wait(task, record, self._reviewer_wait(record))
                events.append(self._events.get(task_id, {}).get(record["candidate_commit"]))
            self._persist(task_id, task)
        for event in events:
            if event is not None:
                event.set()

    def join(self, task_id: str, timeout: float, candidate_commit: str = "") -> None:
        with self._lock:
            grouped = self._threads.get(task_id, {})
            if candidate_commit:
                threads = [grouped[candidate_commit]] if candidate_commit in grouped else []
            else:
                threads = list(grouped.values())
        for thread in threads:
            thread.join(max(0.0, timeout))

    def take_for_qa(
        self,
        task_id: str,
        candidate_commit: str,
        commands: Sequence[str],
        *,
        timeout_seconds: float,
    ) -> Optional[Dict[str, Any]]:
        command_list = tuple(str(item) for item in commands)
        fingerprint = dependency_fingerprint(command_list)
        env_id = environment_id()
        self.join(task_id, timeout_seconds, candidate_commit)
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                task = self._load_task(task_id)
            record = task["records"].get(candidate_commit) if task else None
            if not record:
                return None
            if record.get("dependency_fingerprint") != fingerprint or record.get("environment_id") != env_id:
                return None
            if record["status"] == "RUNNING":
                record["status"] = "BLOCKED"
                record["blocked_reason"] = record.get("blocked_reason") or "join_timeout"
                event = self._events.get(task_id, {}).get(candidate_commit)
                if event is not None:
                    event.set()
            finished = record.get("finished_monotonic") or time.monotonic()
            reviewer_done = record.get("reviewer_finished_monotonic") or finished
            started = float(record.get("started_monotonic") or finished)
            if record["status"] == "READY":
                self._book_user_wait(task, record, max(reviewer_done, finished) - started)
                self._book_machine(task, record, "reused", float(record.get("machine_seconds") or 0.0))
                record["reused"] = True
                observations = [dict(item) for item in record.get("observations") or []]
                reusable = True
            elif record["status"] == "INVALIDATED":
                observations = [_placeholder(command, "INVALIDATED") for command in command_list]
                reusable = False
            else:
                observations = [dict(item) for item in record.get("observations") or []]
                if not observations:
                    observations = [_placeholder(command, str(record["status"])) for command in command_list]
                reusable = False
                self._book_user_wait(task, record, max(reviewer_done, finished) - started)
            self._persist(task_id, task)
            evidence = [_evidence_from_observation(item, candidate_commit) for item in observations]
            return {
                "reusable": reusable,
                "status": record["status"],
                "command_results": observations,
                "evidence": evidence,
                "candidate_commit": candidate_commit,
                "dependency_fingerprint": fingerprint,
                "environment_id": env_id,
            }

    def report(self, task_id: str) -> Dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None and self._root:
                task = self._load_task(task_id)
            if not task:
                task = _empty_task()
            records = [self._public_record(item) for item in task["records"].values()]
            records.sort(key=lambda item: str(item.get("candidate_commit")))
            return {
                "user_wait_seconds": round(float(task["user_wait_seconds"]), 6),
                "machine_seconds_reused": round(float(task["machine_seconds_reused"]), 6),
                "machine_seconds_invalidated": round(float(task["machine_seconds_invalidated"]), 6),
                "machine_seconds_blocked": round(float(task["machine_seconds_blocked"]), 6),
                "records": records,
            }

    def _run(
        self,
        task_id: str,
        candidate_commit: str,
        generation: str,
        commands: Sequence[str],
        source_worktree: str,
        baseline_commit: str,
        cancel_check: Callable[[], bool],
        event: threading.Event,
        timeout_seconds: float,
    ) -> None:
        started = time.monotonic()
        checkout = ""
        temp_dir = ""
        sock: Optional[socket.socket] = None
        try:
            with self._lock:
                ledger_root = self._root
            temp_dir = tempfile.mkdtemp(prefix=f"yy-prerun-{task_id.lower()}-")
            checkout = tempfile.mkdtemp(prefix=f"yy-prerun-wt-{task_id.lower()}-")
            database_path = os.path.join(temp_dir, "prerun.sqlite3")
            token = candidate_commit[:12]
            gate_path = os.path.join(ledger_root, f"{task_id}-{token}.gate")
            marker_path = os.path.join(ledger_root, f"{task_id}-{token}.marker")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
            added = _add_worktree(source_worktree, checkout, candidate_commit)
            with self._lock:
                task = self._tasks[task_id]
                record = task["records"][candidate_commit]
                record["work_dir"] = checkout if added else ""
                record["temp_dir"] = temp_dir
                record["database_path"] = database_path
                record["port"] = port
                record["marker_path"] = marker_path
                record["gate_path"] = gate_path
                self._write_live(task_id, task)
                self._persist(task_id, task)
            if not added or _cancelled(event, cancel_check):
                payload = _terminal_payload(commands, "BLOCKED", "isolate_unavailable_or_cancelled", 0.0)
            else:
                payload = _execute_isolated(
                    commands=commands,
                    checkout=checkout,
                    temp_dir=temp_dir,
                    database_path=database_path,
                    port=port,
                    gate_path=gate_path,
                    marker_path=marker_path,
                    candidate_commit=candidate_commit,
                    baseline_commit=baseline_commit,
                    source_worktree=source_worktree,
                    event=event,
                    cancel_check=cancel_check,
                    timeout_seconds=timeout_seconds,
                )
        except Exception as exc:
            payload = _terminal_payload(commands, "BLOCKED", f"prerun_exception:{type(exc).__name__}", max(0.0, time.monotonic() - started))
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            _remove_worktree(source_worktree, checkout)
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            if checkout:
                shutil.rmtree(checkout, ignore_errors=True)
        self._finish(task_id, candidate_commit, generation, payload)

    def _finish(self, task_id: str, candidate_commit: str, generation: str, payload: Mapping[str, Any]) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            record = task["records"].get(candidate_commit)
            if not record or record.get("generation") != generation:
                if record is not None:
                    record["late_archive"] = _archive_payload(payload, "generation_mismatch")
                    self._persist(task_id, task)
                return
            machine_seconds = float(payload.get("machine_seconds") or 0.0)
            record["machine_seconds"] = machine_seconds
            record["finished_monotonic"] = time.monotonic()
            if record["status"] in _PRESERVE:
                record["late_archive"] = _archive_payload(payload, record["status"])
                if not record.get("observations"):
                    record["observations"] = [dict(item) for item in payload.get("observations") or []]
                bucket = "blocked" if record["status"] == "BLOCKED" else "invalidated"
                self._book_machine(task, record, bucket, machine_seconds)
                self._persist(task_id, task)
                self._write_live(task_id, task)
                return
            record["status"] = str(payload.get("status") or "FAILED")
            record["observations"] = [dict(item) for item in payload.get("observations") or []]
            record["blocked_reason"] = str(payload.get("reason") or "")
            if record["status"] == "FAILED":
                self._book_machine(task, record, "invalidated", machine_seconds)
            elif record["status"] in {"NOT_EXECUTED", "BLOCKED"}:
                self._book_machine(task, record, "blocked", machine_seconds)
            self._persist(task_id, task)
            self._write_live(task_id, task)

    def _load_task(self, task_id: str) -> Dict[str, Any]:
        if task_id in self._tasks:
            return self._tasks[task_id]
        path = self._task_path(task_id)
        loaded = _empty_task()
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = json.load(handle)
                if isinstance(raw, dict):
                    loaded["user_wait_seconds"] = float(raw.get("user_wait_seconds") or 0.0)
                    loaded["machine_seconds_reused"] = float(raw.get("machine_seconds_reused") or 0.0)
                    loaded["machine_seconds_invalidated"] = float(raw.get("machine_seconds_invalidated") or 0.0)
                    loaded["machine_seconds_blocked"] = float(raw.get("machine_seconds_blocked") or 0.0)
                    records = raw.get("records") or {}
                    if isinstance(records, dict):
                        loaded["records"] = records
            except (OSError, ValueError, TypeError):
                loaded = _empty_task()
        self._tasks[task_id] = loaded
        return loaded

    def _task_path(self, task_id: str) -> str:
        if not self._root:
            return ""
        return os.path.join(self._root, f"{task_id}.json")

    def _persist(self, task_id: str, task: Mapping[str, Any]) -> None:
        path = self._task_path(task_id)
        if not path:
            return
        os.makedirs(self._root, exist_ok=True)
        payload = {
            "user_wait_seconds": task["user_wait_seconds"],
            "machine_seconds_reused": task["machine_seconds_reused"],
            "machine_seconds_invalidated": task["machine_seconds_invalidated"],
            "machine_seconds_blocked": task["machine_seconds_blocked"],
            "records": {key: _persisted_record(value) for key, value in task["records"].items()},
        }
        temp_path = path + ".tmp_" + uuid.uuid4().hex
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)

    def _write_live(self, task_id: str, task: Mapping[str, Any]) -> None:
        if not self._root:
            return
        live = {
            key: {
                "candidate_commit": key,
                "status": value.get("status"),
                "work_dir": value.get("work_dir"),
                "temp_dir": value.get("temp_dir"),
                "database_path": value.get("database_path"),
                "port": value.get("port"),
                "reviewer_work_dir": value.get("reviewer_work_dir"),
                "marker": value.get("marker_path") or "",
                "gate": value.get("gate_path") or "",
            }
            for key, value in task["records"].items()
        }
        path = os.path.join(self._root, f"{task_id}.live.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(live, handle, ensure_ascii=False)

    def _book_user_wait(self, task: Dict[str, Any], record: Dict[str, Any], seconds: float) -> None:
        if record.get("user_wait_accounted"):
            return
        seconds = round(max(0.0, float(seconds)), 6)
        task["user_wait_seconds"] = round(float(task["user_wait_seconds"]) + seconds, 6)
        record["user_wait_accounted"] = True
        record["user_wait_seconds"] = seconds

    def _book_machine(self, task: Dict[str, Any], record: Dict[str, Any], bucket: str, seconds: float) -> None:
        seconds = round(max(0.0, float(seconds)), 6)
        key = {
            "reused": "machine_seconds_reused",
            "invalidated": "machine_seconds_invalidated",
            "blocked": "machine_seconds_blocked",
        }[bucket]
        if record.get("machine_accounted"):
            previous = str(record.get("machine_bucket") or "")
            if previous == bucket or record.get("machine_reclassified"):
                return
            previous_key = {
                "reused": "machine_seconds_reused",
                "invalidated": "machine_seconds_invalidated",
                "blocked": "machine_seconds_blocked",
            }.get(previous)
            accounted = float(record.get("machine_seconds") or 0.0)
            if previous_key:
                task[previous_key] = round(float(task[previous_key]) - accounted, 6)
            task[key] = round(float(task[key]) + accounted, 6)
            record["machine_bucket"] = bucket
            record["machine_reclassified"] = True
            return
        task[key] = round(float(task[key]) + seconds, 6)
        record["machine_accounted"] = True
        record["machine_bucket"] = bucket
        record["machine_seconds"] = seconds

    @staticmethod
    def _reviewer_wait(record: Mapping[str, Any]) -> float:
        started = float(record.get("started_monotonic") or 0.0)
        finished = record.get("reviewer_finished_monotonic")
        if finished is None:
            return 0.0
        return max(0.0, float(finished) - started)

    @staticmethod
    def _public_record(record: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "candidate_commit": record.get("candidate_commit"),
            "status": record.get("status"),
            "commands": list(record.get("commands") or []),
            "dependency_fingerprint": record.get("dependency_fingerprint"),
            "environment_id": record.get("environment_id"),
            "work_dir": record.get("work_dir"),
            "temp_dir": record.get("temp_dir"),
            "database_path": record.get("database_path"),
            "port": record.get("port"),
            "reviewer_work_dir": record.get("reviewer_work_dir"),
            "reused": bool(record.get("reused")),
            "invalidated_reason": record.get("invalidated_reason") or "",
            "blocked_reason": record.get("blocked_reason") or "",
            "late_archive": record.get("late_archive"),
            "machine_accounted": bool(record.get("machine_accounted")),
            "machine_seconds": record.get("machine_seconds") or 0.0,
            "observations": [
                {
                    "command": item.get("command"),
                    "exit_code": item.get("exit_code"),
                    "collected": item.get("collected"),
                    "executed": item.get("executed"),
                    "compile_failed": item.get("compile_failed"),
                    "no_tests_detected": item.get("no_tests_detected"),
                    "summary": item.get("summary"),
                    "status": item.get("status"),
                    "cwd": item.get("cwd"),
                }
                for item in record.get("observations") or []
            ],
        }


def _cancelled(event: threading.Event, cancel_check: Callable[[], bool]) -> bool:
    if event.is_set():
        return True
    try:
        return bool(cancel_check())
    except Exception:
        return False


def _add_worktree(source_worktree: str, checkout: str, candidate: str) -> bool:
    shutil.rmtree(checkout, ignore_errors=True)
    for _ in range(3):
        proc = subprocess.run(
            ["git", "-C", source_worktree, "worktree", "add", "--detach", checkout, candidate],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0 and os.path.isdir(checkout):
            return True
        time.sleep(0.2)
    return False


def _remove_worktree(source_worktree: str, checkout: str) -> None:
    if not checkout:
        return
    subprocess.run(
        ["git", "-C", source_worktree, "worktree", "remove", "--force", checkout],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    shutil.rmtree(checkout, ignore_errors=True)


def _terminal_payload(commands: Sequence[str], status: str, reason: str, machine_seconds: float) -> Dict[str, Any]:
    observations = []
    for command in commands:
        item = _placeholder(command, status)
        item["summary"] = reason
        observations.append(item)
    return {
        "status": status,
        "reason": reason,
        "machine_seconds": machine_seconds,
        "observations": observations,
        "outcome": "not_success",
    }


def _archive_payload(payload: Mapping[str, Any], preserved_status: str) -> Dict[str, Any]:
    observations = list(payload.get("observations") or [])
    exit_codes = [item.get("exit_code") for item in observations]
    success = bool(observations) and all(item.get("exit_code") == 0 and not item.get("no_tests_detected") for item in observations)
    return {
        "preserved_status": preserved_status,
        "outcome": "success" if success else str(payload.get("status") or "not_success"),
        "exit_codes": exit_codes,
        "machine_seconds": payload.get("machine_seconds") or 0.0,
    }


def _persisted_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    skip = {"started_monotonic", "reviewer_finished_monotonic", "finished_monotonic"}
    return {key: value for key, value in record.items() if key not in skip}


def _evidence_from_observation(item: Mapping[str, Any], candidate_commit: str) -> Dict[str, Any]:
    return {
        "command": item.get("command"),
        "exit_code": item.get("exit_code"),
        "duration_seconds": item.get("duration_seconds") or 0.0,
        "cwd": item.get("cwd") or "",
        "candidate_commit": candidate_commit,
        "output_hash": item.get("output_hash") or "",
        "output_chars": len(str(item.get("output_excerpt") or "")),
        "summary": item.get("summary") or "",
        "counts": dict(item.get("counts") or {}),
        "collected": item.get("collected"),
        "executed": item.get("executed"),
        "compile_failed": bool(item.get("compile_failed")),
        "no_tests_detected": bool(item.get("no_tests_detected")),
        "output_excerpt": str(item.get("output_excerpt") or "")[-4000:],
        "output_truncated": False,
        "excerpt_scope": "full",
    }


def _execute_isolated(
    *,
    commands: Sequence[str],
    checkout: str,
    temp_dir: str,
    database_path: str,
    port: int,
    gate_path: str,
    marker_path: str,
    candidate_commit: str,
    baseline_commit: str,
    source_worktree: str,
    event: threading.Event,
    cancel_check: Callable[[], bool],
    timeout_seconds: float,
) -> Dict[str, Any]:
    with open(database_path, "ab"):
        pass
    env = _build_qa_subprocess_env()
    for name in ("PYTEST_ADDOPTS", "PYTEST_DEBUG_TEMPROOT", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    env.update({
        "TMP": temp_dir,
        "TEMP": temp_dir,
        "TMPDIR": temp_dir,
        "YY_PRERUN_DATABASE": database_path,
        "YY_PRERUN_PORT": str(port),
        "YY_PRERUN_GATE": gate_path,
        "YY_PRERUN_MARKER": marker_path,
        "YY_PRERUN_CANDIDATE": candidate_commit,
        "GIT_TERMINAL_PROMPT": "0",
    })
    observations: List[Dict[str, Any]] = []
    machine_seconds = 0.0
    overall = "READY"
    reason = ""
    for command in commands:
        if _cancelled(event, cancel_check):
            observations.append(_placeholder(command, "BLOCKED"))
            overall = "BLOCKED"
            reason = "cancelled"
            continue
        if command.startswith("git diff --check"):
            args = ["git", "diff", "--check", f"{baseline_commit}..{candidate_commit}", "--"]
            valid = True
        else:
            lowered = command.lower()
            if any(marker in lowered for marker in _NETWORK_MARKERS):
                observations.append(_placeholder(command, "NOT_EXECUTED"))
                overall = "NOT_EXECUTED"
                reason = "non_local_command"
                continue
            valid, error, args = _validate_qa_test_command(
                command, checkout, project_root=source_worktree
            )
            if not valid:
                item = _placeholder(command, "NOT_EXECUTED")
                item["summary"] = error or "NOT_EXECUTED"
                observations.append(item)
                overall = "NOT_EXECUTED"
                reason = error or "command_rejected"
                continue
        cmd_env = dict(env)
        if not command.startswith("git diff --check"):
            wt_py_env = _build_qa_subprocess_env(checkout, args)
            if wt_py_env.get("PYTHONPATH"):
                cmd_env["PYTHONPATH"] = wt_py_env["PYTHONPATH"]
        started = time.monotonic()
        exit_code, output, blocked = _run_cancellable(
            args, checkout, cmd_env, event, cancel_check, timeout_seconds,
        )
        duration = round(max(0.0, time.monotonic() - started), 6)
        machine_seconds += duration
        if command.startswith("git diff --check"):
            summary = {
                "text": f"exit_code={exit_code}",
                "counts": {},
                "collected": None,
                "executed": None,
                "compile_failed": False,
                "no_tests_detected": False,
            }
        else:
            summary = _summarize_qa_command_output(command, exit_code, output)
        output_hash = hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest()
        status = "EXECUTED"
        if blocked:
            status = "BLOCKED"
            overall = "BLOCKED"
            reason = "cancelled"
        elif summary.get("compile_failed"):
            status = "FAILED"
            overall = "FAILED"
            reason = "compile_failed"
        elif (
            not command.startswith("git diff --check")
            and not is_build_command(command)
            and (
                summary.get("no_tests_detected")
                or summary.get("executed") in (0, None)
                or summary.get("collected") in (0, None)
            )
        ):
            status = "NOT_EXECUTED"
            if overall == "READY":
                overall = "NOT_EXECUTED"
                reason = "required_tests_not_executed"
        elif exit_code != 0:
            status = "FAILED"
            overall = "FAILED"
            reason = f"exit_{exit_code}"
        observations.append({
            "command": command,
            "exit_code": exit_code,
            "duration_seconds": duration,
            "output_hash": output_hash,
            "summary": summary["text"],
            "counts": summary["counts"],
            "collected": summary.get("collected"),
            "executed": summary.get("executed"),
            "compile_failed": bool(summary.get("compile_failed")),
            "no_tests_detected": bool(summary.get("no_tests_detected")),
            "status": status,
            "cwd": checkout,
            "output_excerpt": output[-4000:],
        })
        if os.path.normcase(os.path.realpath(checkout)) == os.path.normcase(os.path.realpath(source_worktree)):
            overall = "BLOCKED"
            reason = "isolation_lost"
    return {
        "status": overall,
        "reason": reason,
        "machine_seconds": round(machine_seconds, 6),
        "observations": observations,
    }


def _run_cancellable(
    args: Sequence[str],
    cwd: str,
    env: Mapping[str, str],
    event: threading.Event,
    cancel_check: Callable[[], bool],
    timeout_seconds: float,
) -> tuple:
    proc = subprocess.Popen(
        list(args),
        cwd=cwd,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    deadline = time.monotonic() + float(timeout_seconds)
    while True:
        if _cancelled(event, cancel_check):
            proc.kill()
            stdout, stderr = proc.communicate()
            return 130, (stdout or "") + "\n" + (stderr or ""), True
        try:
            stdout, stderr = proc.communicate(timeout=0.1)
            return int(proc.returncode or 0), (stdout or "") + "\n" + (stderr or ""), False
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                proc.kill()
                stdout, stderr = proc.communicate()
                return 124, (stdout or "") + "\n" + (stderr or ""), False

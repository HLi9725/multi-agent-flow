# -*- coding: utf-8 -*-
"""Wave 0-A D05/D06：文件锁超时、Windows 删除语义、检查点替换与恢复证据目录。"""
import os
import sys
import time

import pytest

from scripts._lib.core import file_lock
from scripts._lib.core.file_lock import (
    LockBusyError,
    acquire_lock,
    release_lock,
    remove_lock_file_if_free,
)
from scripts._lib.core.production_runner import ProductionRunner
from scripts._lib.core.runner_checkpoint_store import RunnerCheckpointStore
from scripts._lib.core.runner_schema import RunnerCheckpoint, RunnerState
import scripts._lib.core.runner_checkpoint_store as checkpoint_store_module


def test_positive_timeout_uses_nonblocking_poll_not_true_blocking(monkeypatch, tmp_path):
    """POSIX/Windows 共用语义：timeout>0 不得调用会忽略超时的真阻塞锁。"""
    calls = {"blocking": 0, "nonblocking": 0}

    def block(_handle):
        calls["blocking"] += 1
        raise AssertionError("timeout>0 不得走真阻塞锁")

    def nonblock(_handle):
        calls["nonblocking"] += 1
        raise BlockingIOError("busy")

    monkeypatch.setattr(file_lock, "_lock_blocking", block)
    monkeypatch.setattr(file_lock, "_lock_nonblocking", nonblock)
    started = time.monotonic()
    with pytest.raises(LockBusyError):
        acquire_lock(str(tmp_path / "poll.lock"), blocking=True, timeout=0.18)
    elapsed = time.monotonic() - started
    assert calls["blocking"] == 0
    assert calls["nonblocking"] >= 1
    assert elapsed < 2.0


def test_zero_timeout_keeps_true_blocking_lock(monkeypatch, tmp_path):
    calls = {"blocking": 0, "nonblocking": 0}

    def block(_handle):
        calls["blocking"] += 1

    def nonblock(_handle):
        calls["nonblocking"] += 1
        raise AssertionError("无超时的真阻塞不得改成非阻塞")

    monkeypatch.setattr(file_lock, "_lock_blocking", block)
    monkeypatch.setattr(file_lock, "_lock_nonblocking", nonblock)
    handle = acquire_lock(str(tmp_path / "block.lock"), blocking=True, timeout=0)
    release_lock(handle)
    assert calls["blocking"] == 1
    assert calls["nonblocking"] == 0


def test_ensure_nonempty_permission_error_is_retried(monkeypatch, tmp_path):
    state = {"n": 0}

    def ensure(_handle):
        state["n"] += 1
        if state["n"] < 3:
            raise PermissionError("windows truncation window")

    monkeypatch.setattr(file_lock, "_ensure_nonempty", ensure)
    monkeypatch.setattr(file_lock, "_lock_nonblocking", lambda _handle: None)
    handle = acquire_lock(str(tmp_path / "trunc.lock"), blocking=True, timeout=1, write_meta=False)
    release_lock(handle)
    assert state["n"] == 3


@pytest.mark.skipif(sys.platform != "win32", reason="同一进程的 POSIX flock 不互斥，超时实锁只在 Windows 上复现")
def test_windows_blocking_timeout_expires_while_lock_is_held(tmp_path):
    path = tmp_path / "held.lock"
    holder = acquire_lock(str(path), blocking=True, timeout=0)
    try:
        started = time.monotonic()
        with pytest.raises(LockBusyError):
            acquire_lock(str(path), blocking=True, timeout=0.25)
        elapsed = time.monotonic() - started
    finally:
        release_lock(holder)
    assert 0.2 <= elapsed < 2.0


def test_remove_while_held_does_not_delete_locked_file(tmp_path):
    path = tmp_path / "busy.lock"
    holder = acquire_lock(str(path), blocking=False)
    try:
        assert remove_lock_file_if_free(str(path)) is False
        assert path.exists()
    finally:
        release_lock(holder)
    assert remove_lock_file_if_free(str(path)) is True
    assert not path.exists()


def test_delete_failure_while_holding_leaves_original_path(monkeypatch, tmp_path):
    path = tmp_path / "stuck.lock"
    path.write_bytes(b"\x00")

    def refuse(_target):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(file_lock.os, "remove", refuse)
    assert remove_lock_file_if_free(str(path)) is False
    assert path.exists()


def _checkpoint(task_id="T1001"):
    return RunnerCheckpoint(
        task_id=task_id,
        project_id="proj",
        state=RunnerState.BUILDING.value,
        current_role="BUILDER",
        run_id="run-wave0a",
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows msvcrt file locking")
def test_windows_replace_retries_permission_error(monkeypatch, tmp_path):
    store = RunnerCheckpointStore(data_root=str(tmp_path), project_root=str(tmp_path), project_id="proj")
    calls = {"n": 0}
    real_replace = os.replace

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("sharing violation")
        return real_replace(src, dst)

    monkeypatch.setattr(checkpoint_store_module.os, "replace", flaky)
    monkeypatch.setattr(checkpoint_store_module.sys, "platform", "win32")
    monkeypatch.setattr(checkpoint_store_module.time, "sleep", lambda _seconds: None)
    store.save_checkpoint(_checkpoint())
    assert calls["n"] == 3
    loaded = store.load_checkpoint("T1001")
    assert loaded is not None
    assert loaded.run_id == "run-wave0a"


def test_non_windows_replace_does_not_retry_permission_error(monkeypatch, tmp_path):
    calls = {"n": 0}
    src = tmp_path / "incoming.json"
    dst = tmp_path / "checkpoint.json"
    src.write_text("{}", encoding="utf-8")

    def fail_once(_src, _dst):
        calls["n"] += 1
        raise PermissionError("sharing violation")

    monkeypatch.setattr(checkpoint_store_module.os, "replace", fail_once)
    monkeypatch.setattr(checkpoint_store_module.sys, "platform", "linux")
    with pytest.raises(PermissionError):
        checkpoint_store_module._replace_publish(str(src), str(dst))
    assert calls["n"] == 1


def test_resume_binds_evidence_store_to_project_root_when_evidence_empty(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    worktree = tmp_path / "wt"
    data = tmp_path / "data"
    store = RunnerCheckpointStore(data_root=str(data), project_root=str(project), project_id="proj")
    store.save_checkpoint(RunnerCheckpoint(
        task_id="T1003",
        project_id="proj",
        state=RunnerState.BUILDING.value,
        current_role="BUILDER",
        worktree_path=str(worktree),
        evidence_ids=(),
        run_id="resume-empty",
    ))
    runner = ProductionRunner(checkpoint_store=store)
    with pytest.raises(Exception):
        runner.resume(str(project), "T1003")
    evidence_root = runner.evidence_store.root_dir
    expected = os.path.realpath(os.path.join(str(project), "user_data", "runner_evidence"))
    assert evidence_root == expected
    assert os.path.realpath(str(worktree)) not in evidence_root


def test_budget_pause_and_cycle_exhaustion_keep_dynamic_builder_role():
    source = open(
        os.path.join("scripts", "_lib", "core", "production_runner.py"),
        encoding="utf-8",
    ).read()
    assert "current_role=start_role" not in source
    assert source.count("current_role=active_stage") >= 2
    assert 'current_role="BUILDER"' in source
    review_at = source.index("exceeded max review cycles")
    qa_at = source.index("exceeded max QA cycles")
    assert 'current_role="BUILDER"' in source[review_at:review_at + 1600]
    assert "save_checkpoint" in source[review_at:review_at + 1600]
    assert 'current_role="BUILDER"' in source[qa_at:qa_at + 1600]
    assert "defects_history=tuple(defects_history)" in source[qa_at:qa_at + 1600]

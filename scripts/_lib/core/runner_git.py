# -*- coding: utf-8 -*-
"""候选采样、Reviewer diff 工件、安全扫描、QA 不可变性与工作区快照。

与 builder_git 协作。不改 builder_git 的公开接口。
"""
from __future__ import annotations

import hashlib
import ntpath
import os
import re
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from .builder_git import assert_safe_index, stage_candidate
from .runner_stage import ProductionRunnerError


_RUNNER_CONTROL_PATHSPECS = (
    ".",
    ":(exclude,glob)user_data/board.json*",
    ":(exclude,glob)user_data/locks/**",
    ":(exclude,glob)user_data/logs/**",
    ":(exclude)config/workflow.config.yaml",
    ":(exclude,glob).yy-flow/**",
    ":(exclude,glob).yy-flow/user_data/board.json*",
    ":(exclude,glob).yy-flow/user_data/locks/**",
    ":(exclude,glob).yy-flow/user_data/logs/**",
    ":(exclude,glob).yy-flow/runner_checkpoints/**",
    ":(exclude,glob).yy-flow/runner_evidence/**",
    ":(exclude,glob).yy-flow/runner_artifacts/**",
    ":(exclude,glob)workflow_policies/**",
    ":(exclude,glob).yy-flow/workflow_policies/**",
    ":(exclude,glob).agents/agents/flow-runner-*.md",
)


def _builder_candidate_status(worktree_dir: str) -> str:
    """Return only business-code dirtiness, excluding Runner control data."""
    return subprocess.check_output(
        [
            "git", "status", "--porcelain=v1", "--untracked-files=all", "--",
            *_RUNNER_CONTROL_PATHSPECS,
        ],
        cwd=worktree_dir,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).rstrip("\r\n")

def _porcelain_z_paths(blob: str) -> List[str]:
    """解析 `git status --porcelain -z`。重命名记录包含旧路径和新路径。"""
    parts = (blob or "").split("\0")
    paths: List[str] = []
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if not entry:
            continue
        status = entry[:2]
        path = entry[3:] if len(entry) >= 4 else ""
        if status[:1] in {"R", "C"}:
            new_path = parts[index] if index < len(parts) else ""
            index += 1
            if path:
                paths.append(path)
            if new_path:
                paths.append(new_path)
            continue
        if path:
            paths.append(path)
    return paths

def _get_git_commit(worktree_dir: str) -> str:
    """获取工作区当前 HEAD commit SHA"""
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=worktree_dir,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
    ).strip()

def _win_fs_path(path: str) -> str:
    """Apply Windows extended-length prefix when a path approaches MAX_PATH (260)."""
    if not sys.platform.startswith("win"):
        return path
    abs_path = ntpath.abspath(path)
    if abs_path.startswith("\\\\?\\") or len(abs_path) < 240:
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path.lstrip("\\")
    return "\\\\?\\" + abs_path


def _build_reviewer_diff_bundle(
    worktree_dir: str,
    baseline_commit: str,
    candidate_commit: str,
    max_chars: int = 180_000,
) -> str:
    """Build a bounded, immutable review payload without Reviewer tool access."""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", baseline_commit or ""):
        raise ProductionRunnerError("Invalid baseline commit for Reviewer bundle (Fail-Closed).")
    if not re.fullmatch(r"[0-9a-fA-F]{40}", candidate_commit or ""):
        raise ProductionRunnerError("Invalid candidate commit for Reviewer bundle (Fail-Closed).")

    stat = subprocess.check_output(
        ["git", "-c", "core.quotepath=false", "diff", "--stat", baseline_commit, candidate_commit, "--"],
        cwd=worktree_dir,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ).strip()
    patch = subprocess.check_output(
        ["git", "-c", "core.quotepath=false", "diff", "--no-ext-diff", "--unified=40", baseline_commit, candidate_commit, "--"],
        cwd=worktree_dir,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    changed_output = subprocess.check_output(
        ["git", "-c", "core.quotepath=false", "diff", "-z", "--name-only", baseline_commit, candidate_commit, "--"],
        cwd=worktree_dir,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    changed_files = tuple(part for part in changed_output.split("\0") if part.strip())

    symbols = []
    symbol_pattern = re.compile(
        r"^\+\s*(?:(?:async\s+)?def|class|function|const|let|var)\s+([A-Za-z_$][\w$]*)",
        re.MULTILINE,
    )
    for symbol in symbol_pattern.findall(patch):
        if len(symbol) >= 4 and symbol not in symbols:
            symbols.append(symbol)
        if len(symbols) >= 20:
            break

    reference_lines = []
    for symbol in symbols:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "grep", "-n", "-F", symbol, candidate_commit, "--"],
            cwd=worktree_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode not in (0, 1):
            raise ProductionRunnerError(
                f"Unable to build Reviewer repository impact index for symbol '{symbol}'."
            )
        matches = [line for line in proc.stdout.splitlines() if line.strip()][:8]
        if matches:
            reference_lines.append(f"[{symbol}]\n" + "\n".join(matches))

    surfaces = []
    lower_paths = tuple(path.lower().replace("\\", "/") for path in changed_files)
    if any("/api/" in f"/{path}" or "/schemas/" in f"/{path}" for path in lower_paths):
        surfaces.append("API/schema changed: verify runtime API, persisted contract, generated SDK, and every caller.")
    if any("/models/" in f"/{path}" or "migration" in path or "/database" in path for path in lower_paths):
        surfaces.append("Model/database changed: verify migration, existing-data compatibility, indexes, and isolation.")
    if any(path.endswith((".ts", ".tsx", ".js", ".jsx", ".vue")) for path in lower_paths):
        surfaces.append("Frontend changed: verify production build, generated clients, routing, and visible error states.")
    if any("auth" in path or "security" in path or "permission" in path for path in lower_paths):
        surfaces.append("Security boundary changed: verify unauthenticated, unauthorized, and cross-user negative paths.")
    if not surfaces:
        surfaces.append("Trace every changed public symbol to unchanged callers and relevant regression tests.")

    impact = (
        "CHANGED FILES:\n"
        + ("\n".join(changed_files) or "(none)")
        + "\n\nMANDATORY IMPACT CHECKS:\n- "
        + "\n- ".join(surfaces)
        + "\n\nREPOSITORY REFERENCE INDEX:\n"
        + ("\n\n".join(reference_lines) or "(no changed public symbols detected)")
    )
    bundle = f"DIFF STAT:\n{stat or '(no stat)'}\n\n{impact}\n\nPATCH:\n{patch}"
    if not patch.strip():
        raise ProductionRunnerError("Reviewer bundle contains no candidate diff (Fail-Closed).")
    if len(bundle) > max_chars:
        artifact_dir = os.path.realpath(os.path.join(worktree_dir, ".yy-flow", "runner_artifacts"))
        if os.path.commonpath([os.path.realpath(worktree_dir), artifact_dir]) != os.path.realpath(worktree_dir):
            raise ProductionRunnerError("Reviewer artifact path escaped the worktree (Fail-Closed).")
        os.makedirs(_win_fs_path(artifact_dir), exist_ok=True)
        artifact_path = os.path.join(artifact_dir, f"r-{candidate_commit[:12].lower()}.diff")
        encoded = bundle.encode("utf-8")
        tmp_path = artifact_path + f".{uuid.uuid4().hex[:8]}.tmp"
        with open(_win_fs_path(tmp_path), "xb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(_win_fs_path(tmp_path), _win_fs_path(artifact_path))
        return (
            "LARGE DIFF NOTICE: the complete immutable bundle was not silently truncated.\n"
            f"characters={len(bundle)} sha256={hashlib.sha256(encoded).hexdigest()}\n"
            f"complete_artifact={artifact_path}\n"
            "Use only read/search tools to inspect that artifact and the listed candidate files.\n\n"
            f"DIFF STAT:\n{stat or '(no stat)'}\n\n{impact}"
        )
    return bundle

def _run_reviewer_security_scan(
    runner,
    worktree_dir: str,
    baseline_commit: str,
    candidate_commit: str,
    timeout_seconds: float = 120.0,
) -> Dict[str, Any]:
    """Run the Skill-owned scanner against the immutable candidate.

    Reviewer agents never execute a shell in managed mode.  Exit 0 is a
    clean scan, exit 1 is a real candidate finding that the Reviewer must
    reject, and every other outcome is infrastructure failure.
    """
    scanner = os.path.realpath(
        os.path.join(os.path.dirname(__file__), "..", "..", "check_secrets.py")
    )
    if not os.path.isfile(scanner):
        raise ProductionRunnerError(
            f"Skill-owned security scanner is missing: {scanner} (Fail-Closed)."
        )
    command = [
        sys.executable,
        scanner,
        "--project-root", worktree_dir,
        "--baseline", baseline_commit,
        "--candidate", candidate_commit,
    ]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            command,
            cwd=worktree_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, float(timeout_seconds)),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProductionRunnerError(f"Security scanner could not execute: {exc}") from exc
    scan_duration = max(0.0, time.monotonic() - started)
    runner._note_subprocess_time("check_secrets", scan_duration)
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode not in (0, 1):
        raise ProductionRunnerError(
            f"Security scanner infrastructure failed with exit {proc.returncode}: "
            f"{runner._sanitize_diagnostic(output, 2000)}"
        )
    return {
        "command": "check_secrets.py --project-root <workspace> --baseline <sha> --candidate <sha>",
        "scanner_path": scanner,
        "baseline_commit": baseline_commit,
        "candidate_commit": candidate_commit,
        "exit_code": proc.returncode,
        "passed": proc.returncode == 0,
        "output_hash": hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest(),
        "output_excerpt": runner._sanitize_diagnostic(output, 4000),
        "duration_seconds": round(scan_duration, 3),
    }

def _finalize_builder_candidate(
    runner,
    worktree_dir: str,
    baseline_commit: str,
    previous_candidate_commit: Optional[str] = None,
) -> str:
    """将真实 Builder 已完成但未提交的隔离工作区变更固化为候选提交。

    仅当真实 Builder 已成功返回、HEAD 仍等于基线且工作区确有变更时
    执行受控提交。已有候选提交却遗留脏文件、空变更、Git hook 失败
    或提交后仍不干净都会 Fail-Closed。
    """
    head = runner._get_git_commit(worktree_dir)
    assert_safe_index(worktree_dir)
    status = _builder_candidate_status(worktree_dir)

    expected_start = previous_candidate_commit or baseline_commit
    if head.lower() != expected_start.lower():
        if status:
            raise RuntimeError(
                "Builder created a candidate commit but left additional uncommitted changes (Fail-Closed)."
            )
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", expected_start, head],
            cwd=worktree_dir, capture_output=True,
        )
        if ancestry.returncode != 0:
            raise RuntimeError("Builder candidate is not descended from the expected prior candidate (Fail-Closed).")
        return head

    if not status:
        raise RuntimeError(
            "Builder repair cycle produced no new candidate: no new commits or working-tree changes (Fail-Closed)."
        )

    stage_candidate(worktree_dir)

    commit_proc = subprocess.run(
        ["git", "commit", "-m", "feat(runner): 固化自动开发产物"],
        cwd=worktree_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if commit_proc.returncode != 0:
        raise RuntimeError(f"Failed to commit Builder changes: {commit_proc.stderr or commit_proc.stdout}")

    candidate = runner._get_git_commit(worktree_dir)
    if candidate.lower() == expected_start.lower():
        raise RuntimeError("Controlled Builder commit did not advance HEAD (Fail-Closed).")

    remaining = _builder_candidate_status(worktree_dir)
    if remaining:
        raise RuntimeError("Builder worktree remained dirty after controlled commit (Fail-Closed).")
    return candidate

def _verify_qa_immutability(worktree_dir: str, expected_candidate: str) -> Tuple[bool, Optional[str]]:
    """严格核验 QA 前后源码不可变性（P1 门禁）"""
    try:
        head_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=worktree_dir,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        ).strip()
    except Exception as e:
        return False, f"Failed to inspect HEAD in QA worktree: {e}"

    if head_commit != expected_candidate:
        return False, f"QA modified HEAD or committed code illegally (expected {expected_candidate}, got {head_commit})! Fail-Closed."

    try:
        diff_out = subprocess.check_output(
            ["git", "diff", expected_candidate, "--", ".", ":(exclude,glob)user_data/board.json*", ":(exclude,glob)user_data/locks/**", ":(exclude,glob)user_data/logs/**", ":(exclude,glob).yy-flow/user_data/board.json*", ":(exclude,glob).yy-flow/user_data/locks/**", ":(exclude,glob).yy-flow/user_data/logs/**", ":(exclude,glob)workflow_policies/**", ":(exclude,glob).yy-flow/workflow_policies/**"],
            cwd=worktree_dir,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        ).strip()
        if diff_out:
            return False, f"QA modified tracked source code files relative to candidate commit! Fail-Closed. Diff: {diff_out[:200]}"
    except Exception as e:
        return False, f"Failed to check git diff in QA worktree: {e}"

    try:
        cached_diff = subprocess.check_output(
            ["git", "diff", "--cached", "--", ".", ":(exclude,glob)user_data/board.json*", ":(exclude,glob)user_data/locks/**", ":(exclude,glob)user_data/logs/**", ":(exclude,glob).yy-flow/user_data/board.json*", ":(exclude,glob).yy-flow/user_data/locks/**", ":(exclude,glob).yy-flow/user_data/logs/**", ":(exclude,glob)workflow_policies/**", ":(exclude,glob).yy-flow/workflow_policies/**"],
            cwd=worktree_dir,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        ).strip()
        if cached_diff:
            return False, "QA staged modifications to index! Fail-Closed."
    except Exception as e:
        return False, f"Failed to check git cached diff in QA worktree: {e}"

    ALLOWED_CACHE_COMPONENTS = {
        ".pytest_cache",
        "__pycache__",
        ".coverage",
        "htmlcov",
        ".tox",
        ".hypothesis",
        "test-results",
        "junit.xml",
    }
    try:
        status_out = subprocess.check_output(
            ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-z", "--untracked-files=all"],
            cwd=worktree_dir,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        )
        for file_rel in _porcelain_z_paths(status_out):
            normalized_rel = file_rel.replace("\\", "/").rstrip("/")
            path_parts = tuple(part for part in normalized_rel.split("/") if part)
            is_runner_control = bool(re.match(
                r"^(?:(?:\.yy-flow/)?(?:user_data/(?:board\.json|logs/|locks/)|runner_artifacts/|workflow_policies/)|\.agents/agents/flow-runner-[^/]+\.md$)",
                normalized_rel,
            ))
            is_safe_cache = (
                is_runner_control
                or any(part in ALLOWED_CACHE_COMPONENTS for part in path_parts)
                or normalized_rel.endswith(".pyc")
            )
            if not is_safe_cache:
                return False, f"QA created or modified untracked/source file '{file_rel}'! Code immutability boundary violated! Fail-Closed."
    except Exception as e:
        return False, f"Failed to check git status in QA worktree: {e}"

    return True, None

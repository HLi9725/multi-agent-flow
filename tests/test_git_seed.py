# -*- coding: utf-8 -*-
"""只读 Git 种子的副本隔离，以及未安装 xdist 时不伪造并行结果。"""
import importlib.util
import subprocess
from pathlib import Path

import pytest

from yy_git_seed import materialize_git_seed, xdist_status_line

pytestmark = pytest.mark.unit


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return (result.stdout or "").strip()


def test_seed_copies_do_not_share_commits(readonly_git_seed, tmp_path):
    left = materialize_git_seed(tmp_path / "left")
    right = materialize_git_seed(tmp_path / "right")
    assert left.resolve() != right.resolve()
    assert left.resolve() != Path(readonly_git_seed).resolve()
    (left / "only-left.txt").write_text("left\n", encoding="utf-8")
    _git(left, "add", "only-left.txt")
    _git(left, "commit", "-m", "left only")
    left_head = _git(left, "rev-parse", "HEAD")
    right_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=right, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    seed_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=readonly_git_seed, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    assert left_head
    assert right_proc.returncode != 0
    assert seed_proc.returncode != 0
    assert not (right / "only-left.txt").exists()


def test_xdist_absence_is_reported_without_fake_parallelism():
    message = xdist_status_line()
    if importlib.util.find_spec("xdist") is None:
        assert message == "未安装 xdist、已具备并行隔离条件"
    else:
        assert "并行实测结果" in message
    assert "passed" not in message

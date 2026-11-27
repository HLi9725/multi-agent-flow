# -*- coding: utf-8 -*-
"""会话级只读 Git 种子。每例复制独立仓库，不共享 .git、锁或工作区。"""
from __future__ import annotations

import atexit
import importlib.util
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Optional


_LOCK = threading.Lock()
_SEED: Optional[Path] = None
_SEED_ROOT: Optional[Path] = None


def readonly_git_seed_path() -> Path:
    """创建一次可复制的 git init 结果，并把种子文件标成只读。"""
    global _SEED, _SEED_ROOT
    with _LOCK:
        if _SEED is not None:
            return _SEED
        root = Path(tempfile.mkdtemp(prefix="yy-flow-git-seed-"))
        repo = root / "seed"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.name", "TestDev"],
            cwd=repo, check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@test.com"],
            cwd=repo, check=True, capture_output=True,
        )
        for path in repo.rglob("*"):
            if path.is_file():
                os.chmod(path, stat.S_IREAD)
        _SEED = repo
        _SEED_ROOT = root
        atexit.register(lambda: shutil.rmtree(root, ignore_errors=True))
        return repo


def materialize_git_seed(dest: Path) -> Path:
    """把只读种子复制到空目录。副本可写，提交不会回到种子或其他用例。"""
    dest = Path(dest)
    if dest.exists():
        if any(dest.iterdir()):
            raise FileExistsError(f"git seed destination is not empty: {dest}")
        dest.rmdir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(readonly_git_seed_path(), dest, symlinks=True)
    for path in dest.rglob("*"):
        if path.is_file():
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    return dest


def reserve_local_port() -> int:
    """向操作系统申请临时端口，避免用例写死同一个监听端口。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def xdist_status_line() -> str:
    """未安装 xdist 时明确说明仍是串行实测，不把隔离条件写成并行结果。"""
    if importlib.util.find_spec("xdist") is None:
        return "未安装 xdist、已具备并行隔离条件"
    return "已安装 xdist；本报告不把安装本身当成并行实测结果"

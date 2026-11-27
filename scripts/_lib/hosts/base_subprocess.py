# -*- coding: utf-8 -*-
"""CLI 宿主共用的子进程生命周期。

prompt 仍由具体适配器写入 stdin。工具策略、路径校验和 compare_digest 留在各适配器。
超时或取消后先 wait 再关闭管道。只有 POSIX 使用 start_new_session 与 killpg。
会话里已经写下的 CANCELLED 结果不能被 wait 的退出状态改成 FAILED。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Any, Dict, Mapping, Optional, Tuple

from ..core.agent_schema import AgentResult, AgentStatus


class BaseSubprocessAdapter:
    """Codex 与 Antigravity 共用的子进程启停。Cursor SDK 不走这条循环。"""

    def subprocess_group_options(self) -> Tuple[int, Dict[str, Any]]:
        creationflags = 0
        popen_kwargs: Dict[str, Any] = {}
        if sys.platform.startswith("win"):
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        return creationflags, popen_kwargs

    @staticmethod
    def close_process_pipes(process: subprocess.Popen) -> None:
        for name in ("stdin", "stdout", "stderr"):
            stream = getattr(process, name, None)
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass

    @staticmethod
    def preserved_cancelled_result(session_data: Mapping[str, Any]) -> Optional[AgentResult]:
        current = session_data.get("result")
        if isinstance(current, AgentResult) and current.status == AgentStatus.CANCELLED:
            return current
        return None

    def _terminate_process_tree(self, process: subprocess.Popen) -> None:
        """Safely terminate child process and its process tree on Windows/POSIX."""
        if process is None or process.poll() is not None:
            return

        try:
            if sys.platform.startswith("win"):
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                except Exception:
                    process.terminate()
                try:
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                    except Exception:
                        process.kill()
                    process.wait(timeout=2.0)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
        try:
            process.wait(timeout=2.0)
        except Exception:
            pass
        self.close_process_pipes(process)

    def _reap_timed_out_process(self, process: subprocess.Popen) -> None:
        """超时或取消后等待进程退出并关闭管道。"""
        self._terminate_process_tree(process)
        try:
            process.wait(timeout=5)
        except Exception:
            pass
        self.close_process_pipes(process)

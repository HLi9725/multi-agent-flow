# -*- coding: utf-8 -*-
"""Cursor 原生子代理交接尚未实现。

Task 返回的编号会回到同一个模型，本进程没有可独立核验的完成回执。
这里只拒绝这类自述，不执行命令，也不把编号写成真实宿主。
"""

from __future__ import annotations

from typing import Any, Mapping


class NativeReceiptRejected(Exception):
    def __init__(self, reason: str, guidance: str = "") -> None:
        super().__init__(reason if not guidance else f"{reason}: {guidance}")
        self.reason = reason
        self.guidance = guidance


_NATIVE_GUIDANCE = (
    "原生聊天模式不能核验角色回执，也无法区分主对话编辑与子代理编辑。"
    "改代码前请改走已验证的 Standard 入口 Runner，或显式登记 legacy-single 旧单角色契约。"
    "这里不会伪造可绕过的弱回执。"
)


def verify_cursor_task_receipt(claimed: Mapping[str, Any] | None) -> None:
    """原生交接未实现。模型可见的编号、角色和完成自述都不是宿主证明。"""
    del claimed
    raise NativeReceiptRejected("RECEIPT_UNVERIFIED", _NATIVE_GUIDANCE)


def bind_native_handover(claimed: Mapping[str, Any] | None, **_unused: Any) -> None:
    """不读取声称的角色、会话、调用或测试结果。"""
    verify_cursor_task_receipt(claimed)

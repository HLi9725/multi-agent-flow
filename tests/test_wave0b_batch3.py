# -*- coding: utf-8 -*-
"""Wave 0-B 第三批：MCP 身份、并发与看板跨域。平台：Windows win32。"""
from types import SimpleNamespace

import pytest

from scripts._lib.mcp.auth import AuthContext
from scripts._lib.mcp.backup import BackupError, _safe_project_id
from scripts._lib.mcp.service import _evidence_identity
from scripts._lib.mcp.stdio_server import dispatch_rpc


def test_bad_request_id_is_not_sent_as_an_object():
    session = SimpleNamespace(announced=False, failed=False, ready=False)
    responses = dispatch_rpc({"jsonrpc": "2.0", "id": True, "method": 1}, session, {})
    assert responses[0]["id"] is None


def test_evidence_id_includes_principal():
    project = SimpleNamespace(project_id="alpha")
    left = _evidence_identity(project, "T1000", "idem-key-1", "principal-a")
    right = _evidence_identity(project, "T1000", "idem-key-1", "principal-b")
    assert left != right


def test_tools_list_uses_token_scopes():
    from scripts._lib.mcp.stdio_server import _visible_tools

    principal = AuthContext(
        principal_id="p",
        org_id="o",
        grants={"alpha": frozenset({"read", "task.transition", "evidence.submit", "admin", "acceptance"})},
        disabled=False,
        token_scopes=frozenset({"read"}),
    )
    context = {
        "registry": SimpleNamespace(principals=()),
        "transport": "http",
        "auth": principal,
    }
    names = [item["name"] for item in _visible_tools(context)]
    assert "get_project" in names
    assert "create_task" not in names
    assert "submit_evidence" not in names


def test_backup_project_id_rejects_path_traversal():
    with pytest.raises(BackupError):
        _safe_project_id("../outside")
    with pytest.raises(BackupError):
        _safe_project_id("alpha/beta")
    assert _safe_project_id("alpha") == "alpha"


def test_os_user_does_not_read_environment(monkeypatch):
    monkeypatch.setenv("USERNAME", "forged-user")
    monkeypatch.setenv("USER", "forged-user")
    from scripts._lib.core.os_identity import current_os_user

    assert current_os_user() != "forged-user"

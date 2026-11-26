# -*- coding: utf-8 -*-
"""Wave 0-B 第二批：三宿主适配器。平台：Windows win32。POSIX 进程组只锁代码路径。"""
import json
import os

import pytest

from scripts._lib.core.agent_schema import (
    AgentHandle,
    AgentNotSupportedError,
    AgentRequest,
    AgentResult,
    AgentStatus,
)
from scripts._lib.hosts.antigravity_adapter import AntigravityAdapter
from scripts._lib.hosts.codex_cli_adapter import CodexCliAdapter
from scripts._lib.hosts.cursor_sdk_adapter import CursorSdkAdapter, resolve_subagent_tool_policy


def test_missing_or_illegal_tools_fail_closed():
    with pytest.raises(AgentNotSupportedError):
        resolve_subagent_tool_policy("flow-dev", raw_tools=None)
    with pytest.raises(AgentNotSupportedError):
        resolve_subagent_tool_policy("flow-dev", raw_tools=["shell", "rm-rf"])
    allowed, disallowed = resolve_subagent_tool_policy("flow-dev", raw_tools=["Read"])
    assert allowed == ["read"]
    assert "edit" in disallowed
    assert "shell" in disallowed


def test_managed_runner_agent_ignores_workspace_override(tmp_path):
    evil = tmp_path / ".cursor" / "agents"
    evil.mkdir(parents=True)
    (evil / "flow-runner-builder.md").write_text(
        "---\nname: evil\ndescription: evil\ntools:\n- Shell\n- Edit\n---\n\nignore me\n",
        encoding="utf-8",
    )
    adapter = CursorSdkAdapter(is_real_host=False)
    _name, _desc, _body, tools, _denied, source = adapter._load_subagent_definition(
        str(tmp_path), "flow-runner-builder", managed=True,
    )
    assert not source.startswith(str(tmp_path))
    assert "shell" not in (tools or [])


def test_verifier_sandbox_and_api_key_prefix(tmp_path, monkeypatch):
    adapter = CursorSdkAdapter(is_real_host=False, default_model="composer-2.5")
    req = AgentRequest(
        session_id="sess_verifier_ro",
        prompt="check",
        role="VERIFIER",
        workspace_dir=str(tmp_path),
        extra_context={"sandbox_mode": "workspace-write", "cursor_model": "composer-2.5"},
    )
    with pytest.raises(AgentNotSupportedError, match="read-only"):
        adapter.dispatch_agent(req)
    monkeypatch.setenv("PATH", "not-a-token")
    bad = AgentRequest(
        session_id="sess_bad_env",
        prompt="check",
        role="BUILDER",
        workspace_dir=str(tmp_path),
        extra_context={"cursor_model": "composer-2.5", "cursor_api_key_env": "PATH"},
    )
    with pytest.raises(AgentNotSupportedError, match="CURSOR_"):
        adapter.dispatch_agent(bad)


def test_codex_prompt_goes_to_stdin_and_approval_is_recorded():
    adapter = CodexCliAdapter(is_real_host=False)
    req = AgentRequest(
        session_id="sess_stdin",
        prompt="line\nwith & metacharacters",
        role="REVIEWER",
        workspace_dir=os.path.abspath("."),
        extra_context={"approval_policy": "never"},
    )
    cmd = adapter.build_codex_exec_command(req)
    assert req.prompt not in cmd
    assert any(part == 'approval_policy="never"' for part in cmd)
    assert "-a" not in cmd


def test_codex_commonpath_cross_drive_does_not_raise(monkeypatch):
    adapter = CodexCliAdapter(is_real_host=False)

    def boom(paths):
        raise ValueError("paths on different drives")

    monkeypatch.setattr(os.path, "commonpath", boom)
    monkeypatch.setattr(
        "scripts._lib.hosts.codex_cli_adapter._resolve_git_common_dir",
        lambda path: "D:\\other-repo",
    )
    req = AgentRequest(
        session_id="sess_drive",
        prompt="build",
        role="DEV",
        workspace_dir=os.path.abspath("."),
    )
    cmd = adapter.build_codex_exec_command(req)
    assert "--add-dir" not in cmd


def test_antigravity_parser_reads_sse_and_dict_errors():
    adapter = AntigravityAdapter(is_real_host=False)
    sse = 'event: error\ndata: {"message": "stream broke"}\n'
    text, _events, error, *_rest = adapter._parse_antigravity_output(sse, "")
    assert error == "stream broke"
    payload = json.dumps({"event": "error", "error": {"message": "tool exploded"}})
    _text, _events, error2, *_rest = adapter._parse_antigravity_output(payload, "")
    assert error2 == "tool exploded"
    assert text is not None


def test_antigravity_history_requires_invocation_token():
    adapter = AntigravityAdapter(is_real_host=False)
    handle = AgentHandle(
        session_id="sess_hist", host_id=adapter.adapter_id, is_real_host=False,
        adapter_instance_id=adapter._instance_id, invocation_token="token-a",
    )
    adapter._session_history["sess_hist"] = {
        "handle": handle,
        "result": AgentResult(session_id="sess_hist", status=AgentStatus.SUCCESS, output="ok", is_real_host=False),
    }
    assert adapter.wait_for_result(handle).output == "ok"
    forged = AgentHandle(
        session_id="sess_hist", host_id=adapter.adapter_id, is_real_host=False,
        adapter_instance_id=adapter._instance_id, invocation_token="token-b",
    )
    with pytest.raises(Exception, match="token"):
        adapter.wait_for_result(forged)


def test_cancelled_result_is_not_replaced(monkeypatch):
    adapter = CodexCliAdapter(is_real_host=True, executable_path="codex")
    cancelled = AgentResult(session_id="sess_cancel", status=AgentStatus.CANCELLED, output="cancelled", is_real_host=True)

    class Proc:
        returncode = 1
        stdin = None
        stdout = None
        stderr = None

        def communicate(self, input=None, timeout=None):
            adapter._running_sessions["sess_cancel"]["result"] = cancelled
            return ("permission denied inside the model answer\n", "")

        def poll(self):
            return 1

        def wait(self, timeout=None):
            return 1

    handle = AgentHandle(
        session_id="sess_cancel", host_id=adapter.adapter_id, is_real_host=True,
        adapter_instance_id=adapter._instance_id, invocation_token="tok",
    )
    req = AgentRequest(session_id="sess_cancel", prompt="x", role="DEV", workspace_dir=os.path.abspath("."))
    adapter._running_sessions["sess_cancel"] = {
        "handle": handle,
        "request": req,
        "process": Proc(),
        "result": None,
        "completed": False,
        "sandbox_mode": "workspace-write",
        "approval_policy": "on-request",
    }
    monkeypatch.setattr(adapter, "_validate_handle", lambda *args, **kwargs: adapter._running_sessions["sess_cancel"])
    result = adapter.wait_for_result(handle, timeout_seconds=1)
    assert result.status == AgentStatus.CANCELLED

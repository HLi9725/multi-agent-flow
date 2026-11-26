# -*- coding: utf-8 -*-
"""Wave 0-B 第四批：接入回滚与同步。平台：Windows win32。macOS 路径用模拟。"""
import os
import time
from types import SimpleNamespace

import pytest

from scripts._lib.connectors.github_projects_sync import (
    GithubResult,
    SyncReport,
    _CREATE_QUERY,
    _diff_tasks,
    _execute_action,
    _load_ledger,
    _load_status_options,
    _mutate,
    _pull_pages,
)
from scripts._lib.mcp.registry import ProjectRecord
from scripts._lib.onboarding.common import symlink_escape
from scripts._lib.onboarding.global_install import InstallError, install
from scripts.paths import resolve_data_root
from scripts.sync_pr_status import extract_pr_identifiers


def test_symlink_escape_keeps_macos_aliases_and_short_names(monkeypatch):
    monkeypatch.setattr(os.path, "abspath", lambda path: path)

    def realpath(path):
        if path == "/tmp/work":
            return "/private/tmp/work"
        if path == "/var/run":
            return "/private/var/run"
        if path == r"C:\PROGRA~1\app":
            return r"C:\Program Files\app"
        if path == "/tmp/evil":
            return "/etc/evil"
        return path

    monkeypatch.setattr(os.path, "realpath", realpath)
    assert symlink_escape("/tmp/work") is False
    assert symlink_escape("/var/run") is False
    assert symlink_escape(r"C:\PROGRA~1\app") is False
    assert symlink_escape("/tmp/evil") is True


def test_install_rejects_dash_ref(tmp_path):
    with pytest.raises(InstallError):
        install("https://example.invalid/repo.git", "-malicious", str(tmp_path / "dest"))


def test_shared_cli_prefers_existing_cwd_board(tmp_path):
    board = tmp_path / ".yy-flow" / "user_data"
    board.mkdir(parents=True)
    (board / "board.json").write_text("[]", encoding="utf-8")
    found = resolve_data_root(explicit=None, env={}, cwd=str(tmp_path))
    assert os.path.normcase(found) == os.path.normcase(str(board.parent))


def _project(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    return ProjectRecord(
        project_id="alpha",
        display_name="alpha",
        org_id="local",
        data_root=str(root),
        board_file=str(root / "board.json"),
        evidence_root=str(root / "evidence"),
        board_kind="offline",
        github_project_id="PVT_1",
        write_enabled=True,
    )


def _page(node_id, delivery, updated, has_next=False, cursor=""):
    return GithubResult(
        data={
            "node": {
                "items": {
                    "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                    "nodes": [{
                        "id": node_id,
                        "updatedAt": updated,
                        "deliveryId": delivery,
                        "content": {"title": "标题", "body": "正文"},
                    }],
                }
            },
            "events": [{
                "delivery_id": delivery,
                "external_updated_at": updated,
                "item_id": node_id,
            }],
        },
        http_status=200,
    )


def test_contract_release_clears_lock_and_advances_baseline():
    project = SimpleNamespace(identity_map={})
    task = {
        "id": "T1001",
        "name": "新标题",
        "remarks": "新正文",
        "status": "进行中",
        "assignee": "李开发",
        "contract_updated_at": "2026-11-02T00:00:00Z",
    }
    ledger = {"tasks": {"T1001": {
        "item_id": "PVTI_1",
        "contract_locked": True,
        "contract_locked_at": "2026-11-01T00:00:00Z",
        "baseline": {
            "yy": {"title": "旧标题", "body": "旧正文", "status": "待开始", "assignee": "李开发"},
            "gh": {"title": "旧标题", "body": "旧正文", "status": "待开始", "assignee": ""},
        },
    }}}
    report = SyncReport()
    _diff_tasks(project, [task], [{
        "id": "PVTI_1", "task_id": "T1001", "title": "新标题", "body": "新正文",
        "status": "进行中", "archived": False,
    }], ledger, report)
    link = ledger["tasks"]["T1001"]
    assert link.get("contract_locked") is False
    assert "contract_locked_at" not in link
    assert link["baseline"]["yy"]["title"] == "新标题"
    assert link["baseline"]["gh"]["status"] == "进行中"
    assert all(row.get("outcome") != "CONTRACT_CHANGED" for row in report.task_results)


def test_locked_contract_stays_locked_until_release():
    project = SimpleNamespace(identity_map={})
    task = {
        "id": "T1001", "name": "远端标题", "remarks": "正文", "status": "进行中", "assignee": "",
        "contract_updated_at": "2026-10-01T00:00:00Z",
    }
    ledger = {"tasks": {"T1001": {
        "item_id": "PVTI_1",
        "contract_locked": True,
        "contract_locked_at": "2026-11-01T00:00:00Z",
        "baseline": {
            "yy": {"title": "旧", "body": "正文", "status": "待开始", "assignee": ""},
            "gh": {"title": "旧", "body": "正文", "status": "待开始", "assignee": ""},
        },
    }}}
    report = SyncReport()
    _diff_tasks(project, [task], [{
        "id": "PVTI_1", "task_id": "T1001", "title": "远端标题", "body": "正文",
        "status": "进行中", "archived": False,
    }], ledger, report)
    link = ledger["tasks"]["T1001"]
    assert link["contract_locked"] is True
    assert link["contract_locked_at"] == "2026-11-01T00:00:00Z"
    assert any(row.get("outcome") == "CONTRACT_CHANGED" for row in report.task_results)


def test_same_value_convergence_is_not_conflict():
    project = SimpleNamespace(identity_map={})
    task = {"id": "T1001", "name": "同值", "remarks": "正文", "status": "进行中", "assignee": "李开发"}
    ledger = {"tasks": {"T1001": {
        "item_id": "PVTI_1",
        "baseline": {
            "yy": {"title": "旧", "body": "正文", "status": "待开始", "assignee": "李开发"},
            "gh": {"title": "旧", "body": "正文", "status": "待开始", "assignee": ""},
        },
    }}}
    report = SyncReport()
    _diff_tasks(project, [task], [{
        "id": "PVTI_1", "task_id": "T1001", "title": "同值", "body": "正文",
        "status": "进行中", "archived": False,
    }], ledger, report)
    assert all(row.get("outcome") != "CONFLICT" for row in report.task_results)


def test_create_rate_limit_resets_attempted_without_second_card(tmp_path):
    project = _project(tmp_path)
    action = {
        "key": "create:T1001", "task_id": "T1001", "op": "create", "status": "pending",
        "delivery_id": "del-1", "desired": {"title": "卡片", "body": ""},
    }
    ledger = {"cursor": "", "tasks": {}, "deliveries": {}, "actions": [action]}
    calls = []

    class Transport:
        def query(self, query, variables):
            calls.append(query)
            return GithubResult(data=None, http_status=429, rate_limit_reset_at=time.time())

    report = SyncReport()
    _execute_action(project, action, {"id": "T1001", "name": "卡片"}, [], Transport(), report, ledger, {})
    saved = _load_ledger(project)
    assert saved["actions"][0]["attempted"] is False
    assert all(row.get("outcome") != "REMOTE_RECONCILIATION_REQUIRED" for row in report.task_results)
    assert calls

    calls.clear()
    ambiguous = dict(action)
    ambiguous["attempted"] = False
    ledger["actions"] = [ambiguous]
    class Lost:
        def query(self, query, variables):
            calls.append(query)
            return GithubResult(data=None, http_status=500)
    report = SyncReport()
    _execute_action(project, ambiguous, {"id": "T1001", "name": "卡片"}, [], Lost(), report, ledger, {})
    assert _load_ledger(project)["actions"][0]["attempted"] is True
    calls.clear()
    _execute_action(project, ambiguous, {"id": "T1001", "name": "卡片"}, [], Lost(), report, ledger, {})
    assert calls == []
    assert any(row.get("outcome") == "REMOTE_RECONCILIATION_REQUIRED" for row in report.task_results)


def test_mutate_and_status_options_retry_with_bounded_backoff():
    class Transport:
        def __init__(self):
            self.calls = []

        def query(self, query, variables):
            self.calls.append(query)
            if len(self.calls) == 1:
                return GithubResult(data=None, http_status=429, rate_limit_reset_at=time.time())
            if "mutation" in query:
                return GithubResult(
                    data={"addProjectV2DraftIssue": {"projectItem": {"id": "PVTI_NEW"}}},
                    http_status=200,
                )
            return GithubResult(
                data={"node": {"fields": {"nodes": [{
                    "id": "FIELD_STATUS", "name": "Status",
                    "options": [{"id": "OPT_DOING", "name": "进行中"}],
                }]}}},
                http_status=200,
            )

    report = SyncReport()
    transport = Transport()
    result = _mutate(transport, report, _CREATE_QUERY, {"projectId": "PVT_1", "title": "t", "body": "b"})
    assert result.ok is True
    assert len(transport.calls) == 2

    transport.calls.clear()
    found = _load_status_options(transport, report, "PVT_1")
    assert found.get("进行中") == ("FIELD_STATUS", "OPT_DOING")
    assert len(transport.calls) == 2
    assert all("ProjectV2SingleSelectField" in query for query in transport.calls)


def test_pull_resume_keeps_earlier_page_events():
    project = SimpleNamespace(github_project_id="PVT_1")
    prior_event = {"delivery_id": "del-old", "external_updated_at": "2026-11-01T00:00:00Z", "item_id": "PVTI_OLD"}
    prior_item = {"id": "PVTI_OLD", "updatedAt": "2026-11-01T00:00:00Z", "deliveryId": "del-old", "content": {"title": "旧"}}
    ledger = {
        "cursor": "CUR_OLD",
        "pending_items": [prior_item],
        "pending_events": [prior_event],
        "tasks": {},
        "deliveries": {},
        "actions": [],
    }
    seen = []

    class Transport:
        def query(self, query, variables):
            seen.append(variables.get("after"))
            return _page("PVTI_NEW", "del-new", "2026-11-02T00:00:00Z", has_next=False, cursor="")

    pulled = _pull_pages(project, Transport(), ledger, SyncReport(), time.time, lambda _seconds: None, 2)
    assert seen == ["CUR_OLD"]
    assert [item["id"] for item in pulled.items] == ["PVTI_OLD", "PVTI_NEW"]
    delivery_ids = [event["delivery_id"] for event in pulled.events]
    assert delivery_ids[0] == "del-old"
    assert "del-new" in delivery_ids


def test_legacy_cursor_without_event_snapshot_rescans(tmp_path):
    del tmp_path
    project = SimpleNamespace(github_project_id="PVT_1")
    ledger = {
        "cursor": "CUR_OLD",
        "pending_items": [{"id": "PVTI_OLD", "content": {"title": "旧"}}],
        "tasks": {},
        "deliveries": {},
        "actions": [],
    }
    seen = []

    class Transport:
        def query(self, query, variables):
            seen.append(variables.get("after"))
            return _page("PVTI_NEW", "del-new", "2026-11-02T00:00:00Z")

    pulled = _pull_pages(project, Transport(), ledger, SyncReport(), time.time, lambda _seconds: None, 2)
    assert seen == [None]
    assert [item["id"] for item in pulled.items] == ["PVTI_NEW"]
    assert pulled.events
    assert {event["delivery_id"] for event in pulled.events} == {"del-new"}


def test_pr_regex_ignores_april_and_keeps_latest_number():
    found = extract_pr_identifiers("Apr 15 之后合并 PR #4，随后又开了 PR #18")
    numbers = [item["number"] for item in found]
    assert "15" not in numbers
    assert numbers == ["4", "18"]

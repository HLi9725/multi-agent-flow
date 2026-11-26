# -*- coding: utf-8 -*-
"""Wave 0-B 第四批：接入回滚与同步。平台：Windows win32。macOS 路径用模拟。"""
import os

import pytest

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


def test_pr_regex_ignores_april_and_keeps_latest_number():
    found = extract_pr_identifiers("Apr 15 之后合并 PR #4，随后又开了 PR #18")
    numbers = [item["number"] for item in found]
    assert "15" not in numbers
    assert numbers == ["4", "18"]

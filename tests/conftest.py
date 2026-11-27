# -*- coding: utf-8 -*-
"""测试公共夹具。Git 种子只读，用例各自持有轻量副本。"""
import importlib.util
import sys
from pathlib import Path

import pytest

_SEED_MODULE = Path(__file__).with_name("git_seed.py")
_spec = importlib.util.spec_from_file_location("yy_git_seed", _SEED_MODULE)
yy_git_seed = importlib.util.module_from_spec(_spec)
sys.modules["yy_git_seed"] = yy_git_seed
_spec.loader.exec_module(yy_git_seed)

materialize_git_seed = yy_git_seed.materialize_git_seed
readonly_git_seed_path = yy_git_seed.readonly_git_seed_path
reserve_local_port = yy_git_seed.reserve_local_port
xdist_status_line = yy_git_seed.xdist_status_line


@pytest.fixture(scope="session")
def readonly_git_seed() -> Path:
    return readonly_git_seed_path()


def pytest_report_header(config):
    del config
    return xdist_status_line()

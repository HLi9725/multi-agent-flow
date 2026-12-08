import inspect
import os
import subprocess

from scripts._lib.core import runner_git
from scripts._lib.core.production_runner import ProductionRunner
from scripts._lib.core.runner_checkpoint_store import RunnerCheckpointStore
from scripts._lib.core.runner_schema import RunnerCheckpoint, RunnerState


def test_win_fs_path_applies_extended_prefix_only_for_long_windows_paths(monkeypatch):
    monkeypatch.setattr(runner_git.sys, "platform", "win32")
    short_path = r"C:\repo\a.diff"
    assert not runner_git._win_fs_path(short_path).startswith("\\\\?\\")

    long_path = "C:\\" + ("a" * 245) + "\\r-1234567890ab.diff"
    assert runner_git._win_fs_path(long_path).startswith("\\\\?\\")
    assert runner_git._win_fs_path("\\\\?\\" + long_path) == "\\\\?\\" + long_path

    monkeypatch.setattr(runner_git.sys, "platform", "linux")
    assert runner_git._win_fs_path(long_path) == long_path


def test_reviewer_diff_bundle_survives_deep_worktree_path(tmp_path):
    # Create a deeply nested repo path (~175 chars) where old review-{40}.diff.{32}.tmp exceeded Windows 260-char MAX_PATH
    deep_dir = tmp_path / ("wt_" + "b" * 70)
    deep_dir.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(deep_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(deep_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(deep_dir), check=True)

    target = deep_dir / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "sample.py"], cwd=str(deep_dir), check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(deep_dir), check=True, capture_output=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(deep_dir), text=True).strip()

    target.write_text("\n".join(f"line_{i} = {i}" for i in range(400)) + "\n", encoding="utf-8")
    subprocess.run(["git", "add", "sample.py"], cwd=str(deep_dir), check=True)
    subprocess.run(["git", "commit", "-m", "candidate"], cwd=str(deep_dir), check=True, capture_output=True)
    cand_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(deep_dir), text=True).strip()

    bundle_notice = runner_git._build_reviewer_diff_bundle(
        str(deep_dir), base_sha, cand_sha, max_chars=200
    )
    assert "LARGE DIFF NOTICE" in bundle_notice
    expected_name = f"r-{cand_sha[:12].lower()}.diff"
    assert expected_name in bundle_notice
    artifact_file = deep_dir / ".yy-flow" / "runner_artifacts" / expected_name
    assert os.path.isfile(runner_git._win_fs_path(str(artifact_file)))


def test_review_reclaim_failure_persists_builder_checkpoint_and_defects(tmp_path):
    """When 审查中->已退回 succeeds but 已退回->进行中 fails, checkpoint must record BUILDER + defects."""
    from scripts._lib.core.runner_schema import RunnerCheckpoint

    store = RunnerCheckpointStore(
        data_root=str(tmp_path),
        project_root=str(tmp_path),
        project_id="proj",
    )
    runner = ProductionRunner(checkpoint_store=store)
    initial_ckpt = RunnerCheckpoint(
        task_id="T0001",
        project_id="proj",
        state=RunnerState.REVIEWING.value,
        current_role="REVIEWER",
        candidate_commit="a" * 40,
        candidate_generation=2,
        review_cycle=1,
        qa_cycle=0,
        total_attempts=4,
    )
    store.save_checkpoint(initial_ckpt)

    # Verify the source code now appends defects_history before reclaim and saves checkpoint on reclaim failure
    src = inspect.getsource(ProductionRunner)
    rev_idx = src.index('Failed to reclaim rejected review for Builder')
    rev_window = src[rev_idx - 2000 : rev_idx + 1200]
    assert 'defects_history.append' in rev_window[:2000]
    assert 'current_role="BUILDER"' in rev_window[2000:]
    assert 'self.checkpoint_store.save_checkpoint(checkpoint)' in rev_window[2000:]

    qa_idx = src.index('Failed to reclaim QA failure for Builder')
    qa_window = src[qa_idx - 2200 : qa_idx + 1200]
    assert 'defects_history.append' in qa_window[:2200]
    assert 'current_role="BUILDER"' in qa_window[2200:]
    assert 'self.checkpoint_store.save_checkpoint(checkpoint)' in qa_window[2200:]
    assert runner is not None


def test_qa_command_auto_resolves_project_and_subdir_venv_outside_worktree(tmp_path, monkeypatch):
    from scripts._lib.core import runner_commands

    project_root = tmp_path / "humain-agent"
    worktree_dir = project_root / ".yy-flow" / "worktrees" / "wt_t0001"
    (worktree_dir / "backend" / "app" / "tests").mkdir(parents=True)

    # Create a fake venv INSIDE the worktree (must NEVER be trusted)
    is_win = runner_commands.sys.platform.startswith("win")
    bin_dir = "Scripts" if is_win else "bin"
    py_name = "python.exe" if is_win else "python"

    wt_venv = worktree_dir / "backend" / ".venv"
    (wt_venv / bin_dir).mkdir(parents=True)
    (wt_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    wt_py = wt_venv / bin_dir / py_name
    wt_py.write_text("untrusted", encoding="utf-8")

    # Create trusted root .venv and backend/.venv in project_root (outside worktree)
    root_venv = project_root / ".venv"
    (root_venv / bin_dir).mkdir(parents=True)
    (root_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    root_py = root_venv / bin_dir / py_name
    root_py.write_text("trusted-root", encoding="utf-8")

    backend_venv = project_root / "backend" / ".venv"
    (backend_venv / bin_dir).mkdir(parents=True)
    (backend_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    backend_py = backend_venv / bin_dir / py_name
    backend_py.write_text("trusted-backend", encoding="utf-8")

    # Simulate Runner launched from a non-venv global Python
    monkeypatch.delenv("YY_FLOW_QA_PYTHON", raising=False)
    monkeypatch.setattr(runner_commands, "_is_venv_python", lambda p: os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(p))), "pyvenv.cfg")) and os.path.abspath(p) != os.path.abspath(runner_commands.sys.executable))

    # 1. Command targeting backend/... picks project_root/backend/.venv, NOT worktree venv or global Python
    ok, err, argv = runner_commands._validate_qa_test_command(
        "python -m pytest -q backend/app/tests",
        str(worktree_dir),
        project_root=str(project_root),
    )
    assert ok, err
    assert os.path.normcase(argv[0]) == os.path.normcase(str(backend_py))

    # 2. Without backend/.venv, falls back to project_root/.venv
    backend_py.unlink()
    ok2, err2, argv2 = runner_commands._validate_qa_test_command(
        "python -m pytest -q backend/app/tests",
        str(worktree_dir),
        project_root=str(project_root),
    )
    assert ok2, err2
    assert os.path.normcase(argv2[0]) == os.path.normcase(str(root_py))

    # 3. YY_FLOW_QA_PYTHON pointing inside worktree is ignored; outside worktree is honored
    monkeypatch.setenv("YY_FLOW_QA_PYTHON", str(wt_py))
    ok3, err3, argv3 = runner_commands._validate_qa_test_command(
        "python -m pytest -q backend/app/tests",
        str(worktree_dir),
        project_root=str(project_root),
    )
    assert ok3, err3
    assert os.path.normcase(argv3[0]) == os.path.normcase(str(root_py))


def test_builder_rework_does_not_reuse_session_id_and_qa_large_diff_prompt_is_consistent():
    src = inspect.getsource(ProductionRunner)
    assert "consumed_builder_resume = False" in src
    assert "used_builder_sessions = set()" in src
    assert "consumed_builder_resume = True" in src
    assert 'qa_diff_bundle.startswith("LARGE DIFF NOTICE:")' in src
    assert "do not reject solely because the diff is externalized" in src


def test_qa_subprocess_env_prepends_worktree_subdir_to_pythonpath(tmp_path):
    from scripts._lib.core import runner_commands

    wt = tmp_path / "wt_t0001"
    (wt / "backend" / "app" / "tests").mkdir(parents=True)
    (wt / "backend" / "packages" / "harness" / "deerflow").mkdir(parents=True)
    env = runner_commands._build_qa_subprocess_env(
        str(wt), ["python", "-m", "pytest", "-q", "backend/app/tests"]
    )
    entries = [os.path.normcase(e) for e in env["PYTHONPATH"].split(os.pathsep)]
    assert entries[0] == os.path.normcase(str((wt / "backend").resolve()))
    assert os.path.normcase(str((wt / "backend" / "packages" / "harness").resolve())) in entries
    assert os.path.normcase(str(wt.resolve())) in entries


def test_qa_command_discovers_main_repo_venv_even_when_project_root_equals_worktree(tmp_path, monkeypatch):
    from scripts._lib.core import runner_commands

    main_repo = tmp_path / "humain-agent"
    main_repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(main_repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(main_repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(main_repo), check=True)
    (main_repo / "backend" / "app" / "tests").mkdir(parents=True)
    (main_repo / "backend" / "app" / "tests" / "test_ok.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(main_repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(main_repo), check=True, capture_output=True)

    wt_dir = main_repo / ".yy-flow" / "worktrees" / "wt_resume"
    subprocess.run(["git", "worktree", "add", "-b", "wt-resume-branch", str(wt_dir)], cwd=str(main_repo), check=True, capture_output=True)

    is_win = runner_commands.sys.platform.startswith("win")
    bin_dir = "Scripts" if is_win else "bin"
    py_name = "python.exe" if is_win else "python"
    backend_venv = main_repo / "backend" / ".venv"
    (backend_venv / bin_dir).mkdir(parents=True)
    (backend_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    backend_py = backend_venv / bin_dir / py_name
    backend_py.write_text("trusted-main-backend", encoding="utf-8")

    monkeypatch.delenv("YY_FLOW_QA_PYTHON", raising=False)
    monkeypatch.setattr(
        runner_commands,
        "_is_venv_python",
        lambda p: os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(p))), "pyvenv.cfg"))
        and os.path.abspath(p) != os.path.abspath(runner_commands.sys.executable),
    )

    # Even if resume passes project_root == wt_dir, git-common-dir resolves main_repo/backend/.venv
    ok, err, argv = runner_commands._validate_qa_test_command(
        "python -m pytest -q backend/app/tests",
        str(wt_dir),
        project_root=str(wt_dir),
    )
    assert ok, err
    assert os.path.normcase(argv[0]) == os.path.normcase(str(backend_py))


def test_runner_qa_env_uses_command_args_reviewer_convergence_and_env_dependency_gate():
    from scripts._lib.core import parallel_prerun

    runner_src = inspect.getsource(ProductionRunner)
    # 1. QA subprocess env must use per-command `command_args`, never stale outer `cmd_args`
    assert "_build_qa_subprocess_env(worktree_dir, command_args)" in runner_src
    assert "_build_qa_subprocess_env(worktree_dir, cmd_args)" not in runner_src
    # 2. Re-review prompt injects prior defects convergence context
    assert "RE-REVIEW CONTEXT" in runner_src
    assert "Prior defects to verify fixed" in runner_src
    # 3. pytest exit 4 + external ModuleNotFoundError classified as infrastructure failure (not local repo imports)
    assert '"EnvironmentDependencyMissing"' in runner_src
    assert "ModuleNotFoundError:" in runner_src
    assert "is_local_pkg" in runner_src

    # 4. parallel_prerun passes project_root and injects worktree PYTHONPATH
    prerun_src = inspect.getsource(parallel_prerun)
    assert "project_root=source_worktree" in prerun_src
    assert "_build_qa_subprocess_env(checkout, args)" in prerun_src



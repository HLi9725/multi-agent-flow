# -*- coding: utf-8 -*-
"""受控测试命令校验、环境脱敏、输出摘要与失败分类。

workflow_policy 与 parallel_prerun 共用本模块，不再反向导入 production_runner。
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .agent_schema import AgentResult, AgentStatus


ALLOWED_TEST_BINARIES = {
    "pytest", "pytest.exe",
    "python", "python.exe", "python3", "python3.exe", "py", "py.exe",
    "npm", "npm.cmd", "npm.exe",
    "npx", "npx.cmd", "npx.exe",
    "cargo", "cargo.exe",
    "go", "go.exe",
}

FORBIDDEN_SHELL_TOKENS = {
    "|", "&", ";", ">", "<", "`", "$", "\n", "\r", "&&", "||", ";;",
}

FORBIDDEN_DANGEROUS_COMMANDS = {
    "rm", "del", "rmdir", "rd", "format", "shutdown", "curl", "wget",
    "nc", "netcat", "bash", "sh", "powershell", "powershell.exe", "cmd", "cmd.exe",
}

# Named npm test scripts are common for environment-specific suites
# (test:mysql, test:integration:mysql).  Keep the namespace narrow: every
# segment must be an identifier and the root must be exactly ``test``.
# This intentionally excludes lifecycle siblings (pretest/posttest) and
# unrelated scripts such as migrate/deploy.
NPM_TEST_SCRIPT_PATTERN = re.compile(
    r"^test(?::[A-Za-z0-9][A-Za-z0-9._-]*)+$"
)

_TRANSIENT_HOST_FAILURE_PATTERNS = (
    ("CAPACITY", re.compile(r"\b503\b|service unavailable|(?:\bunavailable\b).*(?:capacity|temporar|server)|no capacity available", re.I)),
    ("RATE_LIMIT", re.compile(r"(?:\b429\b|rate[ -]?limit|too many requests|resource_exhausted)", re.I)),
    ("BAD_GATEWAY", re.compile(r"\b502\b|bad gateway", re.I)),
    ("GATEWAY_TIMEOUT", re.compile(r"\b504\b|gateway timeout", re.I)),
    ("TRANSIENT_NETWORK", re.compile(r"connection (?:reset|aborted)|temporar(?:y|ily) unavailable|i/o timeout|Reconnecting\.{3}\s*\d+/\d+\s*\((?:request timed out|stream disconnected before completion:)", re.I)),
)
_NON_RETRYABLE_HOST_FAILURE_PATTERN = re.compile(
    r"permission|denied_actions|access denied|unauthori[sz]ed|forbidden|authentication|"
    r"invalid argument|model .*not found|context length|billing|quota (?:exhausted|exceeded)",
    re.I,
)


SENSITIVE_QA_ENV_NAME_PARTS = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "COOKIE",
    "API_KEY",
    "ACCESS_KEY",
    "PRIVATE_KEY",
    "PROXY",
)


def _transient_host_failure_kind(value: Any) -> Optional[str]:
    """Classify only explicit, retry-safe host/service failures.

    Protocol, permission, authentication, quota, and business failures are
    intentionally excluded.  A bounded retry must never turn a semantic
    failure into a silent success path.
    """
    if isinstance(value, AgentResult):
        if value.status == AgentStatus.SUCCESS:
            return None
        text = "\n".join(filter(None, (value.error_message, value.output)))
    else:
        text = str(value or "")
    if not text or _NON_RETRYABLE_HOST_FAILURE_PATTERN.search(text):
        return None
    for kind, pattern in _TRANSIENT_HOST_FAILURE_PATTERNS:
        if pattern.search(text):
            return kind
    return None


def _is_repairable_test_failure(command: str, exit_code: int, output: str) -> bool:
    if exit_code in (0, 124):
        return False
    if re.search(r"(?i)ModuleNotFoundError|command not found|is not recognized as|No module named|ImportError while loading", output):
        return False
    if command.startswith("git diff --check "):
        return bool(re.search(r"trailing whitespace|space before tab|new blank line at EOF|leftover conflict marker", output, re.I))
    return bool(re.search(r"(?im)(?:^FAILED\s+\S+|\b[1-9]\d* failed\b|^not ok\s+\d+|^# fail [1-9])", output))


def _is_known_test_infrastructure_failure(exit_code: int, output: str) -> bool:
    """Return true only for deterministic host/tooling failures.

    Test setup/teardown exceptions, database schema errors, compilation errors,
    and unknown non-zero exits are deliberately *not* infrastructure failures:
    semantic QA must see their evidence and can return them to Builder.  This
    avoids turning ordinary candidate defects into recurring human pauses.
    """
    if exit_code == 124:
        return True
    hard_infrastructure_patterns = (
        r"Runner command exception:\s*(?:FileNotFoundError|PermissionError|OSError)",
        r"(?:command not found|is not recognized as (?:the name of )?(?:a cmdlet|an internal or external command))",
        r"(?:No module named pytest|ModuleNotFoundError:\s*No module named ['\"]pytest['\"])",
        r"(?:No space left on device|disk quota exceeded|out of memory|cannot allocate memory)",
    )
    if any(re.search(pattern, output, re.I) for pattern in hard_infrastructure_patterns):
        return True
    # Network/authentication text emitted *inside* a named test is evidence for
    # semantic QA: it may be the behavior under test or a candidate config bug.
    if re.search(r"(?im)^(?:FAILED|ERROR)\s+\S+", output):
        return False
    external_service_patterns = (
        r"(?:connection refused|connection timed out|connectex:|temporary failure in name resolution|"
        r"name or service not known|could not translate host name|server has gone away)",
        r"(?:Access denied for user|authentication failed|password authentication failed)",
        r"(?:certificate verify failed|TLS handshake timeout)",
    )
    return any(re.search(pattern, output, re.I) for pattern in external_service_patterns)


def _summarize_qa_command_output(command: str, exit_code: int, output: str) -> Dict[str, Any]:
    """Build a deterministic, non-secret execution summary for managed QA."""
    counts: Dict[str, int] = {}
    for label, pattern in (
        ("passed", r"(?i)\b(\d+)\s+passed\b"),
        ("failed", r"(?i)\b(\d+)\s+failed\b"),
        ("errors", r"(?i)\b(\d+)\s+errors?\b"),
        ("skipped", r"(?i)\b(\d+)\s+skipped\b"),
        ("warnings", r"(?i)\b(\d+)\s+warnings?\b"),
        ("tests", r"(?im)^\s*Tests\s+(\d+)\b"),
    ):
        matches = re.findall(pattern, output)
        if matches:
            counts[label] = int(matches[-1])
    parsed_counts = None
    try:
        from .required_proof import parse_suite_counts
        parsed_counts = parse_suite_counts(output)
    except Exception:
        parsed_counts = {"collected": None, "executed": None, "compile_failed": False}
    no_tests = bool(re.search(r"(?i)\b(?:no tests? (?:ran|found)|collected 0 items)\b", output))
    if parsed_counts.get("collected") == 0 or parsed_counts.get("executed") == 0:
        no_tests = True
    parts = [f"exit_code={exit_code}"]
    parts.extend(f"{name}={value}" for name, value in counts.items())
    if no_tests:
        parts.append("no_tests_detected=true")
    if len(parts) == 1:
        parts.append(f"output_lines={len(output.splitlines())}")
    return {
        "text": "; ".join(parts),
        "counts": counts,
        "collected": parsed_counts.get("collected") if parsed_counts else None,
        "executed": parsed_counts.get("executed") if parsed_counts else None,
        "compile_failed": bool(parsed_counts.get("compile_failed")) if parsed_counts else False,
        "no_tests_detected": no_tests,
        "output_chars": len(output),
        "command": command,
    }


def _compact_test_diagnostics(
    diagnostics: Sequence[Mapping[str, Any]],
    *,
    max_total_chars: int = 18_000,
    max_findings_per_command: int = 40,
) -> List[Dict[str, Any]]:
    """Reduce repetitive test logs to deterministic, repair-oriented findings."""
    remaining = max_total_chars
    compacted: List[Dict[str, Any]] = []
    finding_pattern = re.compile(
        r"(?i)(?:^FAILED\s+|^ERROR\s+|UnicodeDecodeError|ModuleNotFoundError|"
        r"Table\s+['\"].+?doesn't exist|trailing whitespace|space before tab|"
        r"new blank line at EOF|leftover conflict marker|AssertionError|"
        r"\b[1-9]\d* failed\b|\b[1-9]\d* errors?\b)"
    )
    for diagnostic in diagnostics:
        command = str(diagnostic.get("command", ""))
        exit_code = diagnostic.get("exit_code")
        raw = str(diagnostic.get("output_excerpt", ""))
        findings: List[str] = []
        seen: Set[str] = set()
        for line in raw.splitlines():
            normalized = line.strip()
            if not normalized or not finding_pattern.search(normalized):
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            findings.append(normalized[:1000])
            if len(findings) >= max_findings_per_command:
                break
        if not findings and raw:
            findings.append(raw[-2000:])
        joined = "\n".join(findings)
        if len(joined) > remaining:
            joined = joined[:remaining] + "\n[diagnostics compacted]"
        remaining = max(0, remaining - len(joined))
        compacted.append({
            "command": command,
            "exit_code": exit_code,
            "findings": joined,
            "source_output_truncated": bool(diagnostic.get("output_truncated")) or len(raw) > len(joined),
        })
        if remaining == 0:
            break
    return compacted


def _derive_command_failure_defects(
    task_id: str,
    diagnostics: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Turn Runner-owned command failures into actionable Builder defects."""
    defects: List[Dict[str, Any]] = []
    serial = 1
    for diagnostic in _compact_test_diagnostics(diagnostics):
        if diagnostic.get("exit_code") == 0:
            continue
        command = str(diagnostic.get("command", ""))
        findings = str(diagnostic.get("findings", "")).strip()
        if command.startswith("git diff --check "):
            count_before = len(defects)
            for line in findings.splitlines():
                match = re.match(r"^(.+?):(\d+):\s*(.+)$", line)
                if not match:
                    continue
                defects.append({
                    "defect_id": f"DEF-{task_id}-RUNNER-{serial:02d}",
                    "severity": "P2",
                    "file_path": match.group(1),
                    "line_range": match.group(2),
                    "description": f"Candidate format gate failed: {match.group(3)}",
                    "suggested_fix": "Remove the reported whitespace/format defect without changing unrelated behavior.",
                })
                serial += 1
            if len(defects) > count_before:
                continue
        defects.append({
            "defect_id": f"DEF-{task_id}-RUNNER-{serial:02d}",
            "severity": "P1",
            "description": (
                f"Runner-controlled command `{command}` exited {diagnostic.get('exit_code')}. "
                f"Repair the candidate so the same command passes. Key findings:\n{findings or '[no parseable finding]'}"
            )[:8000],
            "suggested_fix": "Fix the underlying application, migration, or test code; do not bypass or weaken the command gate.",
        })
        serial += 1
    return defects


def _build_qa_subprocess_env(
    worktree_dir: Optional[str] = None,
    command_args: Sequence[str] = (),
) -> Dict[str, str]:
    """Create a deterministic test environment without inherited host credentials.

    When worktree_dir is provided, prepends candidate worktree package roots
    (such as <worktree>/backend or <worktree>/src) to PYTHONPATH so that
    editable installs in a shared project_root .venv never shadow the candidate
    code under test.
    """
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not any(part in key.upper() for part in SENSITIVE_QA_ENV_NAME_PARTS)
    }
    clean_env.update({
        "CI": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_UPDATE_NOTIFIER": "1",
        "NPM_CONFIG_AUDIT": "false",
        "NPM_CONFIG_FUND": "false",
        "NPM_CONFIG_UPDATE_NOTIFIER": "false",
    })
    if worktree_dir and os.path.isdir(worktree_dir):
        python_roots: List[str] = []
        seen = set()

        def _add_root(path: str) -> None:
            abs_p = os.path.abspath(path)
            norm = os.path.normcase(abs_p)
            if norm not in seen and os.path.isdir(abs_p) and _is_inside_dir(abs_p, worktree_dir):
                seen.add(norm)
                python_roots.append(abs_p)

        def _add_package_roots(base_dir: str) -> None:
            _add_root(base_dir)
            _add_root(os.path.join(base_dir, "src"))
            packages_dir = os.path.join(base_dir, "packages")
            if os.path.isdir(packages_dir):
                try:
                    entries = sorted(os.listdir(packages_dir))
                except OSError:
                    entries = []
                for entry in entries:
                    pkg_dir = os.path.join(packages_dir, entry)
                    if os.path.isdir(pkg_dir):
                        _add_root(pkg_dir)
                        _add_root(os.path.join(pkg_dir, "src"))

        for arg in command_args[1:]:
            if not isinstance(arg, str) or not arg or arg.startswith("-"):
                continue
            normalized = arg.replace("\\", "/").strip("/")
            if "/" in normalized:
                top_dir = normalized.split("/", 1)[0]
                if top_dir and top_dir not in (".", ".."):
                    _add_package_roots(os.path.join(worktree_dir, top_dir))

        _add_package_roots(worktree_dir)

        if python_roots:
            existing = clean_env.get("PYTHONPATH", "").strip()
            if existing:
                python_roots.append(existing)
            clean_env["PYTHONPATH"] = os.pathsep.join(python_roots)
    return clean_env


def _is_inside_dir(path: str, directory: str) -> bool:
    norm_dir = os.path.normcase(os.path.realpath(directory))
    for candidate in (os.path.abspath(path), os.path.realpath(path)):
        try:
            if os.path.commonpath([norm_dir, os.path.normcase(candidate)]) == norm_dir:
                return True
        except ValueError:
            continue
    return False


def _is_venv_python(exe_path: str) -> bool:
    venv_root = os.path.dirname(os.path.dirname(os.path.abspath(exe_path)))
    return os.path.isfile(os.path.join(venv_root, "pyvenv.cfg"))


def _resolve_main_repo_root(worktree_dir: str) -> Optional[str]:
    """Derive the trusted main repository root from an isolated git worktree."""
    if not worktree_dir or not os.path.isdir(worktree_dir):
        return None
    try:
        raw = subprocess.check_output(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=worktree_dir,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).strip()
    except Exception:
        return None
    if not raw:
        return None
    common_dir = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(worktree_dir, raw))
    if os.path.basename(common_dir).lower() == ".git":
        main_root = os.path.dirname(common_dir)
        if os.path.isdir(main_root) and not _is_inside_dir(main_root, worktree_dir):
            return main_root
    return None


def _resolve_qa_python_executable(
    worktree_dir: str,
    runner_args: Sequence[str],
    project_root: Optional[str] = None,
) -> Optional[str]:
    """Resolve a trusted Python interpreter outside the candidate worktree.

    Prefers an explicit YY_FLOW_QA_PYTHON override, an already-active venv
    interpreter, or a project_root .venv (including monorepo subdirs like
    backend/.venv matching the test target), while strictly refusing any
    executable located inside the Builder-writable worktree_dir.
    """
    env_py = os.environ.get("YY_FLOW_QA_PYTHON", "").strip()
    if env_py and os.path.isfile(env_py) and not _is_inside_dir(env_py, worktree_dir):
        return os.path.abspath(env_py)

    if sys.executable and _is_venv_python(sys.executable) and not _is_inside_dir(sys.executable, worktree_dir):
        return os.path.abspath(sys.executable)

    search_roots: List[str] = []
    for candidate_root in (project_root, _resolve_main_repo_root(worktree_dir)):
        if (
            candidate_root
            and os.path.isdir(candidate_root)
            and not _is_inside_dir(candidate_root, worktree_dir)
        ):
            norm_root = os.path.normcase(os.path.realpath(candidate_root))
            if norm_root not in [os.path.normcase(os.path.realpath(r)) for r in search_roots]:
                search_roots.append(candidate_root)

    if search_roots:
        venv_roots: List[str] = []
        seen_roots = set()

        def _add_venv_root(root_dir: str) -> None:
            for name in (".venv", "venv"):
                cand = os.path.join(root_dir, name)
                norm = os.path.normcase(os.path.abspath(cand))
                if norm not in seen_roots:
                    seen_roots.add(norm)
                    venv_roots.append(cand)

        for root in search_roots:
            for arg in runner_args:
                if not arg or arg.startswith("-"):
                    continue
                normalized = arg.replace("\\", "/").strip("/")
                if "/" in normalized:
                    top_dir = normalized.split("/", 1)[0]
                    if top_dir and top_dir not in (".", ".."):
                        sub_root = os.path.join(root, top_dir)
                        if os.path.isdir(sub_root):
                            _add_venv_root(sub_root)

            _add_venv_root(root)

        rel_bins = (
            (os.path.join("Scripts", "python.exe"),)
            if sys.platform.startswith("win")
            else (os.path.join("bin", "python"), os.path.join("bin", "python3"))
        )
        for venv_root in venv_roots:
            for rel_bin in rel_bins:
                cand_py = os.path.join(venv_root, rel_bin)
                if (
                    os.path.isfile(cand_py)
                    and _is_venv_python(cand_py)
                    and not _is_inside_dir(cand_py, worktree_dir)
                ):
                    return os.path.abspath(cand_py)

    if sys.executable:
        return os.path.abspath(sys.executable)
    return None


def _validate_qa_test_command(
    test_cmd: str,
    worktree_dir: str,
    project_root: Optional[str] = None,
) -> Tuple[bool, Optional[str], List[str]]:
    """严格校验 QA 测试命令族、受控参数与路径边界（P2 门禁）"""
    if not test_cmd or not test_cmd.strip():
        return False, "QA test command cannot be empty", []

    for token in FORBIDDEN_SHELL_TOKENS:
        if token in test_cmd:
            return False, f"Dangerous shell operator '{token}' forbidden in QA test command", []

    try:
        args = shlex.split(test_cmd, posix=(sys.platform != "win32"))
    except Exception as e:
        return False, f"Failed to parse test command: {e}", []

    # Windows shlex(posix=False) preserves surrounding quotes.  Normalize only
    # balanced outer quotes; embedded content and shell operators remain subject
    # to the existing fail-closed checks above.
    args = [
        arg[1:-1] if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in {'"', "'"} else arg
        for arg in args
    ]

    if not args:
        return False, "QA test command parsed to empty argument list", []

    raw_bin = args[0]
    base_bin = os.path.basename(raw_bin).lower()

    if not os.path.isabs(raw_bin) and os.path.dirname(raw_bin):
        return False, "QA test executable must be an absolute trusted interpreter or a bare allowlisted command", []

    if os.path.isabs(raw_bin):
        is_allowed_bin = bool(
            sys.executable
            and os.path.normcase(os.path.realpath(raw_bin))
            == os.path.normcase(os.path.realpath(sys.executable))
        )
    else:
        is_allowed_bin = base_bin in ALLOWED_TEST_BINARIES
    if not is_allowed_bin:
        return False, f"Binary '{raw_bin}' is not in allowed test runner whitelist ({sorted(ALLOWED_TEST_BINARIES)})", []

    if base_bin in FORBIDDEN_DANGEROUS_COMMANDS:
        return False, f"Command '{base_bin}' is strictly forbidden in QA test execution", []

    python_bins = {"python", "python.exe", "python3", "python3.exe", "py", "py.exe"}
    if sys.executable:
        python_bins.add(os.path.basename(sys.executable).lower())
    if base_bin in python_bins:
        if len(args) < 3 or args[1:3] != ["-m", "pytest"]:
            return False, "Python QA commands must use the controlled 'python -m pytest' entry point", []
        runner_args = args[3:]
    elif base_bin in {"pytest", "pytest.exe"}:
        runner_args = args[1:]
    elif base_bin in {"npm", "npm.cmd", "npm.exe"}:
        if args[1:2] == ["test"]:
            runner_args = args[2:]
        elif len(args) >= 3 and args[1] == "run":
            npm_script = args[2]
            if npm_script in {"test", "build"} or NPM_TEST_SCRIPT_PATTERN.fullmatch(npm_script):
                runner_args = args[3:]
            else:
                return False, (
                    "npm QA scripts are limited to 'test', 'test:<safe-namespace>', or 'build'"
                ), []
        else:
            return False, (
                "npm QA commands are limited to 'npm test', 'npm run test[:<safe-namespace>]', "
                "or 'npm run build'"
            ), []
    elif base_bin in {"npx", "npx.cmd", "npx.exe"}:
        if len(args) < 3 or args[1].lower() != "--no-install" or args[2].lower() not in {"jest", "vitest", "mocha"}:
            return False, "npx QA commands require '--no-install' and are limited to jest, vitest, or mocha", []
        runner_args = args[3:]
    elif base_bin in {"cargo", "cargo.exe", "go", "go.exe"}:
        if args[1:2] != ["test"]:
            return False, f"{base_bin} QA commands must use the 'test' subcommand", []
        runner_args = args[2:]
    else:
        return False, f"Unsupported QA command shape for '{base_bin}'", []

    # Resolve the executable before dispatch. On Windows, CreateProcess does not
    # reliably expand a bare `npm` to npm.cmd when shell=False. Python/pytest are
    # pinned to the interpreter that launched the Runner; other allowlisted
    # tools must resolve outside the candidate workspace to prevent PATH shadowing.
    if base_bin in python_bins:
        resolved_py = _resolve_qa_python_executable(worktree_dir, runner_args, project_root=project_root)
        if not resolved_py:
            return False, "[INFRA_TOOL_MISSING] Runner Python executable is unavailable", []
        resolved_args = [resolved_py, *args[1:]]
    elif base_bin in {"pytest", "pytest.exe"}:
        resolved_py = _resolve_qa_python_executable(worktree_dir, runner_args, project_root=project_root)
        if not resolved_py:
            return False, "[INFRA_TOOL_MISSING] Runner Python executable is unavailable", []
        resolved_args = [resolved_py, "-m", "pytest", *args[1:]]
    else:
        resolved_bin = shutil.which(raw_bin)
        if not resolved_bin:
            return False, f"[INFRA_TOOL_MISSING] QA test executable '{raw_bin}' was not found on PATH", []
        resolved_bin = os.path.realpath(resolved_bin)
        norm_worktree = os.path.normcase(os.path.realpath(worktree_dir))
        norm_resolved_bin = os.path.normcase(resolved_bin)
        try:
            resolved_inside_worktree = os.path.commonpath([norm_worktree, norm_resolved_bin]) == norm_worktree
        except ValueError:
            resolved_inside_worktree = False
        if resolved_inside_worktree:
            return False, f"QA test executable '{resolved_bin}' resolves inside the candidate workspace", []
        resolved_args = [resolved_bin, *args[1:]]

    forbidden_runner_flags = {
        "-p", "--pyargs", "-c", "--config-file", "--rootdir", "--confcutdir",
        "--override-ini", "-o", "--basetemp", "--ignore", "--ignore-glob",
    }
    for index, arg in enumerate(runner_args):
        lowered = arg.lower()
        flag_name = lowered.split("=", 1)[0]
        if flag_name in forbidden_runner_flags:
            return False, f"QA runner option '{arg}' is forbidden by the production allowlist", []
        if index > 0 and runner_args[index - 1].lower() in forbidden_runner_flags:
            return False, f"QA runner option value '{arg}' is forbidden by the production allowlist", []

    norm_worktree = os.path.normcase(os.path.realpath(worktree_dir))
    for arg in runner_args:
        path_value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if arg.startswith("-") and path_value == arg:
            continue
        looks_like_path = (
            os.path.isabs(path_value)
            or "/" in path_value
            or "\\" in path_value
            or path_value.endswith((".py", ".js", ".ts", ".java", ".go", ".rs"))
            or os.path.exists(os.path.join(worktree_dir, path_value))
        )
        if not looks_like_path:
            continue
        full_arg_path = os.path.normcase(os.path.realpath(os.path.join(worktree_dir, path_value)))
        try:
            inside = os.path.commonpath([norm_worktree, full_arg_path]) == norm_worktree
        except ValueError:
            inside = False
        if not inside:
            return False, f"Argument path '{path_value}' escapes worktree boundary '{worktree_dir}'", []

    return True, None, resolved_args

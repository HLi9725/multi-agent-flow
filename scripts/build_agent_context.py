#!/usr/bin/env python3
"""
动态角色 Prompt 上下文裁剪合成器 (Build Agent Context CLI)
"""
import os
import sys
import yaml
import argparse
from typing import Dict, Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WORKFLOW_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
AGENTS_DIR = os.path.join(WORKFLOW_ROOT, "agents")
RULES_DIR = os.path.join(WORKFLOW_ROOT, "rules")
REFERENCES_DIR = os.path.join(WORKFLOW_ROOT, "references")

def load_role_yaml(role: str) -> Dict[str, Any]:
    role_map = {
        "PM": "01-pm.yaml",
        "ARCHITECT": "02-architect.yaml",
        "DEV": "03-dev.yaml",
        "REVIEWER": "04-reviewer.yaml",
        "QA": "05-qa.yaml",
        "DOCS": "06-docs.yaml",
        "DEVOPS": "07-devops.yaml",
        "FRONTEND": "08-frontend.yaml"
    }
    file_name = role_map.get(role.upper())
    if not file_name:
        return {}
    file_path = os.path.join(AGENTS_DIR, file_name)
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}

def read_markdown_section(filepath: str, max_lines: int = 40) -> str:
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            lines = [line for line in f if line.strip() and not line.startswith('# ')]
            return "".join(lines[:max_lines])
    return ""

def build_context(role: str, action: str = "general", profile_id: str = None) -> str:
    role_upper = role.upper()
    role_data = load_role_yaml(role_upper)

    context_output = []
    context_output.append(f"#  动态 Agent 裁剪上下文 (Role: {role_upper} | Action: {action})\n")

    # 1. 专家角色专有规则
    if role_data:
        context_output.append("## 1. 专家身份与职责")
        boundaries = role_data.get("boundaries", {})
        max_parallel = boundaries.get("max_parallel_tasks", role_data.get("max_parallel_tasks"))
        can_claim = boundaries.get("can_self_claim", role_data.get("can_self_claim"))
        context_output.append(f"- **角色代码**: {role_data.get('role')}")
        context_output.append(f"- **身份名称**: {role_data.get('name')}")
        context_output.append(f"- **并发上限**: {max_parallel}")
        context_output.append(f"- **允许自领取**: {can_claim}")

        tech = role_data.get("tech_stack", {})
        if tech:
            context_output.append(f"- **技术栈绑定**: {tech}")

        context_output.append("\n**职责清单**:")
        for resp in role_data.get("responsibilities", []):
            context_output.append(f"  - {resp}")

        context_output.append("\n**允许返回的流转结论（只读角色不直接落库）**:")
        for trans in role_data.get("allowed_transitions", []):
            context_output.append(f"  - {trans}")
        context_output.append("\n")

    context_output.append("## 2. 状态写入所有权")
    context_output.append("Reviewer、QA、Verifier 只返回绑定任务、候选和身份的结论；Runner 或主协调者核验后落库。")
    context_output.append("公共安全规则在下方完整加载一次，不另造可能漂移的摘要。子代理规范仅在初始化、安装或导出格式变更时查证。")
    context_output.append("\n")

    # 3. 对应 Action 的极简门控提示
    context_output.append(f"## 3. 当前动作 [{action.upper()}] 防错要点")
    if action == "claim":
        context_output.append("- 确认并发任务数 ≤3；")
        context_output.append("- 先通过 API/CLI 更新看板为 `进行中` 并设置 Assignee 为自己。")
    elif action == "dispatch":
        context_output.append("- 执行任务分级三问判定 (L0/L1/L2)：")
        context_output.append("  1. 会留下文件/仓库变更吗？否 -> L0 即时问答（直接作答不建卡，L0 无卡不违规）；")
        context_output.append("  2. 留下的东西需要事后追溯吗？否 -> L0，是 -> L1 建卡；")
        context_output.append("  3. 需要多角色协作或动核心资产吗？是 -> L2；实际质量链以已固化 Profile 为准，任务类型不授予免检。")
        context_output.append("- 硬红线：修改文件/仓库必建卡；结论被引用必建卡；用户显式要求建卡必建卡。")
    elif action == "submit":
        context_output.append("- 生成/更新开发任务报告；")
        context_output.append("- 更新看板为 `审查中`，处理人同步更改为 `REVIEWER`。")
    elif action == "review":
        context_output.append("- 只读返回 PASS 或 REJECT；主协调者核验后转至测试中或已退回，不由 Reviewer 执行写入。")
    elif action == "test":
        context_output.append("- 只读返回 PASS 或 FAIL；主协调者核验后落库并在完成时写结束时间，不由 QA 写入。")
        context_output.append("- 托管模式由 Runner 执行命令，QA 不重跑；原生模式由 QA 执行一次约定的最终测试。")
    else:
        context_output.append("- 严格遵守【状态与处理人原子绑定】原则。")

    try:
        from _lib.core.rule_source import RuleSourceError, load_rule_bundle
    except ImportError:
        from scripts._lib.core.rule_source import RuleSourceError, load_rule_bundle
    try:
        selected_profile = profile_id if profile_id is not None else os.environ.get("YY_FLOW_PROFILE", "standard")
        if selected_profile not in ("standard", "lite", "docs-short"):
            raise RuleSourceError("上下文必须绑定已固化的有效 Profile，不在此入口选择或降级策略")
        bundle = load_rule_bundle(role_upper, action=action, host=os.environ.get("YY_FLOW_HOST", "cursor"), profile_id=selected_profile)
    except RuleSourceError as exc:
        raise SystemExit(str(exc))
    context_output.append("## 4. 按需加载的完整规则")
    context_output.append(bundle)
    rendered = "\n".join(context_output)
    if "公共安全规则" not in rendered:
        raise SystemExit("安全规则未完整进入上下文，拒绝启动")
    return rendered

def main():
    parser = argparse.ArgumentParser(description="动态角色 Prompt 上下文裁剪合成器")
    parser.add_argument("--role", required=True, help="角色代码 (PM|ARCHITECT|DEV|FRONTEND|REVIEWER|QA|DOCS|DEVOPS)")
    parser.add_argument("--action", default="general", help="当前动作 (claim|submit|review|test|approve|dispatch|general)")
    parser.add_argument("--profile", choices=("standard", "lite", "docs-short"), default=None,
                        help="已固化 Profile，仅控制上下文内容，不选择或持久化策略")

    args = parser.parse_args()

    context = build_context(role=args.role, action=args.action, profile_id=args.profile)
    print(context)

if __name__ == "__main__":
    if __package__:
        from ._lib.cli_stdio import ensure_utf8_stdio
    else:
        from _lib.cli_stdio import ensure_utf8_stdio
    ensure_utf8_stdio()
    main()

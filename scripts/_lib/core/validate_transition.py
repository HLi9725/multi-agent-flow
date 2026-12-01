#!/usr/bin/env python3
"""
状态流转与角色门控强校验预检脚本 (Validate Transition CLI)
支持 A-G 全量 7 类任务类型 (task_type) 转换权限矩阵防越权物理硬拦截。
"""
import sys
import os
import json
import argparse
from typing import List, Dict

_SCRIPTS_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)

from enums import TaskStatus, TaskType, RoleEnum, normalize_role

ROLE_BASE_PERMISSIONS: Dict[str, List[str]] = {
    "PM": [
        "待开始 -> 进行中",
        "待开始 -> 已验收",
        "待开始 -> 已取消",
        "进行中 -> 已验收",
        "进行中 -> 已取消",
        "审查中 -> 测试中",
        "审查中 -> 已退回",
        "审查中 -> 已取消",
        "测试中 -> 已完成",
        "测试中 -> 已退回",
        "测试中 -> 已取消",
        "已完成 -> 已验收",
        "已完成 -> 已退回",
        "已完成 -> 已取消",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已完成",
        "已阻塞 -> 已退回",
        "已阻塞 -> 已取消",
        "已退回 -> 进行中",
        "已退回 -> 已取消"
    ],
    "ARCHITECT": [
        "待开始 -> 进行中",
        "进行中 -> 已完成",
        "进行中 -> 审查中",
        "已退回 -> 进行中",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已完成",
        "已阻塞 -> 已退回"
    ],
    "DEV": [
        "待开始 -> 进行中",
        "进行中 -> 审查中",
        "已退回 -> 进行中",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已完成",
        "已阻塞 -> 已退回"
    ],
    "FRONTEND": [
        "待开始 -> 进行中",
        "进行中 -> 审查中",
        "已退回 -> 进行中",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已完成",
        "已阻塞 -> 已退回"
    ],
    "REVIEWER": [
        "待开始 -> 进行中",
        "进行中 -> 已完成",
        "已退回 -> 进行中",
        "审查中 -> 测试中",
        "审查中 -> 已退回",
        "审查中 -> 已阻塞",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 审查中",
        "已阻塞 -> 已退回"
    ],
    "QA": [
        "待开始 -> 进行中",
        "进行中 -> 已完成",
        "已退回 -> 进行中",
        "测试中 -> 已完成",
        "测试中 -> 已退回",
        "测试中 -> 已阻塞",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 测试中",
        "已阻塞 -> 已退回"
    ],
    "DOCS": [
        "待开始 -> 进行中",
        "进行中 -> 已完成",
        "已退回 -> 进行中",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已完成",
        "已阻塞 -> 已退回"
    ],
    "DEVOPS": [
        "待开始 -> 进行中",
        "进行中 -> 已完成",
        "已退回 -> 进行中",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已完成",
        "已阻塞 -> 已退回"
    ],
    "VERIFIER": [
        "进行中 -> 已退回",
        "进行中 -> 已阻塞",
        "已阻塞 -> 进行中",
        "已阻塞 -> 已退回"
    ]
}


SPECIAL_DIRECT_COMPLETE_TYPES = sorted(list(TaskType.short_chain_types()))


# 代行白名单:当前 role (即"被代行目标角色") → 哪些"代行来源角色"是合法的
# 设计原则:
#   - PM 是收口角色(验收/分配),任何角色可代行 PM(常见:任何角色代为验收)
#   - 其他 7 角色(执行类)只接受 PM 代行(典型:PM 兼任审查/测试/文档)与 USER 授权
#   - 同级互代行(DEV↔FRONTEND)被禁止(防止隐性越权——代码任务不可互换代写)
#   - USER 标识表示"人类用户授权代行",优先级最高,任何目标角色都接受
DELEGATION_ALLOW_MATRIX: Dict[str, List[str]] = {
    "PM":        ["PM", "ARCHITECT", "DEV", "FRONTEND", "REVIEWER", "QA", "DOCS", "DEVOPS", "USER"],
    "REVIEWER":  ["PM", "USER"],
    "QA":        ["PM", "USER"],
    "ARCHITECT": ["PM", "USER"],
    "DEV":       ["PM", "USER"],
    "FRONTEND":  ["PM", "USER"],
    "DOCS":      ["PM", "USER"],
    "DEVOPS":    ["PM", "USER"],
}


def validate_delegation_authority(current_role: str, delegated_by: str) -> bool:
    """
    提权代行白名单校验:校验 "delegated_by 代行 current_role" 是否在白名单内。
    返回 True=合法代行, False=非法代行(阻断)。
    当 delegated_by 为空/None 时,直接返回 True(无代行声明,交给 validate 的常规权限矩阵处理)。
    """
    if not delegated_by or not str(delegated_by).strip():
        return True
    role_upper = str(current_role).upper().strip()
    by_upper = str(delegated_by).upper().strip()
    allowed = DELEGATION_ALLOW_MATRIX.get(role_upper, [])
    if by_upper in [a.upper() for a in allowed]:
        return True
    print(f"[REJECT 代行未授权] 角色 {role_upper} 不接受来自 {by_upper} 的代行授权 (白名单: {allowed})")
    return False


def validate(role: str, from_status: str, to_status: str, assignee: str, end_time: str, active_dev_count: int, task_type: str = "A", task_name: str = "", max_parallel: int = 3, remarks: str = "", special_types: List[str] = None, delegated_by: str = "", delegation_reason: str = "", workflow_policy: Dict = None, changed_files: List[Dict] = None, evidence_root: str = "", evidence_id: str = "", candidate_commit: str = "", builder_session_id: str = "") -> bool:
    # 0. 提权代行白名单硬校验 (Fail-Closed)
    if not validate_delegation_authority(role, delegated_by):
        return False

    transition_key = f"{from_status} -> {to_status}"
    role_upper = role.upper()
    type_upper = task_type.upper()
    direct_types = [t.upper() for t in (special_types or SPECIAL_DIRECT_COMPLETE_TYPES)]

    allowed_list = list(ROLE_BASE_PERMISSIONS.get(role_upper, []))
    is_hotfix = bool(task_name and "[HOTFIX]" in task_name.upper())
    try:
        from .workflow_policy import merge_policy
    except ImportError:
        from workflow_policy import merge_policy
    policy = merge_policy(workflow_policy, remarks or "")
    profile_id = str((policy or {}).get("profile_id") or "")
    risk_level = str((policy or {}).get("risk_level") or "")
    try:
        from .workflow_policy import PolicyError, assess_docs, classify_change, verify_verifier_evidence
    except ImportError:
        from workflow_policy import PolicyError, assess_docs, classify_change, verify_verifier_evidence
    files = list(changed_files or [])
    change_level, fresh_signals = classify_change(files, "") if files else ("unspecified", [])
    if change_level == "high" or fresh_signals:
        risk_level = "high"
    lite_complete = False
    docs_complete = False
    if transition_key == "进行中 -> 已完成" and profile_id == "lite" and role_upper == "VERIFIER":
        lookup_id = evidence_id or str((policy or {}).get("verifier_evidence_id") or "")
        if not files:
            print("[REJECT 策略拦截] Lite 完成前必须重扫当前 diff。")
            return False
        if change_level != "low":
            print("[REJECT 策略拦截] 最新 diff 不是可肯定的低风险，停止轻量路径并重新计划。")
            return False
        if not evidence_root or not lookup_id or not candidate_commit:
            print("[REJECT 策略拦截] Lite 完成必须读取绑定当前候选的 Verifier 证据。")
            return False
        from _lib.core.evidence_store import EvidenceStore
        try:
            record = EvidenceStore(evidence_root).read(lookup_id)
            verify_verifier_evidence(record, candidate=candidate_commit, builder_session_id=builder_session_id)
        except (PolicyError, Exception) as evidence_error:
            print(f"[REJECT 策略拦截] Verifier 证据无效: {evidence_error}")
            return False
        lite_complete = True
    if transition_key == "进行中 -> 已完成" and profile_id == "docs-short" and role_upper in ("DEV", "DOCS", "FRONTEND"):
        if not files:
            print("[REJECT 策略拦截] 文档短链完成前必须重扫当前 diff。")
            return False
        docs_ok, doc_errors = assess_docs(files)
        if fresh_signals or not docs_ok:
            print("[REJECT 策略拦截] 文档短链重扫未通过: " + "; ".join(doc_errors or ["高风险"]))
            return False
        docs_complete = True

    # 0. 终态不可逆流拦截：已处于终态【已验收】或【已取消】的任务，禁止任何状态修改
    if from_status in ["已验收", "已取消"] and from_status != to_status:
        print(f"[REJECT 终态防篡改] 任务已处于终态【{from_status}】，禁止修改为【{to_status}】！")
        return False

    # 1. 任务类型特权解锁
    # [HOTFIX] 紧急修复通道: 放行 DEV/FRONTEND 直接从 "进行中 -> 已完成"
    if is_hotfix and role_upper in ["DEV", "FRONTEND"]:
        allowed_list.append("进行中 -> 已完成")

    # F 类 (阶段总结): 解锁 PM 从 "进行中 -> 已完成"
    if role_upper == "PM" and type_upper == "F":
        allowed_list.append("进行中 -> 已完成")

    # 特权类任务 (默认 B 架构, C 文档, D 运维, G 环境搭建): 解锁 DEV/FRONTEND 直接推至 "已完成"
    if role_upper in ["DEV", "FRONTEND"] and type_upper in direct_types:
        allowed_list.append("进行中 -> 已完成")
    if lite_complete or docs_complete:
        allowed_list.append("进行中 -> 已完成")

    if profile_id == "lite" and transition_key in ("进行中 -> 审查中", "审查中 -> 测试中"):
        print("[REJECT 策略拦截] Lite 任务不能进入独立审查或测试；请使用 Verifier。")
        return False
    if profile_id == "docs-short" and transition_key == "进行中 -> 已完成" and not docs_complete:
        print("[REJECT 策略拦截] 文档短链尚未通过对当前 diff 的必要检查。")
        return False
    if profile_id == "lite" and transition_key == "进行中 -> 已完成" and not lite_complete:
        print("[REJECT 策略拦截] Lite 完成需要可区分的 Verifier PASS 证据，且内容不能为高风险。")
        return False
    if profile_id == "standard" and role_upper == "VERIFIER":
        print("[REJECT 策略拦截] Standard 不能使用 Lite Verifier 报告推进。")
        return False

    # A 类 (常规代码开发) 任务各执行角色强行推已完成判断为违规越权 (HOTFIX 豁免)
    if role_upper in ["DEV", "FRONTEND", "REVIEWER", "QA", "ARCHITECT", "VERIFIER"] and type_upper == "A" and transition_key == "进行中 -> 已完成" and not is_hotfix and not lite_complete and not docs_complete:
        print(f"[REJECT 越权拦截] {role_upper} 角色在 A 类 (常规代码开发) 任务中禁止直接推动至 '已完成'！必须先提交审查 (审查中 -> 测试中)！")
        return False

    # A 类角色起点强约束：PM 只建卡/分配，Reviewer/QA 仅消费前序阶段结论。
    # 独立 Reviewer/QA 专项任务仍可使用 B/C/D/F/G 短链，不受此规则影响。
    if type_upper == "A" and transition_key in ["待开始 -> 进行中", "已退回 -> 进行中"]:
        if role_upper in ["PM", "REVIEWER", "QA"]:
            print(
                f"[REJECT A类角色起点越权] {role_upper} 不得在 A 类开发任务执行 "
                f"'{transition_key}'；待开始任务应由 DEV/FRONTEND 领取，退回任务应回到原开发角色。"
            )
            return False

    # A 类 (常规代码开发) 任务 PM 强行推待开始/进行中 -> 已验收 判断为违规越权 (跳过 Review 与 QA)
    if role_upper == "PM" and type_upper == "A" and transition_key in ["待开始 -> 已验收", "进行中 -> 已验收"] and not is_hotfix:
        print(f"[REJECT 越权拦截] PM 角色在 A 类 (常规代码开发) 任务中禁止直接由 '{from_status}' 推动至 '已验收'！必须经过代码审查与测试流程！")
        return False

    if not any(transition_key.startswith(allowed) for allowed in allowed_list):
        print(f"[REJECT 越权拦截] 角色 {role_upper} (任务类型 {type_upper}) 无权推动状态转换: '{transition_key}'")
        return False

    # 2. 原子更新校验：检查 assignee 是否设置
    if not assignee:
        print(f"[REJECT 原子更新拦截] 变更状态至 '{to_status}' 时必须同步指定处理人 (Assignee)！")
        return False

    # 2.1 打回处理人定向核验：审查者/测试者打回时禁止将 Assignee 设为自身
    if to_status == "已退回":
        ROLE_SELF_NAMES = {
            "REVIEWER": ["REVIEWER", "周审查", "REVIEWER_USER"],
            "QA": ["QA", "章测试", "QA_USER"],
            "PM": ["PM", "严经理", "PM_USER"],
            "VERIFIER": ["VERIFIER", "验证"]
        }
        forbidden_names = ROLE_SELF_NAMES.get(role_upper, [role_upper])
        if assignee.strip().upper() in [f.upper() for f in forbidden_names]:
            print(f"[REJECT 打回处理人拦截] 角色 {role_upper} 执行打回操作时，禁止将处理人 (Assignee) 设置为自身 ({assignee})！必须精确退回原开发负责人！")
            return False

    # 2.2 置【已阻塞】必须携带阻断原因备注（约定格式：【阻断】<原因>），为 auto 前置验证提供数据
    if to_status == "已阻塞" and not remarks:
        print("[REJECT 阻断原因缺失] 置为【已阻塞】必须携带 --remarks 写明阻断原因（约定格式：【阻断】<原因>）！")
        return False

    # 2.3 置【已取消】必须携带取消原因备注，且经办人必须收敛至 PM (严经理)
    if to_status == "已取消":
        if not remarks:
            print("[REJECT 取消原因缺失] 置为【已取消】必须携带 --remarks 写明取消原因！")
            return False
        if not any(k in str(assignee).upper() for k in ["PM", "严经理", "经理"]):
            print(f"[REJECT 处理人拦截] 任务置为终态【已取消】时，经办人 (Assignee) 必须收敛至 PM (严经理)，当前为 '{assignee}'！")
            return False

    # 3. 终态结束时间强校验 (E 类用户自执行任务豁免 end_time 强校验)
    if to_status in ["已完成", "已验收", "已取消"] and not end_time:
        if type_upper == "E":
            print(f"[EXEMPT 豁免提示] E 类 (用户自执行/审批) 任务在推动至 '{to_status}' 时物理豁免 end_time 强校验。")
        else:
            print(f"[REJECT 结束时间缺失] 推动至终态 '{to_status}' 前，强制要求写入结束时间 (end_time)！")
            return False

    # 4. 开发人员并发上限核验
    if role_upper in ["DEV", "FRONTEND"] and to_status == "进行中" and active_dev_count >= max_parallel:
        print(f"[REJECT 并发超限] 开发人员处于 '进行中' 任务数目前为 {active_dev_count}，超出并发上限 (≤{max_parallel})！")
        return False

    delegation_suffix = ""
    if delegated_by and str(delegated_by).strip():
        delegation_suffix = f" | 代行声明: {delegated_by} 代行 {role_upper} (理由: {delegation_reason or '未提供'})"
    print(f"[PASS 校验通过] 角色 {role_upper} (任务类型 {type_upper}) 推动 '{transition_key}' 满足所有五层防错门控。{delegation_suffix}")
    return True


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="看板状态流转预检脚本")
    parser.add_argument("--role", required=True, help="操作人角色代码 (如 DEV, REVIEWER, PM)")
    parser.add_argument("--from-status", required=True, help="原状态")
    parser.add_argument("--to-status", required=True, help="目标状态")
    parser.add_argument("--assignee", required=True, help="同步更新的处理人")
    parser.add_argument("--type", default="A", help="任务类型 (A-G)")
    parser.add_argument("--task-name", default="", help="任务名称 (包含 [HOTFIX] 可触发极简通道)")
    parser.add_argument("--end-time", default="", help="结束时间 (终态必填)")
    parser.add_argument("--remarks", default="", help="备注 (打回或补充信息)")
    parser.add_argument("--active-dev-count", type=int, default=1, help="当前开发人员进行中任务数")
    parser.add_argument("--max-parallel", type=int, default=3, help="角色允许的最大并发上限")
    parser.add_argument("--delegated-by", default="", help="提权代行来源角色 (如 PM/USER)")
    parser.add_argument("--delegation-reason", default="", help="提权代行理由")
    parser.add_argument("--policy-file", default="", help="已固化的策略文件，备注不能代替它")
    parser.add_argument("--evidence-root", default="", help="EvidenceStore 目录")
    parser.add_argument("--evidence-id", default="", help="完成时要读取的证据编号")
    parser.add_argument("--candidate-commit", default="", help="当前候选 SHA")
    parser.add_argument("--builder-session", default="", help="Builder 会话，Verifier 不得相同")
    parser.add_argument("--change-root", default="", help="--change-file 的相对根目录")
    parser.add_argument("--change-file", action="append", default=[], help="完成前重扫的相对路径")

    args = parser.parse_args()

    policy = None
    if args.policy_file:
        with open(args.policy_file, "r", encoding="utf-8") as handle:
            policy = json.load(handle)
    changed = []
    for path in (args.change_file or []):
        full = os.path.join(args.change_root, path) if args.change_root and not os.path.isabs(path) else path
        with open(full, "r", encoding="utf-8") as handle:
            changed.append({"path": path.replace("\\", "/"), "content": handle.read()})
    success = validate(
        role=args.role,
        from_status=args.from_status,
        to_status=args.to_status,
        assignee=args.assignee,
        end_time=args.end_time,
        active_dev_count=args.active_dev_count,
        task_type=args.type,
        task_name=args.task_name,
        max_parallel=args.max_parallel,
        remarks=args.remarks,
        delegated_by=args.delegated_by,
        delegation_reason=args.delegation_reason,
        workflow_policy=policy,
        evidence_root=args.evidence_root,
        evidence_id=args.evidence_id,
        candidate_commit=args.candidate_commit,
        builder_session_id=args.builder_session,
        changed_files=changed,
    )

    if not success:
        sys.exit(1)


if __name__ == "__main__":
    if __package__:
        from ..cli_stdio import ensure_utf8_stdio
    else:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from _lib.cli_stdio import ensure_utf8_stdio
    ensure_utf8_stdio()
    main()

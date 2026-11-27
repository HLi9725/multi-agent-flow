# -*- coding: utf-8 -*-
"""Reviewer 与 QA 结构化输出的提取、历史形态归一化与 Schema 校验。"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .qa_protocol_diagnostics import MAX_QA_OUTPUT_CHARS, report_diagnostic
from .runner_schema import (
    QA_JSON_SCHEMA,
    QAStructuredOutput,
    REVIEWER_JSON_SCHEMA,
    ReviewerStructuredOutput,
)


REVIEWER_PROTOCOL_DEFECT_SUFFIXES = (
    "SCHEMA-VIOLATION",
    "IDENTITY-MISMATCH",
    "INVALID-PASS",
    "INVALID-REJECT",
)

QA_PROTOCOL_DEFECT_SUFFIXES = (
    "QA-SCHEMA-VIOLATION",
    "QA-IDENTITY-MISMATCH",
    "QA-INVALID-PASS",
    "QA-INVALID-FAIL",
    "QA-PROTOCOL-SEMANTIC-CONFLICT",
)


# The model owns judgments, not invocation identities or command observations.
# Evidence retains the full internal QA_JSON_SCHEMA; only the managed wire
# contract is smaller. Standalone adapters are unchanged.
QA_MODEL_FIELDS = (
    "decision", "acceptance_coverage", "negative_scenarios",
    "uncovered_risks", "defects", "summary",
)
QA_MODEL_JSON_SCHEMA = {
    "$schema": QA_JSON_SCHEMA["$schema"],
    "title": "ManagedQAAssessment",
    "type": "object",
    "required": list(QA_MODEL_FIELDS),
    "properties": {key: copy.deepcopy(QA_JSON_SCHEMA["properties"][key]) for key in QA_MODEL_FIELDS},
    "additionalProperties": False,
}
QA_MODEL_JSON_SCHEMA["properties"]["summary"]["maxLength"] = 400
for _field in ("acceptance_coverage", "negative_scenarios"):
    QA_MODEL_JSON_SCHEMA["properties"][_field]["items"]["properties"]["evidence"]["maxLength"] = 600


def _unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _has_protocol_defect(defects: Sequence[Mapping[str, Any]], suffixes: Sequence[str]) -> bool:
    """Return true only for host/schema failures that cannot be fixed in business code."""
    return any(
        str(item.get("defect_id", "")).endswith(tuple(suffixes))
        for item in defects
    )


def _extract_embedded_json_object(raw_output: str, required_fields: Sequence[str]) -> Optional[Dict[str, Any]]:
    """Extract one terminal report without mistaking nested objects for reports.

    A managed host may wrap the final object in prose or repeat the same final
    response.  Nested criterion/defect objects are not terminal reports.  Two
    distinct terminal reports are ambiguous and therefore fail closed.
    """
    cleaned = raw_output.strip()
    if not cleaned:
        return None
    if cleaned.startswith("{") and cleaned.endswith("}"):
        try:
            value = json.loads(cleaned, object_pairs_hook=_unique_json_pairs)
            if isinstance(value, dict):
                return value
        except Exception:
            pass

    candidates: List[Dict[str, Any]] = []

    # A stream-json host can emit progress text followed by an unfenced final
    # object. Decode object boundaries, but retain only report-shaped objects;
    # nested coverage/defect objects do not contain a verdict marker.
    decoder = json.JSONDecoder(object_pairs_hook=_unique_json_pairs)
    scan_text = raw_output[-1_000_000:]
    index = 0
    while index < len(scan_text):
        index = scan_text.find("{", index)
        if index < 0:
            break
        try:
            value, end = decoder.raw_decode(scan_text, index)
        except ValueError as exc:
            if str(exc) == "Duplicate JSON key":
                return None
            index += 1
            continue
        except Exception:
            index += 1
            continue
        index = end
        if isinstance(value, dict):
            candidates.append(value)

    expected = set(required_fields)
    report_markers = {
        "decision", "verdict", "status", "acceptance_coverage", "acceptance_criteria",
        "acceptance_matrix", "criteria", "review_request_id", "qa_request_id",
    }
    report_candidates = [
        candidate for candidate in candidates
        if set(candidate) == expected or report_markers.intersection(candidate)
    ]
    unique: Dict[str, Dict[str, Any]] = {}
    for candidate in report_candidates:
        canonical = json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        unique[canonical] = candidate

    return next(iter(unique.values())) if len(unique) == 1 else None


def _normalize_known_qa_legacy_shape(
    data: Mapping[str, Any],
    *,
    task_id: str,
    baseline_commit: str,
    candidate_commit: str,
    session_id: str,
    qa_request_id: str,
    acceptance_criteria_hash: str,
    runner_command_results: Sequence[Mapping[str, Any]] = (),
) -> Optional[Dict[str, Any]]:
    """Normalize bounded, observed Antigravity QA response aliases.

    Antigravity's structured-output layer has emitted two non-canonical but
    semantically complete shapes in production, including ``criteria``. This
    adapter accepts only explicit aliases, never arbitrary prose. Any
    identity supplied by the host is retained so the normal mismatch guard can
    reject tampering; omitted identities are filled from the trusted Runner
    invocation context.
    """
    allowed = set(QA_JSON_SCHEMA["required"]) | {
        "verdict", "status", "acceptance_criteria", "acceptance_matrix", "criteria", "commands",
    }
    if set(data) - allowed:
        return None
    decisions = [data[key].upper() for key in ("decision", "verdict", "status")
                 if key in data and isinstance(data[key], str)]
    if not decisions or len(set(decisions)) != 1:
        return None
    decision = decisions[0]
    if decision not in ("PASS", "FAIL"):
        return None

    coverage_keys = [key for key in (
        "acceptance_coverage", "acceptance_criteria", "acceptance_matrix", "criteria"
    ) if key in data]
    if not coverage_keys:
        return None
    if "commands" in data and "test_commands" in data and data["commands"] != data["test_commands"]:
        return None
    raw_test_commands = data.get("test_commands", data.get("commands", []))
    if not isinstance(raw_test_commands, list):
        return None
    if not isinstance(data.get("summary"), str):
        return None

    normalized_coverages: List[List[Dict[str, Any]]] = []
    for key in coverage_keys:
        raw_coverage = data.get(key)
        if not isinstance(raw_coverage, list):
            return None
        normalized: List[Dict[str, Any]] = []
        for item in raw_coverage:
            if not isinstance(item, Mapping):
                return None
            for aliases in (("criterion_id", "id"), ("status", "decision"), ("evidence", "proof")):
                values = [item[key] for key in aliases if key in item]
                if any(not isinstance(value, str) for value in values) or len(set(values)) > 1:
                    return None
            if set(item) - {"criterion_id", "id", "status", "decision", "evidence", "proof", "text"}:
                return None
            normalized.append({
                "criterion_id": str(item.get("criterion_id") or item.get("id") or ""),
                "status": str(item.get("status") or item.get("decision") or "").upper(),
                "evidence": str(item.get("evidence") or item.get("proof") or ""),
            })
        normalized_coverages.append(normalized)
    coverage = normalized_coverages[0]
    if any(item != coverage for item in normalized_coverages[1:]):
        return None

    trusted_commands = {
        str(item.get("command") or ""): item for item in runner_command_results
        if isinstance(item, Mapping) and str(item.get("command") or "")
    }
    reported_commands: List[Dict[str, Any]] = []
    for item in raw_test_commands:
        if not isinstance(item, Mapping):
            return None
        exit_code = item.get("exit_code")
        if type(exit_code) is not int:
            return None
        command = str(item.get("command") or "")
        trusted = trusted_commands.get(command, {})
        if trusted and "output_hash" in item and item["output_hash"] != trusted.get("output_hash"):
            return None
        reported_commands.append({
            "command": command,
            "exit_code": exit_code,
            "summary": str(
                item.get("summary")
                or trusted.get("summary")
                or f"Runner observed exit code {trusted.get('exit_code', exit_code)}"
            ),
        })
    if trusted_commands:
        reported_by_command = {item["command"]: item for item in reported_commands}
        if len(reported_by_command) != len(reported_commands):
            return None
        if reported_commands and set(reported_by_command) != set(trusted_commands):
            return None
        for command, item in reported_by_command.items():
            if item["exit_code"] != trusted_commands[command].get("exit_code"):
                return None
        command_reports = [{
            "command": command,
            "exit_code": trusted.get("exit_code"),
            "summary": str(trusted.get("summary") or f"Runner observed exit code {trusted.get('exit_code')}"),
        } for command, trusted in trusted_commands.items()]
    else:
        command_reports = reported_commands

    negative_scenarios: List[Dict[str, Any]] = []
    raw_negative_scenarios = data.get("negative_scenarios", [])
    if not isinstance(raw_negative_scenarios, list):
        return None
    for item in raw_negative_scenarios:
        if isinstance(item, str):
            # A scenario name is not proof that the scenario executed or
            # passed. Require an explicit status and evidence instead of
            # manufacturing semantic PASS evidence from prose.
            return None
        elif isinstance(item, Mapping):
            allowed_negative = {"name", "scenario", "status", "verdict", "evidence", "observed_behavior", "criterion_id", "target"}
            if set(item) - allowed_negative:
                return None
            for aliases in (("name", "scenario"), ("status", "verdict"), ("evidence", "observed_behavior")):
                values = [item[key] for key in aliases if key in item]
                if any(not isinstance(value, str) for value in values) or len(set(values)) > 1:
                    return None
            status = str(item.get("status") or item.get("verdict") or "").upper()
            evidence = str(item.get("evidence") or item.get("observed_behavior") or "")
            if status not in ("PASS", "FAIL") or not evidence.strip():
                return None
            negative_scenarios.append({
                "name": str(item.get("name") or item.get("scenario") or ""),
                "status": status,
                "evidence": evidence,
            })
        else:
            return None

    raw_defects = data.get("defects", [])
    if not isinstance(raw_defects, list) or any(not isinstance(item, Mapping) for item in raw_defects):
        return None
    defects = [dict(item) for item in raw_defects]
    if decision == "FAIL" and not defects:
        for item in coverage:
            if item["status"] == "FAIL":
                criterion = re.sub(r"[^A-Za-z0-9_-]+", "-", item["criterion_id"]).strip("-") or "CRITERION"
                defects.append({
                    "defect_id": f"DEF-{task_id}-QA-{criterion}",
                    "severity": "P1",
                    "description": item["evidence"],
                })
        for index, item in enumerate(negative_scenarios, start=1):
            if item["status"] == "FAIL":
                defects.append({
                    "defect_id": f"DEF-{task_id}-QA-NEGATIVE-{index}",
                    "severity": "P1",
                    "description": f"{item['name']}: {item['evidence']}",
                })
        if not defects:
            risks = [str(item) for item in data.get("uncovered_risks", []) if str(item).strip()]
            defects.extend({
                "defect_id": f"DEF-{task_id}-QA-RISK-{index}",
                "severity": "P2",
                "description": risk,
            } for index, risk in enumerate(risks, start=1))
        if not defects:
            defects.append({
                "defect_id": f"DEF-{task_id}-QA-SEMANTIC-FAIL",
                "severity": "P1",
                "description": str(data.get("summary") or "QA returned FAIL."),
            })

    raw_risks = data.get("uncovered_risks", [])
    if not isinstance(raw_risks, list) or any(not isinstance(item, str) for item in raw_risks):
        return None

    return {
        "task_id": data.get("task_id", task_id),
        "baseline_commit": data.get("baseline_commit", baseline_commit),
        "candidate_commit": data.get("candidate_commit", candidate_commit),
        "session_id": data.get("session_id", session_id),
        "qa_request_id": data.get("qa_request_id", qa_request_id),
        "acceptance_criteria_hash": data.get("acceptance_criteria_hash", acceptance_criteria_hash),
        "decision": decision,
        "acceptance_coverage": coverage,
        "test_commands": command_reports,
        "negative_scenarios": negative_scenarios,
        "uncovered_risks": [str(item) for item in raw_risks],
        "defects": defects,
        "summary": str(data.get("summary") or ""),
    }


def _qa_semantic_fingerprint(raw_output: str) -> Optional[str]:
    """Fingerprint model-owned QA semantics across protocol-only retries."""
    data = _extract_embedded_json_object(raw_output, QA_JSON_SCHEMA["required"])
    if not isinstance(data, Mapping):
        return None
    decision = str(data.get("decision") or data.get("verdict") or data.get("status") or "").upper()
    if decision not in ("PASS", "FAIL"):
        return None
    coverage = None
    for key in ("acceptance_coverage", "acceptance_criteria", "acceptance_matrix", "criteria"):
        if key in data:
            coverage = data.get(key)
            break
    coverage_semantics = []
    if isinstance(coverage, list):
        for item in coverage:
            if isinstance(item, Mapping):
                coverage_semantics.append({
                    "criterion_id": item.get("criterion_id") or item.get("id"),
                    "status": str(item.get("status") or item.get("decision") or "").upper(),
                    "evidence": item.get("evidence") or item.get("proof"),
                })
    negative_semantics = []
    for item in data.get("negative_scenarios", []) if isinstance(data.get("negative_scenarios", []), list) else []:
        if isinstance(item, Mapping):
            negative_semantics.append({
                "name": item.get("name") or item.get("scenario"),
                "status": str(item.get("status") or item.get("verdict") or "").upper(),
                "evidence": item.get("evidence") or item.get("observed_behavior"),
            })
        elif isinstance(item, str):
            negative_semantics.append({"name": item, "status": ""})
    defect_semantics = []
    for item in data.get("defects", []) if isinstance(data.get("defects", []), list) else []:
        if isinstance(item, Mapping):
            defect_semantics.append({
                "defect_id": item.get("defect_id"),
                "severity": item.get("severity"),
                "description": item.get("description"),
            })
    semantic = {
        "decision": decision,
        "coverage": coverage_semantics,
        "negative_scenarios": negative_semantics,
        "uncovered_risks": data.get("uncovered_risks"),
        "defects": defect_semantics,
    }
    for key in ("coverage", "negative_scenarios", "defects", "uncovered_risks"):
        if isinstance(semantic[key], list):
            semantic[key] = sorted(semantic[key], key=lambda item: json.dumps(item, sort_keys=True))
    return hashlib.sha256(
        json.dumps(semantic, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _validate_reviewer_schema_builtin(data: Any) -> Tuple[bool, Optional[str]]:
    """纯内置严格 JSON Schema 验证器（零外部依赖，DEF-T0061-1）"""
    if not isinstance(data, dict):
        return False, "Root must be a JSON object"
    required_fields = [
        "task_id",
        "baseline_commit",
        "candidate_commit",
        "session_id",
        "review_request_id",
        "decision",
        "defects",
        "summary",
    ]
    for field in required_fields:
        if field not in data:
            return False, f"Missing required field '{field}'"

    if not isinstance(data["task_id"], str) or not data["task_id"].strip():
        return False, "task_id must be a non-empty string"
    if not isinstance(data["baseline_commit"], str) or not re.match(r"^[0-9a-f]{40}$", data["baseline_commit"]):
        return False, "baseline_commit must be a 40-hex character SHA"
    if not isinstance(data["candidate_commit"], str) or not re.match(r"^[0-9a-f]{40}$", data["candidate_commit"]):
        return False, "candidate_commit must be a 40-hex character SHA"
    if not isinstance(data["session_id"], str) or not data["session_id"].strip():
        return False, "session_id must be a non-empty string"
    if not isinstance(data["review_request_id"], str) or not data["review_request_id"].strip():
        return False, "review_request_id must be a non-empty string"
    if data["decision"] not in ("PASS", "REJECT"):
        return False, f"decision must be 'PASS' or 'REJECT', got '{data['decision']}'"
    if not isinstance(data["defects"], (list, tuple)):
        return False, "defects must be an array"
    for d in data["defects"]:
        if not isinstance(d, dict):
            return False, "defects items must be objects"
        if not d.get("defect_id") or not d.get("severity") or not d.get("description"):
            return False, "defect item missing defect_id, severity, or description"
        if d.get("severity") not in ("P0", "P1", "P2", "P3"):
            return False, f"defect severity must be P0, P1, P2, or P3, got '{d.get('severity')}'"
    if not isinstance(data["summary"], str):
        return False, "summary must be a string"
    if set(data) != set(required_fields):
        return False, "Reviewer output contains unknown additional properties"
    return True, None


def _validate_qa_schema_builtin(data: Any) -> Tuple[bool, Optional[str]]:
    """Strictly validate QA identity, coverage, negative cases, and command evidence."""
    if not isinstance(data, dict):
        return False, "Root must be a JSON object"
    required_fields = list(QA_JSON_SCHEMA["required"])
    actual_fields = set(data)
    if actual_fields != set(required_fields):
        missing = sorted(set(required_fields) - actual_fields)
        unknown = sorted(actual_fields - set(required_fields))
        return False, f"QA output fields mismatch; missing={missing}, unknown={unknown}"

    non_empty_strings = (
        "task_id",
        "baseline_commit",
        "candidate_commit",
        "session_id",
        "qa_request_id",
        "acceptance_criteria_hash",
        "summary",
    )
    for field_name in non_empty_strings:
        if not isinstance(data[field_name], str) or not data[field_name].strip():
            return False, f"{field_name} must be a non-empty string"
    if not re.fullmatch(r"[0-9a-f]{40}", data["baseline_commit"]):
        return False, "baseline_commit must be a 40-hex character SHA"
    if not re.fullmatch(r"[0-9a-f]{40}", data["candidate_commit"]):
        return False, "candidate_commit must be a 40-hex character SHA"
    if not re.fullmatch(r"[0-9a-f]{64}", data["acceptance_criteria_hash"]):
        return False, "acceptance_criteria_hash must be a 64-hex character SHA"
    if data["decision"] not in ("PASS", "FAIL"):
        return False, "decision must be 'PASS' or 'FAIL'"

    item_contracts = {
        "acceptance_coverage": ({"criterion_id", "status", "evidence"}, "criterion_id"),
        "test_commands": ({"command", "exit_code", "summary"}, "command"),
        "negative_scenarios": ({"name", "status", "evidence"}, "name"),
    }
    for collection_name, (allowed_fields, identity_field) in item_contracts.items():
        value = data[collection_name]
        if not isinstance(value, list):
            return False, f"{collection_name} must be an array"
        for item in value:
            if not isinstance(item, dict) or set(item) != allowed_fields:
                return False, f"{collection_name} items must contain only {sorted(allowed_fields)}"
            if not isinstance(item[identity_field], str) or not item[identity_field].strip():
                return False, f"{collection_name}.{identity_field} must be a non-empty string"
            if collection_name == "test_commands":
                if not isinstance(item["exit_code"], int) or isinstance(item["exit_code"], bool):
                    return False, "test_commands.exit_code must be an integer"
                if not isinstance(item["summary"], str) or not item["summary"].strip():
                    return False, "test_commands.summary must be a non-empty string"
            else:
                if item["status"] not in ("PASS", "FAIL"):
                    return False, f"{collection_name}.status must be PASS or FAIL"
                if not isinstance(item["evidence"], str) or not item["evidence"].strip():
                    return False, f"{collection_name}.evidence must be a non-empty string"

    if not isinstance(data["uncovered_risks"], list) or any(
        not isinstance(item, str) or not item.strip() for item in data["uncovered_risks"]
    ):
        return False, "uncovered_risks must be an array of non-empty strings"
    if not isinstance(data["defects"], list):
        return False, "defects must be an array"
    for defect in data["defects"]:
        if not isinstance(defect, dict):
            return False, "defects items must be objects"
        if not defect.get("defect_id") or not defect.get("severity") or not defect.get("description"):
            return False, "defect item missing defect_id, severity, or description"
        if defect["severity"] not in ("P0", "P1", "P2", "P3"):
            return False, "defect severity must be P0, P1, P2, or P3"
    return True, None


def _parse_reviewer_structured_json(
    raw_output: str,
    task_id: str,
    baseline_commit: str,
    candidate_commit: str,
    session_id: str,
    invocation_id: str,
    review_request_id: str,
) -> ReviewerStructuredOutput:
    """严格解析 Reviewer 结构化 JSON 返回值并强制核验 Schema 与身份绑定（DEF-T0061-1）"""
    json_obj = _extract_embedded_json_object(raw_output, REVIEWER_JSON_SCHEMA["required"])

    if json_obj is None:
        return ReviewerStructuredOutput(
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            host_invocation_id=invocation_id,
            review_request_id=review_request_id,
            decision="REJECT",
            defects=(
                {
                    "defect_id": f"DEF-{task_id}-SCHEMA-VIOLATION",
                    "severity": "P1",
                    "description": f"Reviewer did not return valid JSON according to schema: {raw_output[:200]}",
                },
            ),
            summary="Reviewer response violated structured JSON schema.",
        )

    valid, err_msg = _validate_reviewer_schema_builtin(json_obj)
    if not valid:
        return ReviewerStructuredOutput(
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            host_invocation_id=invocation_id,
            review_request_id=review_request_id,
            decision="REJECT",
            defects=(
                {
                    "defect_id": f"DEF-{task_id}-SCHEMA-VIOLATION",
                    "severity": "P1",
                    "description": f"Reviewer JSON failed schema validation: {err_msg}",
                },
            ),
            summary="Reviewer response violated structured JSON schema.",
        )

    mismatches = []
    if json_obj.get("task_id") != task_id:
        mismatches.append(f"task_id mismatch: expected '{task_id}', got '{json_obj.get('task_id')}'")
    if json_obj.get("baseline_commit") != baseline_commit:
        mismatches.append(f"baseline_commit mismatch: expected '{baseline_commit}', got '{json_obj.get('baseline_commit')}'")
    if json_obj.get("candidate_commit") != candidate_commit:
        mismatches.append(f"candidate_commit mismatch: expected '{candidate_commit}', got '{json_obj.get('candidate_commit')}'")
    if json_obj.get("session_id") != session_id:
        mismatches.append(f"session_id mismatch: expected '{session_id}', got '{json_obj.get('session_id')}'")
    if json_obj.get("review_request_id") != review_request_id:
        mismatches.append(
            "review_request_id mismatch: "
            f"expected '{review_request_id}', got '{json_obj.get('review_request_id')}'"
        )

    if mismatches:
        return ReviewerStructuredOutput(
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            host_invocation_id=invocation_id,
            review_request_id=review_request_id,
            decision="REJECT",
            defects=(
                {
                    "defect_id": f"DEF-{task_id}-IDENTITY-MISMATCH",
                    "severity": "P1",
                    "description": "; ".join(mismatches),
                },
            ),
            summary="Identity binding mismatch in reviewer structured output",
        )

    decision = json_obj["decision"]
    raw_defects = json_obj.get("defects", [])
    if decision == "PASS" and raw_defects:
        return ReviewerStructuredOutput(
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            host_invocation_id=invocation_id,
            review_request_id=review_request_id,
            decision="REJECT",
            defects=(
                {
                    "defect_id": f"DEF-{task_id}-INVALID-PASS",
                    "severity": "P1",
                    "description": "Reviewer returned decision 'PASS' but provided non-empty defects list.",
                },
            ),
            summary="Reviewer returned contradictory PASS decision with non-empty defects list.",
        )

    if decision == "REJECT" and not raw_defects:
        return ReviewerStructuredOutput(
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            host_invocation_id=invocation_id,
            review_request_id=review_request_id,
            decision="REJECT",
            defects=(
                {
                    "defect_id": f"DEF-{task_id}-INVALID-REJECT",
                    "severity": "P1",
                    "description": (
                        "Reviewer returned decision 'REJECT' with an empty defects list."
                    ),
                },
            ),
            summary="Reviewer protocol error: REJECT requires at least one structured defect.",
        )

    return ReviewerStructuredOutput(
        task_id=task_id,
        baseline_commit=baseline_commit,
        candidate_commit=candidate_commit,
        session_id=session_id,
        host_invocation_id=invocation_id,
        review_request_id=review_request_id,
        decision=decision,
        defects=tuple(raw_defects),
        summary=json_obj.get("summary", ""),
    )

def _parse_qa_structured_json(
    raw_output: str,
    task_id: str,
    baseline_commit: str,
    candidate_commit: str,
    session_id: str,
    invocation_id: str,
    qa_request_id: str,
    acceptance_criteria_hash: str,
    expected_criterion_ids: Sequence[str],
    expected_test_commands: Sequence[str],
    expected_command_results: Sequence[Mapping[str, Any]] = (),
) -> QAStructuredOutput:
    """Parse QA output and fail closed on identity, coverage, or adversarial-test gaps."""

    def failed(defect_suffix: str, description: str) -> QAStructuredOutput:
        return QAStructuredOutput(
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            host_invocation_id=invocation_id,
            qa_request_id=qa_request_id,
            acceptance_criteria_hash=acceptance_criteria_hash,
            decision="FAIL",
            uncovered_risks=(description,),
            defects=({
                "defect_id": f"DEF-{task_id}-{defect_suffix}",
                "severity": "P1",
                "description": description,
            },),
            summary=description,
        )

    if len(raw_output) > MAX_QA_OUTPUT_CHARS:
        return failed("QA-SCHEMA-VIOLATION", report_diagnostic(raw_output)["detail"])
    json_obj = _extract_embedded_json_object(raw_output, QA_JSON_SCHEMA["required"])
    diagnostic = report_diagnostic(raw_output, json_obj)
    if isinstance(json_obj, Mapping):
        normalized_legacy = _normalize_known_qa_legacy_shape(
            json_obj,
            task_id=task_id,
            baseline_commit=baseline_commit,
            candidate_commit=candidate_commit,
            session_id=session_id,
            qa_request_id=qa_request_id,
            acceptance_criteria_hash=acceptance_criteria_hash,
            runner_command_results=expected_command_results,
        )
        json_obj = normalized_legacy
    if json_obj is None:
        return failed("QA-SCHEMA-VIOLATION", f"{diagnostic['kind']}: {diagnostic['detail']}")

    valid, error = _validate_qa_schema_builtin(json_obj)
    if not valid:
        return failed("QA-SCHEMA-VIOLATION", f"QA JSON failed schema validation: {error}; {diagnostic['detail']}")

    expected_identity = {
        "task_id": task_id,
        "baseline_commit": baseline_commit,
        "candidate_commit": candidate_commit,
        "session_id": session_id,
        "qa_request_id": qa_request_id,
        "acceptance_criteria_hash": acceptance_criteria_hash,
    }
    mismatches = [
        f"{name} mismatch: expected '{expected}', got '{json_obj.get(name)}'"
        for name, expected in expected_identity.items()
        if json_obj.get(name) != expected
    ]
    if mismatches:
        return failed("QA-IDENTITY-MISMATCH", "; ".join(mismatches))

    decision = json_obj["decision"]
    defects = tuple(json_obj["defects"])
    uncovered_risks = tuple(json_obj["uncovered_risks"])
    coverage = tuple(json_obj["acceptance_coverage"])
    command_reports = tuple(json_obj["test_commands"])
    negative_scenarios = tuple(json_obj["negative_scenarios"])

    if decision == "PASS":
        expected_ids = tuple(expected_criterion_ids)
        actual_ids = tuple(item["criterion_id"] for item in coverage)
        if len(actual_ids) != len(set(actual_ids)) or set(actual_ids) != set(expected_ids):
            return failed(
                "QA-COVERAGE-GAP",
                f"QA acceptance coverage must match every criterion exactly once; expected={list(expected_ids)}, actual={list(actual_ids)}",
            )
        if any(item["status"] != "PASS" for item in coverage):
            return failed("QA-COVERAGE-FAIL", "QA cannot PASS while an acceptance criterion is not PASS.")

        reported_commands = tuple(item["command"] for item in command_reports)
        reports_by_command = {item["command"]: item for item in command_reports}
        missing_commands = [command for command in expected_test_commands if command not in reports_by_command]
        unexpected_commands = [command for command in reported_commands if command not in expected_test_commands]
        duplicate_commands = len(reported_commands) != len(set(reported_commands))
        failed_commands = [
            command for command in expected_test_commands
            if command in reports_by_command and reports_by_command[command]["exit_code"] != 0
        ]
        no_test_commands = [
            str(item.get("command")) for item in expected_command_results
            if item.get("no_tests_detected")
        ]
        if no_test_commands:
            return failed(
                "QA-NO-TESTS",
                "Required test commands executed zero tests and must be repaired: "
                + ", ".join(no_test_commands),
            )
        if missing_commands or unexpected_commands or duplicate_commands or failed_commands:
            return failed(
                "QA-COMMAND-GAP",
                "QA command evidence must match every required command exactly once; "
                f"missing={missing_commands}, unexpected={unexpected_commands}, "
                f"duplicates={duplicate_commands}, failed={failed_commands}",
            )
        if not negative_scenarios:
            return failed("QA-NEGATIVE-GAP", "QA PASS requires at least one independently verified negative scenario.")
        if any(item["status"] != "PASS" for item in negative_scenarios):
            return failed("QA-NEGATIVE-FAIL", "QA cannot PASS while a negative scenario is not PASS.")
        if uncovered_risks:
            return failed("QA-UNCOVERED-RISK", "QA cannot PASS with uncovered risks: " + "; ".join(uncovered_risks))
        if defects:
            return failed("QA-INVALID-PASS", "QA returned PASS with non-empty defects.")
    elif not defects:
        return failed("QA-INVALID-FAIL", "QA returned FAIL without structured defects.")

    return QAStructuredOutput(
        task_id=task_id,
        baseline_commit=baseline_commit,
        candidate_commit=candidate_commit,
        session_id=session_id,
        host_invocation_id=invocation_id,
        qa_request_id=qa_request_id,
        acceptance_criteria_hash=acceptance_criteria_hash,
        decision=decision,
        acceptance_coverage=coverage,
        test_commands=command_reports,
        negative_scenarios=negative_scenarios,
        uncovered_risks=uncovered_risks,
        defects=defects,
        summary=json_obj["summary"],
    )

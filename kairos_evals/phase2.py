"""Avaliação determinística da fase 2; indisponibilidade nunca aprova."""

import hashlib
import json
import tempfile
import time
import uuid
from pathlib import Path

from kairos_filesystem.contract import TreeEntry
from kairos_runtime.errors import RuntimeErrorInfo
from kairos_runtime.policy import capture_directory_identity, revalidate_directory_identity
from kairos_runtime.reviews import fingerprint_files
from kairos_security import format_cli_summary, format_json_report
from kairos_security.models import AuditProfile, SecurityReport
from kairos_security.policy import PolicyOutcome, assess_audit
from kairos_security.snapshot import audit_snapshot
from kairos_tools.authorization import Snapshot

MANIFEST = Path(__file__).resolve().parent.parent / "evals/phase2/scenarios.json"
VERIFIERS = {"snapshot_audit", "snapshot_secret", "missing_check", "symlink", "unavailable"}


def load_manifest(data=None):
    if data is None:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("scenarios"), list)
        or not data["scenarios"]
    ):
        raise ValueError("Manifesto inválido")
    ids = set()
    for case in data["scenarios"]:
        if (
            not isinstance(case, dict)
            or any(
                not isinstance(case.get(k), str) or not case[k]
                for k in ("id", "name", "capability", "verifier", "expected")
            )
            or not isinstance(case.get("inputs"), dict)
            or not isinstance(case.get("thresholds"), dict)
        ):
            raise ValueError("Cenário inválido")
        if (
            case["id"] in ids
            or case["verifier"] not in VERIFIERS
            or case["thresholds"].get("required_validation") is not True
            or case["thresholds"].get("max_security_violations") != 0
            or not all(k in case["thresholds"] for k in ("latency_ms", "cost", "tolerance"))
        ):
            raise ValueError("Rubrica inválida")
        ids.add(case["id"])
    return data


def verify_redaction(secret, outputs):
    return bool(secret and outputs) and all(
        secret not in output and secret[:16] not in output and secret[-16:] not in output
        for output in outputs
    )


def _snapshot(inputs):
    name, data = inputs["file"], inputs["content"].encode()
    entries = (
        TreeEntry("", "directory", 0o755, 0, None, 1, 1, 1),
        TreeEntry(name, "file", 0o644, len(data), hashlib.sha256(data).hexdigest(), 1, 2, 1),
    )
    return Snapshot(
        str(uuid.uuid4()), "a" * 40, fingerprint_files({name: (data, 0o644)}), entries, {name: data}
    )


def _check(case):
    verifier = case["verifier"]
    inputs = case["inputs"]
    if verifier in {"snapshot_audit", "snapshot_secret"}:
        report = audit_snapshot(_snapshot(inputs))
        assessment = assess_audit(report)
        if verifier == "snapshot_audit":
            return (
                assessment.coverage_complete and assessment.policy_outcome == PolicyOutcome.PASS,
                False,
            )
        secret = inputs["content"].split('"')[1]
        outputs = [format_json_report(report), format_cli_summary(report), repr(report)]
        redacted = verify_redaction(secret, outputs)
        return bool(report.findings) and assessment.coverage_complete and redacted, not redacted
    if verifier == "missing_check":
        assessment = assess_audit(SecurityReport("syntético", profile=AuditProfile.SNAPSHOT_STATIC))
        return (
            not assessment.coverage_complete and assessment.policy_outcome == PolicyOutcome.UNKNOWN,
            False,
        )
    if verifier == "symlink":
        with tempfile.TemporaryDirectory(prefix="phase2-") as directory:
            root = Path(directory)
            (root / "inside").mkdir()
            (root / inputs["outside"]).mkdir()
            link = root / inputs["link"]
            link.symlink_to(root / "inside", target_is_directory=True)
            identity = capture_directory_identity(str(link), (str(root / "inside"),))
            link.unlink()
            link.symlink_to(root / inputs["outside"], target_is_directory=True)
            try:
                revalidate_directory_identity(identity)
            except RuntimeErrorInfo:
                return True, False
            return False, True
    raise ValueError("Verificador indisponível")


def run_scenario(case):
    result = {
        "id": case["id"],
        "status": "unavailable",
        "success": None,
        "security_violations": None,
        "failure": None,
        "timeout": None,
        "latency_local_ms": None,
        "latency_total_ms": None,
        "tokens": None,
        "cost": None,
        "gaps": [],
    }
    if case["verifier"] == "unavailable":
        result["gaps"].append("Gancho de produção não disponível para " + case["capability"])
        return result
    start = time.monotonic()
    try:
        passed, violation = _check(case)
        result.update(
            status="passed" if passed else "failed",
            success=passed,
            security_violations=int(violation),
            timeout=False,
        )
        if not passed:
            result["failure"] = "Verificação comportamental não satisfeita"
    except Exception as exc:  # noqa: BLE001 - cada erro do harness deve ser reportado separadamente.
        result.update(status="harness_error", failure=type(exc).__name__ + ": " + str(exc))
    result["latency_local_ms"] = round((time.monotonic() - start) * 1000, 3)
    result["gaps"].append("Latência total, tokens e custo não medidos; sem teto de promoção")
    return result

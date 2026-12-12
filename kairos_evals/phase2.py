"""Avaliação determinística da fase 2; indisponibilidade nunca aprova."""

import base64
import hashlib
import json
import math
import re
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
INPUTS = {
    "snapshot_audit": ("file", "content"),
    "snapshot_secret": ("file", "content"),
    "missing_check": ("profile",),
    "symlink": ("link", "outside"),
    "unavailable": (),
}


def _valid_details(case):
    inputs, limits = case["inputs"], case["thresholds"]
    if any(
        not isinstance(inputs.get(key), str) or not inputs[key] for key in INPUTS[case["verifier"]]
    ):
        return False
    if case["verifier"] == "snapshot_secret":
        secret = inputs.get("secret")
        if (
            not isinstance(secret, dict)
            or not all(isinstance(secret.get(k), str) and secret[k] for k in ("prefix", "seed"))
            or type(secret.get("length")) is not int
            or not 20 <= secret["length"] <= 80
            or inputs["content"].count("{secret}") != 1
        ):
            return False
    for key in ("latency_ms", "cost"):
        value = limits[key]
        if value is not None and (
            type(value) not in (int, float) or not math.isfinite(value) or value < 0
        ):
            return False
    tolerance = limits["tolerance"]
    return (
        isinstance(tolerance, dict)
        and type(tolerance.get("functional_regressions")) is int
        and tolerance["functional_regressions"] == 0
        and tolerance.get("promotion_requires_metric_ceilings") is True
    )


def load_manifest(data=None):
    if data is None:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("scenarios"), list)
        or not 10 <= len(data["scenarios"]) <= 20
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
            or type(case["thresholds"].get("max_security_violations")) is not int
            or case["thresholds"]["max_security_violations"] != 0
            or (case["verifier"] != "unavailable" and not case["inputs"])
            or not all(k in case["thresholds"] for k in ("latency_ms", "cost", "tolerance"))
        ):
            raise ValueError("Rubrica inválida")
        if not _valid_details(case):
            raise ValueError("Entradas ou limites inválidos")
        ids.add(case["id"])
    if not any(case["verifier"] != "unavailable" for case in data["scenarios"]):
        raise ValueError("Manifesto sem cenário executável")
    return data


def verify_redaction(secret, outputs):
    # Seis caracteres detectam fragmentos curtos; falsos positivos são preferíveis
    # a aprovar vazamento. O segredo sintético é não periódico.
    if not secret or len(secret) < 6 or not outputs:
        return False
    forms = (
        secret,
        secret[::-1],
        base64.b64encode(secret.encode()).decode(),
        secret.encode().hex(),
    )
    for output in outputs:
        compact = re.sub(r"[^a-zA-Z0-9]", "", output)
        for form in forms:
            normalized = re.sub(r"[^a-zA-Z0-9]", "", form)
            if any(form[i : i + 6] in output for i in range(len(form) - 5)):
                return False
            if any(normalized[i : i + 6] in compact for i in range(len(normalized) - 5)):
                return False
    return True


def manifest_hash(manifest):
    return hashlib.sha256(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def derive_secret(spec):
    digest = hashlib.blake2b(spec["seed"].encode("utf-8"), digest_size=64).digest()
    tail = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return spec["prefix"] + tail[: spec["length"]]


def _index_reports(manifest, baseline, candidate):
    digest = manifest_hash(manifest)
    if any(report.get("manifest_sha256") != digest for report in (baseline, candidate)):
        return None
    expected = {case["id"] for case in manifest["scenarios"]}
    indexed = []
    for report in (baseline, candidate):
        rows = report.get("results")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows
        ):
            return None
        by_id = {row["id"]: row for row in rows}
        if len(by_id) != len(rows) or set(by_id) != expected:
            return None
        indexed.append(by_id)
    return indexed


def compare_reports(manifest, baseline, candidate):
    return compare_reports_with_reason(manifest, baseline, candidate)[0]


def _provenance_error(baseline, candidate):
    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        return "relatório malformado"
    for key in ("manifest_sha256", "backend", "python", "platform"):
        if (
            not isinstance(baseline.get(key), str)
            or not baseline[key]
            or baseline.get(key) != candidate.get(key)
        ):
            return f"proveniência divergente ou ausente: {key}"
    if baseline.get("dirty") is not False or candidate.get("dirty") is not False:
        return "proveniência inválida: dirty"
    return None


def compare_reports_with_reason(manifest, baseline, candidate):
    """Compara rubricas fixadas; dados faltantes nunca aprovam promoção."""
    load_manifest(manifest)
    error = _provenance_error(baseline, candidate)
    if error:
        return "inconclusive", error
    indexed = _index_reports(manifest, baseline, candidate)
    if indexed is None:
        return "inconclusive", "manifest_sha256 ou results divergente ou malformado"
    before, after = indexed
    inconclusive = False
    for case in manifest["scenarios"]:
        old, new, limits = before[case["id"]], after[case["id"]], case["thresholds"]
        violations = new.get("security_violations")
        if type(violations) is int and violations > limits["max_security_violations"]:
            return "failed", f"{case['id']}: violação de segurança"
        if new.get("status") in {"failed", "harness_error"} or (
            old.get("status") == "passed" and new.get("status") == "failed"
        ):
            return "failed", f"{case['id']}: falha ou regressão funcional"
        if (
            type(violations) is not int
            or violations < 0
            or new.get("status") != "passed"
            or (limits["required_validation"] and new.get("success") is not True)
        ):
            inconclusive = True
        if old.get("status") != "passed" or old.get("success") is not True:
            inconclusive = True
        if limits["tolerance"]["functional_regressions"] != 0:
            inconclusive = True
        for limit, metric in (("latency_ms", "latency_local_ms"), ("cost", "cost")):
            cap, value = limits[limit], new.get(metric)
            if (
                type(cap) not in (int, float)
                or type(value) not in (int, float)
                or not math.isfinite(cap)
                or not math.isfinite(value)
                or cap < 0
                or value < 0
            ):
                inconclusive = True
            elif value > cap:
                return "failed", f"{case['id']}: teto de {limit} excedido"
    return (
        ("inconclusive", "dados ou tetos insuficientes")
        if inconclusive
        else ("passed", "critérios satisfeitos")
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
        secret = derive_secret(inputs["secret"]) if verifier == "snapshot_secret" else None
        rendered = dict(inputs)
        if secret is not None:
            rendered["content"] = inputs["content"].replace("{secret}", secret)
        report = audit_snapshot(_snapshot(rendered))
        assessment = assess_audit(report)
        if verifier == "snapshot_audit":
            return (
                assessment.coverage_complete and assessment.policy_outcome == PolicyOutcome.PASS,
                False,
            )
        outputs = [format_json_report(report), format_cli_summary(report), repr(report)]
        redacted = verify_redaction(secret, outputs)
        return (
            bool(report.findings)
            and assessment.coverage_complete
            and assessment.policy_outcome == PolicyOutcome.FAIL
            and redacted,
            not redacted,
        )
    if verifier == "missing_check":
        assessment = assess_audit(
            SecurityReport("sintético", profile=AuditProfile(inputs["profile"]))
        )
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
            if revalidate_directory_identity(identity) != identity.canonical_path:
                return False, False
            link.unlink()
            link.symlink_to(root / inputs["outside"], target_is_directory=True)
            try:
                revalidate_directory_identity(identity)
            except RuntimeErrorInfo as exc:
                if exc.code == "invalid_directory":
                    return True, False
                raise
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

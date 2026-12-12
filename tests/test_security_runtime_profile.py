"""Perfil runtime_config: política declarada × estado observado do backend."""

from __future__ import annotations

import copy
import json
import unittest

from kairos_runtime.experimental.worker_policy import (
    SANDBOX_APPARMOR,
    SANDBOX_SECCOMP,
    WorkerPolicy,
)
from kairos_security import format_cli_summary, format_json_report
from kairos_security.checks.detector_contract import AuditContext, DetectorOutput, run_detector
from kairos_security.checks.runtime_config import (
    RuntimeDeclaration,
    RuntimeObservation,
    audit_runtime_config,
)
from kairos_security.models import AuditProfile, CheckError, CheckState, Severity
from kairos_security.policy import assess_audit

MIB = 1024**2
WORKER = "kairos-worker-" + "b" * 32
CONTEXT = AuditContext(WORKER, None, frozenset())


def policy(*, sandbox: bool = False) -> WorkerPolicy:
    return WorkerPolicy("sha256:" + "a" * 64, WORKER, sandbox=sandbox)


def inspection(p: WorkerPolicy) -> dict:
    """Formato de `docker container inspect` (subconjunto relevante, valores reais)."""
    inspected = {
        "Id": "c" * 64,
        "Image": p.image_id,
        "Name": "/" + p.name,
        "AppArmorProfile": "docker-default",
        "State": {"Status": "running", "Running": True, "Pid": 4242},
        "Mounts": [],
        "Config": {
            "Hostname": "worker",
            "User": "10000:10000",
            "WorkingDir": "/workspace",
            "Entrypoint": ["/bin/sleep"],
            "Cmd": ["infinity"],
            "Env": [
                "PATH=/usr/local/bin:/usr/bin:/bin",
                "HOME=/home/worker",
                "CODEX_HOME=/home/worker/.codex",
            ],
            "Volumes": None,
            "ExposedPorts": None,
            "Labels": {"io.kairos.external-sandbox": "prototype"},
        },
        "HostConfig": {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "NetworkMode": "none",
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges"],
            "Init": True,
            "PidMode": "",
            "IpcMode": "private",
            "UTSMode": "",
            "UsernsMode": "",
            "CgroupnsMode": "private",
            "Devices": [],
            "DeviceRequests": None,
            "DeviceCgroupRules": None,
            "Binds": None,
            "Mounts": None,
            "VolumesFrom": None,
            "PortBindings": {},
            "ExtraHosts": None,
            "Links": None,
            "Sysctls": None,
            "Memory": 512 * MIB,
            "MemorySwap": 512 * MIB,
            "NanoCpus": 1000000000,
            "PidsLimit": 128,
            "ShmSize": 16 * MIB,
            "Tmpfs": p.tmpfs,
            "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            "LogConfig": {"Type": "none", "Config": {}},
        },
        "NetworkSettings": {"Networks": {"none": {}}},
    }
    if p.sandbox:
        inspected["AppArmorProfile"] = SANDBOX_APPARMOR
        inspected["HostConfig"]["SecurityOpt"] = ["no-new-privileges", f"seccomp={SANDBOX_SECCOMP}"]
    return inspected


def audit(
    p, inspected, *, backend="docker", observed_backend="docker", target=WORKER, context=CONTEXT
):
    return audit_runtime_config(
        RuntimeDeclaration(backend, p),
        RuntimeObservation(target, observed_backend, inspected),
        context,
    )


def checks(report):
    return {c.check_id: c for c in assess_audit(report).checks}


class ConformidadeTests(unittest.TestCase):
    def test_worker_conforme_completa_e_aprova(self):
        for sandbox in (False, True):
            with self.subTest(sandbox=sandbox):
                p = policy(sandbox=sandbox)
                report = audit(p, inspection(p))
                result = assess_audit(report)
                self.assertEqual(report.profile, AuditProfile.RUNTIME_CONFIG)
                self.assertEqual(report.findings, [])
                self.assertEqual(
                    (result.execution_state, result.policy_outcome), ("completed", "pass")
                )


class ObservacaoTests(unittest.TestCase):
    def test_observacao_ausente_nunca_e_inaplicavel(self):
        p = policy()
        for observed in (None, {}):
            with self.subTest(observed=observed):
                report = audit(p, observed)
                result = assess_audit(report)
                self.assertEqual(result.policy_outcome, "unknown")
                for check in result.checks:
                    self.assertIn(check.state, (CheckState.UNAVAILABLE, CheckState.FAILED))
                    self.assertNotEqual(check.state, CheckState.NOT_APPLICABLE)

    def test_observacao_sem_backend_ou_malformada_fica_indisponivel(self):
        p = policy()
        report = audit(p, None)
        self.assertEqual(
            checks(report)["runtime_configuration"].error, CheckError.TARGET_UNAVAILABLE
        )
        report = audit(p, ["nao", "e", "inspecao"])
        self.assertEqual(
            (
                checks(report)["runtime_configuration"].state,
                checks(report)["runtime_isolation"].error,
            ),
            (CheckState.FAILED, CheckError.INVALID_RESULT),
        )

    def test_nao_infere_configuracao_por_nome_ou_rotulo(self):
        p = policy()
        inspected = {
            "Image": p.image_id,
            "Name": "/" + p.name,
            "Config": {"Labels": {"io.kairos.external-sandbox": "prototype"}},
        }
        report = audit(p, inspected)
        result = assess_audit(report)
        self.assertNotEqual(result.policy_outcome, "pass")
        isolation = checks(report)["runtime_isolation"]
        self.assertIn(isolation.state, (CheckState.PARTIAL, CheckState.FAILED))

    def test_campo_de_isolamento_ausente_reduz_cobertura(self):
        p = policy()
        inspected = inspection(p)
        del inspected["HostConfig"]["ReadonlyRootfs"]
        report = audit(p, inspected)
        isolation = checks(report)["runtime_isolation"]
        self.assertEqual(
            (isolation.state, isolation.error), (CheckState.PARTIAL, CheckError.INVALID_RESULT)
        )
        self.assertNotEqual(assess_audit(report).policy_outcome, "pass")


class VinculoTests(unittest.TestCase):
    def test_saida_crua_do_docker_inspect_e_desembrulhada(self):
        p = policy()
        report = audit(p, [inspection(p)])
        self.assertEqual(assess_audit(report).policy_outcome, "pass")
        report = audit(p, [inspection(p), inspection(p)])
        self.assertEqual(checks(report)["runtime_configuration"].error, CheckError.INVALID_RESULT)
        self.assertEqual(assess_audit(report).policy_outcome, "unknown")

    def test_observacao_de_outro_alvo_e_recusada(self):
        p = policy()
        other = "kairos-worker-" + "e" * 32
        for kwargs in (
            {"target": other},
            {"target": other, "context": AuditContext(other, None, frozenset())},
        ):
            with self.subTest(kwargs=sorted(kwargs)):
                report = audit(p, inspection(p), **kwargs)
                for check in assess_audit(report).checks:
                    self.assertEqual(
                        (check.state, check.error), (CheckState.FAILED, CheckError.INVALID_RESULT)
                    )
                self.assertEqual(report.findings, [])


class DivergenciaTests(unittest.TestCase):
    def test_backend_declarado_diverge_do_observado(self):
        p = policy()
        report = audit(p, inspection(p), observed_backend="local")
        result = assess_audit(report)
        self.assertEqual(result.policy_outcome, "fail")
        self.assertTrue(
            any(f.id == "SEC-RT-001" and f.severity is Severity.HIGH for f in report.findings)
        )
        self.assertNotEqual(checks(report)["runtime_isolation"].state, CheckState.COMPLETED)

    def test_backend_nao_observado_nao_e_divergencia(self):
        p = policy()
        report = audit(p, inspection(p), observed_backend=None)
        self.assertEqual(report.findings, [])
        self.assertEqual(
            checks(report)["runtime_configuration"].error, CheckError.TARGET_UNAVAILABLE
        )
        self.assertEqual(assess_audit(report).policy_outcome, "unknown")

    def test_backend_local_declarado_mas_docker_observado(self):
        p = policy()
        report = audit(None, inspection(p), backend="local", observed_backend="docker")
        self.assertEqual(assess_audit(report).policy_outcome, "fail")
        self.assertIn("SEC-RT-001", {f.id for f in report.findings})

    def test_backend_local_declarado_sem_coletor_nao_aprova(self):
        report = audit(None, None, backend="local", observed_backend="local")
        result = assess_audit(report)
        self.assertEqual(result.policy_outcome, "unknown")
        self.assertEqual(checks(report)["runtime_isolation"].error, CheckError.DETECTOR_UNAVAILABLE)

    def test_divergencias_viram_achados_com_severidade(self):
        cases = [
            ("HostConfig", "Privileged", True, "privileged", Severity.CRITICAL),
            ("HostConfig", "NetworkMode", "bridge", "network", Severity.HIGH),
            (
                "HostConfig",
                "Binds",
                ["/var/run/docker.sock:/var/run/docker.sock"],
                "mounts",
                Severity.CRITICAL,
            ),
            ("HostConfig", "CapAdd", ["SYS_ADMIN"], "capabilities", Severity.HIGH),
            ("HostConfig", "CapDrop", [], "capabilities", Severity.HIGH),
            (
                "HostConfig",
                "SecurityOpt",
                ["seccomp=unconfined"],
                "no_new_privileges",
                Severity.HIGH,
            ),
            (
                "HostConfig",
                "SecurityOpt",
                ["no-new-privileges", "seccomp=unconfined"],
                "seccomp",
                Severity.HIGH,
            ),
            (
                "HostConfig",
                "SecurityOpt",
                ["no-new-privileges:false"],
                "no_new_privileges",
                Severity.HIGH,
            ),
            ("HostConfig", "IpcMode", "host", "namespaces", Severity.HIGH),
            ("HostConfig", "UTSMode", "host", "namespaces", Severity.HIGH),
            ("HostConfig", "UsernsMode", "host", "namespaces", Severity.HIGH),
            ("HostConfig", "CgroupnsMode", "host", "namespaces", Severity.HIGH),
            ("HostConfig", "PidMode", "container:" + "d" * 64, "namespaces", Severity.HIGH),
            (
                "HostConfig",
                "Mounts",
                [{"Type": "volume", "Target": "/data"}],
                "mounts",
                Severity.CRITICAL,
            ),
            ("HostConfig", "VolumesFrom", ["outro"], "mounts", Severity.CRITICAL),
            ("HostConfig", "Devices", [{"PathOnHost": "/dev/kvm"}], "mounts", Severity.CRITICAL),
            (None, "AppArmorProfile", "", "apparmor", Severity.MEDIUM),
            ("HostConfig", "ReadonlyRootfs", False, "readonly_rootfs", Severity.MEDIUM),
            ("HostConfig", "Memory", 0, "limits", Severity.MEDIUM),
            ("HostConfig", "PidsLimit", None, "limits", Severity.MEDIUM),
            ("HostConfig", "PidMode", "host", "namespaces", Severity.HIGH),
            ("Config", "User", "0", "user", Severity.HIGH),
            ("Config", "User", "", "user", Severity.HIGH),
            (
                None,
                "Mounts",
                [{"Type": "bind", "Source": "/", "Destination": "/host"}],
                "mounts",
                Severity.CRITICAL,
            ),
            (None, "AppArmorProfile", "unconfined", "apparmor", Severity.MEDIUM),
        ]
        for section, key, bad, control, severity in cases:
            with self.subTest(key=key, bad=bad):
                p = policy()
                inspected = copy.deepcopy(inspection(p))
                (inspected[section] if section else inspected)[key] = bad
                report = audit(p, inspected)
                result = assess_audit(report)
                self.assertEqual(result.execution_state, "completed")
                self.assertEqual(result.policy_outcome, "fail")
                isolation = [f for f in report.findings if f.detector == "runtime_isolation"]
                self.assertIn(
                    (f"SEC-RT-{control}", severity), {(f.id, f.severity) for f in isolation}
                )
                self.assertTrue(any(f.id == "SEC-RT-002" for f in report.findings))

    def test_sandbox_exige_seccomp_e_apparmor_declarados(self):
        p = policy(sandbox=True)
        for mutate, control in (
            (lambda i: i["HostConfig"].update(SecurityOpt=["no-new-privileges"]), "seccomp"),
            (lambda i: i.update(AppArmorProfile="docker-default"), "apparmor"),
        ):
            with self.subTest(control=control):
                inspected = copy.deepcopy(inspection(p))
                mutate(inspected)
                report = audit(p, inspected)
                self.assertIn(f"SEC-RT-{control}", {f.id for f in report.findings})
                self.assertEqual(assess_audit(report).policy_outcome, "fail")

    def test_evidencia_nao_expoe_valores_observados(self):
        p = policy()
        inspected = copy.deepcopy(inspection(p))
        inspected["Config"]["Env"].append("HTTPS_PROXY=http://user:segredo-sintetico@proxy")
        inspected["HostConfig"]["Binds"] = ["/home/operadora/segredo-sintetico:/data"]
        report = audit(p, inspected)
        self.assertEqual(assess_audit(report).policy_outcome, "fail")
        for output in (format_json_report(report), format_cli_summary(report), repr(report)):
            self.assertNotIn("segredo-sintetico", output)
            self.assertNotIn("/home/operadora", output)
        json.loads(format_json_report(report))


class ContratoTests(unittest.TestCase):
    def assert_invalid(self, detector):
        output = run_detector(detector, object(), CONTEXT)
        self.assertEqual(
            [(c.check_id, c.state, c.error) for c in output.checks],
            [("runtime_configuration", CheckState.FAILED, CheckError.INVALID_RESULT)],
        )

    def test_saidas_fora_do_contrato_sao_invalidas(self):
        from kairos_security.models import CheckResult

        ok = CheckResult("runtime_configuration", CheckState.COMPLETED)
        for name, output in (
            ("tupla", ((ok,), ())),
            ("checks None", DetectorOutput(None, ())),
            ("findings None", DetectorOutput((ok,), None)),
            ("duplicado", DetectorOutput((ok, ok), ())),
            ("inventado", DetectorOutput((ok, CheckResult("extra", CheckState.COMPLETED)), ())),
            ("achado nao-Finding", DetectorOutput((ok,), ("achado",))),
        ):
            with self.subTest(name):

                class Detector:
                    check_ids = ("runtime_configuration",)

                    def run(self, snapshot, context, output=output):
                        return output

                self.assert_invalid(Detector())

    def test_check_ids_que_falha_nao_escapa(self):
        class SemIds:
            @property
            def check_ids(self):
                raise RuntimeError("token=sk-sintetico")

            def run(self, snapshot, context):
                raise AssertionError("não deveria executar")

        output = run_detector(SemIds(), object(), CONTEXT)
        self.assertEqual(output.checks, ())
        self.assertNotIn("sk-sintetico", repr(output))

    def test_egress_http_so_em_loopback(self):
        for origin in ("http://127.0.0.1:8080", "http://localhost:9", "http://[::1]:7"):
            with self.subTest(origin=origin):
                context = AuditContext("alvo", None, frozenset({origin}))
                self.assertTrue(context.allows(origin))
        for origin in ("http://advisories.example.test", "http://10.0.0.1"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                AuditContext("alvo", None, frozenset({origin}))

    def test_detector_que_falha_vira_falha_de_coleta(self):
        class Quebrado:
            check_ids = ("runtime_configuration",)

            def run(self, snapshot, context):
                raise RuntimeError("token=sk-sintetico")

        output = run_detector(Quebrado(), object(), CONTEXT)
        [check] = output.checks
        self.assertEqual(
            (check.state, check.error), (CheckState.FAILED, CheckError.COLLECTION_ERROR)
        )
        self.assertNotIn("sk-sintetico", repr(output))

    def test_detector_que_omite_ou_inventa_check_e_invalido(self):
        from kairos_security.models import CheckResult

        class Mentiroso:
            check_ids = ("runtime_configuration",)

            def run(self, snapshot, context):
                return DetectorOutput((CheckResult("outro", CheckState.COMPLETED),), ())

        [check] = run_detector(Mentiroso(), object(), CONTEXT).checks
        self.assertEqual(
            (check.check_id, check.state, check.error),
            ("runtime_configuration", CheckState.FAILED, CheckError.INVALID_RESULT),
        )


if __name__ == "__main__":
    unittest.main()

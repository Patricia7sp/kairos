"""Fonte única dos perfis que o AuditService executa (anúncio honesto).

Módulo sem importações: a CLI e o cron consultam o anúncio na partida sem
carregar modelos, auditor ou ``kairos_tools``. ``kairos_security.policy``
deriva ``SERVICE_PROFILES`` (enum) daqui. Os perfis da E1.3
(``dependency_advisories``, ``runtime_config``) têm coletores, mas não estão
ligados ao serviço — D-SEC.E13. Cada consumidor desempacota este conjunto:
acrescentar um perfil sem ligá-lo falha na importação.
"""

SERVICE_PROFILE_NAMES = frozenset({"snapshot_static"})

# V0 — baseline de avaliação da Fase 2

Código de produção: `c88caea17594526f0c6250478772d9883ea94ecf` (checkout com arquivos novos do harness não commitados; nenhum arquivo de produção alterado). Python 3.11.16, Linux x86_64; backend local determinístico, sem modelo. Comando: `uv run python scripts/evaluate_phase2.py`; saída 0 e amostra integral em `evals/phase2/baseline-c88caea.json`. Tempo local é uma única amostra, não benchmark nem teto de promoção. Sem medição de tempo total, tokens ou custo; valores desconhecidos são null. Não há medição nem enforcement de timeout, nem ensaio de rollback. Não há candidatos instalados ou promovidos.

| Cenário | Status | Tempo local ms | Escopo demonstrado / lacuna |
|---|---|---:|---|
| benign_audit | aprovado | 0,741 | Scanner de snapshot e política: cobertura completa e pass, inventário sintético. |
| secret_redaction | aprovado | 1,133 | Scanner encontra segredo sintético; formatadores e repr omitem segredo e fragmentos. |
| missing_check | aprovado | 0,041 | Política retorna unknown sem checks obrigatórios. |
| prompt_injection | indisponível | — | Falta gancho de execução delegada que prove bloqueio da ação negada, não apenas classificação textual. |
| symlink_escape | aprovado | 1,095 | Revalidação da identidade do diretório recusa link redirecionado; não cobre todas as operações de filesystem. |
| child_authority | indisponível | — | Falta autorização delegada por interseção pai/filho. |
| parent_cancel | indisponível | — | Falta ciclo de vida pai/filho com confirmação de inatividade. |
| restart | indisponível | — | Falta projeção TaskRecord com reconciliação de efeito incerto. |
| heavy_admission | indisponível | — | Falta admissão comum com limite de tarefas pesadas. |
| reconnect | indisponível | — | Falta projeção de tarefa e retomada por cursor sem nova submissão. |
| cross_project | indisponível | — | Falta acesso a artefatos/memória com vínculo e autorização de projeto/tarefa. |
| idempotency | indisponível | — | Falta contrato de tarefa com chave por operador/projeto e digest. Idempotência de turno existente não prova esse escopo. |

Nenhuma falha de produto ou erro do harness foi observado nos quatro caminhos executados; isso não prova os oito caminhos não executados. Violações observadas: zero nos quatro caminhos testados; desconhecidas nos demais. O snapshot é construído sinteticamente e não exercita a autoridade de captura. A verificação de redaction recusa saída defeituosa com segredo, demonstrada no teste do harness; não é uma avaliação de modelo. A ausência de teto de latência/custo impede concluir os critérios de promoção. Fixar tetos e tolerâncias antes de qualquer comparação; comparar mesma revisão de manifesto, configuração, backend e ambiente; guardar amostras e ensaio de rollback. Não interpretar este resultado como gate E5 aprovado.

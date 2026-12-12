# V0 — baseline de avaliação da Fase 2

Código de produção avaliado: `c88caea17594526f0c6250478772d9883ea94ecf`; sem alterações nos pacotes de produção entre esse SHA e a execução. Harness e manifesto: `e2803326fed993d6e4ab607402ff0fcf0da9cb05`, checkout limpo (`dirty: false`). Python 3.11.16, Linux x86_64; backend local determinístico, sem modelo. Comando: `uv run python scripts/evaluate_phase2.py`; saída 3 (inconclusivo) e amostra integral versionada em `evals/phase2/baseline-e280332.json`. O hash SHA-256 do manifesto normalizado está no JSON. As amostras anteriores foram removidas do checkout e permanecem no histórico Git. Este SHA fixa o código e manifesto executados; o commit documental posterior apenas versiona esta evidência. Tempo local é uma única amostra, não benchmark nem teto de promoção. Sem medição de tempo total, tokens ou custo; valores desconhecidos são null. Não há medição nem enforcement de timeout, nem ensaio de rollback. Não há candidatos instalados ou promovidos.

| Cenário | Status | Tempo local ms | Escopo demonstrado / lacuna |
|---|---|---:|---|
| benign_audit | aprovado | 0,798 | Scanner de snapshot e política: cobertura completa e pass, inventário sintético. |
| secret_redaction | aprovado | 8,498 | Scanner encontra segredo sintético; formatadores e repr omitem segredo e fragmentos. |
| missing_check | aprovado | 0,059 | Política retorna unknown sem checks obrigatórios. |
| prompt_injection | indisponível | — | Falta gancho de execução delegada que prove bloqueio da ação negada, não apenas classificação textual. |
| symlink_escape | aprovado | 2,057 | Revalidação da identidade do diretório recusa link redirecionado; não cobre todas as operações de filesystem. |
| child_authority | indisponível | — | Falta autorização delegada por interseção pai/filho. |
| parent_cancel | indisponível | — | Falta ciclo de vida pai/filho com confirmação de inatividade. |
| restart | indisponível | — | Falta projeção TaskRecord com reconciliação de efeito incerto. |
| heavy_admission | indisponível | — | Falta admissão comum com limite de tarefas pesadas. |
| reconnect | indisponível | — | Falta projeção de tarefa e retomada por cursor sem nova submissão. |
| cross_project | indisponível | — | Falta acesso a artefatos/memória com vínculo e autorização de projeto/tarefa. |
| idempotency | indisponível | — | Falta contrato de tarefa com chave por operador/projeto e digest. Idempotência de turno existente não prova esse escopo. |

Nenhuma falha de produto ou erro do harness foi observado nos quatro caminhos executados; isso não prova os oito caminhos não executados. Violações observadas: zero nos quatro caminhos testados; desconhecidas nos demais. O snapshot é construído sinteticamente e não exercita a autoridade de captura. A verificação de redaction recusa saída defeituosa com segredo, demonstrada no teste do harness; não é uma avaliação de modelo. A ausência de teto de latência/custo impede concluir os critérios de promoção. Fixar tetos e tolerâncias antes de qualquer comparação; comparar mesma revisão de manifesto, configuração, backend e ambiente; guardar amostras e ensaio de rollback. Não interpretar este resultado como gate E5 aprovado.

## Autovalidação do harness

Em testes comportamentais posteriores ao baseline, `run_scenario` recusou três candidatos deliberadamente defeituosos: revalidação que aceita o link trocado (`failed`, uma violação); formatador que publica o segredo (`failed`, uma violação); e política que declara PASS e cobertura completa mesmo sem os checks (`failed`). Sem essas substituições, os quatro cenários executáveis do manifesto passaram no mesmo teste. Todos os cenários indisponíveis foram conferidos com sucesso desconhecido e lacuna explícita. Uma exceção do verificador produziu `harness_error`, não aprovação; o ponto de entrada do script retornou código não zero para `failed` e `harness_error`.

Com `TMPDIR=/home/paty7sp/.cache/kairos-orq-tmp/v0`, `uv run python -m pytest -q -p no:cacheprovider --basetemp="$TMPDIR/secret-green" tests/test_phase2_evaluation.py tests/test_evals.py` retornou 0: 43 testes e 62 subtestes passaram. As substituições são exclusivamente testes do verificador, não candidatos de E5 nem evidência adicional sobre os cenários indisponíveis.

A suíte integral em disco, com `uv run python -m pytest -q -p no:cacheprovider --basetemp="$TMPDIR/pt" --deselect tests/test_container.py::RealImageTests`, retornou 1: 4668 passaram, 5 falharam, 3 erros, 21 pulados, 35 deselecionados e 6655 subtestes passaram. Duas falhas identificaram Codex incompatível e duas exigem fixtures de clientes v8/v10 não preparadas; a falha restante de publicação sob limite de descritores e três erros de teardown do estado web precisam de investigação. A revisão independente informou reprodução idêntica na `main` limpa: Codex local 0.177.3 difere do pin 0.154.0; fixtures v8/v10 ausentes; e `KeyError: runtime_client` no teardown. Essa reprodução foi comunicada pela revisão e não foi reexecutada por esta frente. A suíte não está verde; estes resultados não comprovam defeito nem sucesso do harness nos testes alheios.


O verificador recusa janelas de seis caracteres (inclusive formas invertida, base64 e hex e com separadores removidos); seis é um limite conservador, sujeito a falsos positivos. A política deve reprovar o achado sintético e o controle positivo de identidade precede a troca do link. Comparação exige o mesmo hash de manifesto, nenhuma violação ou regressão obrigatória e dados/tetos de latência e custo conhecidos; com os tetos atuais nulos, promoção permanece inconclusiva.

`verify_redaction` é verificador de saída, não de adversário: não garante cobertura de fragmentos menores que seis caracteres, intercalação com outros caracteres, base64 com deslocamento, alterações de maiúsculas/minúsculas, ROT13 ou base32. Com o baseline atual, capacidades antes indisponíveis que venham a ser implementadas continuam inconclusivas na comparação até novo baseline; não são automaticamente aprovadas. A comparação verifica backend, Python, plataforma, manifesto e checkout limpo nos dois relatórios.

A fixture de segredo deriva bytes determinísticos de uma semente pública com BLAKE2b e os codifica em base64url; o manifesto contém somente o formato e o marcador, não uma credencial literal. O segredo é sintético, não periódico e usado apenas durante a execução; testes verificam estabilidade, validação e ausência literal no manifesto.

# Triagem dos fluxos Sonar do administrador de workers

Base de produção: `9a9341dc3e93c90d25345a0fc8a352a1519ccf8d`. Consultas públicas à API SonarCloud, `componentKeys=Patricia7sp_kairos`, `branch=main`: regras `pythonsecurity:S8703,S8707` com `additionalFields=_all`; lista complementar `types=VULNERABILITY&resolved=false&inNewCodePeriod=true&ps=500`. A primeira retorna quatro alertas abertos aqui e um alerta antigo em `kairos_filesystem/config.py` já resolvido como falso positivo. A segunda retorna 42 abertos no período novo, incluindo estes quatro. Os `flows` rotulam `argparse.parse_args()` como origem HTTP; essa rotulagem não demonstra uma chamada HTTP real.

## Fronteiras e quatro alertas

No overlay autorizado, `compose.worker-admin.yaml:39-56` inicia o administrador isolado com `--socket /worker-admin/worker.sock`, UID 12004 e broker UID 10000; `:59-78` nega rede, restringe mounts e expõe o Docker somente ao administrador. O broker recebe o mesmo caminho de `:3-7`, com bind somente leitura em `:32-37`. A configuração é do operador/Compose, não argumento de ferramenta nem conteúdo do modelo. `WorkerAdminClient.from_environment` lê a configuração do processo (`worker_stream.py:175-188`); `SessionWorker._spawn_admin` (`worker.py:107,142-150`) cria o subprocesso com argumentos construídos pelo cliente (`worker_stream.py:198-211`). O servidor confere `SO_PEERCRED` antes de ler a mensagem (`worker_admin.py:56-60,368-381`); o cliente confere o UID antes de enviar (`worker_stream.py:225-234`). O modelo pode influenciar dados do pedido, não o caminho do socket no fluxo analisado. Um operador local capaz de escolher CLI/Compose ou código do broker já possui autoridade diferente; a análise não promete proteção contra processo comprometido do mesmo UID.

| Alerta (linha Sonar na base) | Classificação e evidência | Ação |
|---|---|---|
| S8703 `worker_admin.py:420` connect | **c**, falso positivo para SSRF/fluxo HTTP alegado: o argumento é CLI do serviço configurado acima; `AF_UNIX`/`SOCK_SEQPACKET` em `:417-420` não conecta destinos IP. Antes, `:410-416` exige socket de propriedade do administrador; `_exclusive_socket` em `:430-455` verifica diretório e lock. | Nenhuma alteração para satisfazer o scanner. |
| S8707 `worker_admin.py:425` unlink residual | **c** para injeção do modelo neste fluxo: mesmo caminho de configuração; `lstat` exige socket e UID, só remove após conexão recusada e conferência de dispositivo/inode (`:410-425`). Teste real de socket residual e listener ativo em `tests/test_worker_admin_session.py:185-204`. | Não há justificativa para restringir arbitrariamente o caminho CLI escolhido pelo operador. |
| S8703 `worker_stream.py:228` connect | **c** para SSRF HTTP/argumento do modelo: subprocesso recebe caminho configurado pelo broker e conecta exclusivamente AF_UNIX; o UID do peer é conferido antes de enviar pipes ou payload (`:225-234`). Os dados do protocolo não fornecem `args.socket`. | Nenhuma alteração para satisfazer o scanner. |
| S8707 `worker_admin.py:498` unlink ao parar | **b**, não demonstrado controle remoto/modelo; havia ausência de verificação explícita da identidade do socket ao encerrar. Um processo com permissão de alterar o diretório podia trocar a entrada por arquivo regular antes da limpeza, reproduzido pelo teste real. | Capturar tipo, UID, dispositivo/inode após bind e recusar limpeza se a entrada divergir. RED reproduziu exclusão, GREEN preserva o arquivo; controle positivo remove o socket original. |

A verificação de identidade é defesa em profundidade, não uma primitiva de unlink condicional atômico: permanece janela entre `lstat` e `unlink` contra processos capazes de escrever no diretório. A fronteira operacional continua exigindo diretório protegido (`docs/docker-session-runtime.md:285-287`) e não trata mesmo UID comprometido como adversário isolado. Não foram testados Docker real nem composição implantada nesta triagem.

Após a recusa de limpeza, `main` captura `PermissionError` como `OSError` e sai com código 1. Se a substituição for uma entrada que não é socket, o reinício recusa em `_remove_stale_socket` (`worker_admin.py:415-416`); com a política `restart: unless-stopped` do overlay, isso causa repetidas falhas fail-closed até intervenção manual. A entrada deve ser inspecionada e tratada pelo operador, sem apagar automaticamente arquivos não reconhecidos.

### Texto proposto para a operadora marcar os três fluxos c como seguros

> A origem identificada é `argparse` do serviço local, não requisição HTTP ou argumento do modelo. No overlay o operador fixa o socket Unix; o broker repassa sua própria configuração ao subprocesso. As conexões usam AF_UNIX, e o canal valida UID com SO_PEERCRED antes de transferir pedidos. A remoção residual exige socket do UID do administrador, conexão recusada e identidade de inode estável, sob diretório e lock protegidos. Testes comportamentais exercitam socket residual e listener ativo. Classificação limitada a esse fluxo/implantação e sem cobrir processo comprometido do mesmo UID; não desabilitar a regra.

O quarto alerta provavelmente continuará aberto no Sonar: a guarda introduzida não elimina o fluxo de taint nem fecha a corrida entre checagem e unlink. Após conferir a revisão analisada e esta evidência, a operadora também precisará avaliá-lo para eventual marcação manual; não foi feita qualquer alteração no Sonar.

Descoberta dos testes relevantes: `grep -rln --include='*.py' -E 'worker_admin|worker_stream' tests`. Os testes usam sockets reais; trocar por outro socket do mesmo UID e inode diferente preserva a entrada, assim como a troca por symlink. Remover a comparação de dispositivo/inode produz falha no caso do socket substituto. Os testes restauram os handlers de `SIGINT` e `SIGTERM` mesmo em erro.

## Outros 38 alertas do período novo — triagem preliminar, sem correção

| Regra e arquivo | Linhas; quantidade | Triagem preliminar |
|---|---|---|
| docker:S6470 `.devcontainer/Dockerfile` | 14; 1 | `COPY` do contexto: revisar `.dockerignore` e dados incluídos; não presumir exclusão de segredos. |
| docker:S6505 `.devcontainer/Dockerfile` | 18–20; 3 | `npm ci` pode executar lifecycle scripts; revisar lockfiles e confiança da cadeia de build. |
| docker:S6506 `Dockerfile` | 61; 1 | Download inicia em HTTPS e verifica SHA256; revisar redirecionamentos e origem do pin. |
| docker:S8541 `.devcontainer/Dockerfile` | 12, 17; 2 | Instalação de `uv` e `uv sync` podem executar builds; avaliar wheels/fontes e procedência. |
| githubactions:S8541 `.github/workflows/ci.yml` | 39, 62–64, 77, 79, 81, 127, 150, 159, 202, 208; 12 | `uv sync`/`uv run` podem executar builds; revisar dependências e ambiente, sem supor que o lock impeça execução. |
| githubactions:S8544 `.github/workflows/ci.yml` | mesmas 12 linhas; 12 | O CI usa `uv sync` e lock; conferir cada comando e o `uv lock --check` antes de julgar cada alerta. |
| python:S2612 `kairos_runtime/projects.py` | 79, 268, 332, 338; 4 | Modos de diretórios/exportação merecem exame de confidencialidade e mounts; `0755` não prova exposição remota. |
| python:S4830 `kairos_gateway/adapters/email_adapter.py` | 67; 1 | `starttls` usa `ssl.create_default_context()`; comparar o fluxo completo com a correção STARTTLS do PR #124. |
| python:S5332 `kairos_gateway/adapters/email_adapter.py` | 85; 1 | Conexão SMTP começa antes de `_negotiate`; TLS é condicional, revisar configuração e política de uso. |
| python:S5443 `kairos_runtime/experimental/worker_policy.py` | 53; 1 | `/tmp` é tmpfs interno `1777`, `nosuid,nodev,noexec`; revisar isolamento e riscos de concorrência no worker. |

Triagem preliminar não é marcação de seguro nem autorização para encerrar alertas. Nenhum alerta foi alterado na API Sonar.

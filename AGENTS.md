# Kairos — guia para agentes de IA e desenvolvedores

Kairos é a **reimplementação** do Hermes a partir das especificações geradas pelo
Reversa (não é fork). As specs ficam em `../hermes-agent/_reversa_sdd/`; as
**divergências deliberadas** em relação ao legado estão em `docs/decisoes.md`.

Antes de mudar qualquer coisa: a origem fica nas referências de spec
(`source_ref`, `unit=`, `enforced_at`) — a rastreabilidade pertence a elas, não
a comentários novos.

## Princípios

- **Sem efeito real é pior que ausência.** Uma ferramenta/comando que "reporta
  sucesso" sem fazer nada é um bug proposital; recusar barulhento (exit 77/69)
  é melhor que fingir. A mesma regra vale para testes que passam sem executar o
  caminho que afirmam cobrir.
- **Fail closed.** Fronteiras de segurança do runtime (Docker, sandbox, aprovação)
  atestam o estado observado e recusam na divergência — nunca "aceitam apesar de".
- **Gate de merge = CI verde.** Não existe branch protection; a disciplina é
  manual e obrigatória: a suíte inteira local + os jobs de verificação do CI
  verdes antes do merge (quando aplicar, incluir *deselect*s/opt-ins). O job
  `deploy` é pós-merge — roda só na `main` (ver `docs/ci-cd-komodo.md`).
- **Comportamento real, não snapshot.** Testes afirmam contratos/invariantes
  (como dois dados devem se relacionar), nunca congelam valores atuais (listas
  de modelos, contagens, versões de config).
- **O core é um cinto estreito.** Ferramentas/modelos novos pagam footprint em
  cada request. A regra do legado se mantém: preferir estender código → comando
  CLI + skill → ferramenta gated por `check_fn` → plugin/MCP → ferramenta nova
  (último recurso).

## Ambiente

- `uv` + **Python 3.11** fixado (`.python-version`). O Python do sistema pode
  ser outro; não dependa do interpretador global.
- Bootstrap pelo lock, igual ao CI:
  ```bash
  uv sync --python 3.11 --extra dev
  ```
  `uv pip install -e ".[dev]"` **ignora o `uv.lock`** e resolve as versões mais
  novas permitidas pelo `pyproject.toml`. Já produziu uma venv com pytest
  9.2.0 contra o 9.1.1 do lock, e o resultado foram erros de teardown que o CI
  não tem. Teste sempre com as versões do lock.

## Testes

A suíte é escrita em `unittest` da biblioteca padrão (`tests/`).

```bash
uv run pytest -q                          # caminho normal
.venv/bin/python -m unittest discover -s tests   # sem dependência nenhuma
```

- Worktree nova não traz as fixtures dos clientes antigos de skills: rode
  `bash scripts/prepare-skill-v8-client.sh` e `bash scripts/prepare-skill-v10-client.sh`
  (o `scripts/ci.sh` já faz isso). Sem elas, os testes de downgrade falham.
- Os testes do binário real do Codex exigem a versão fixada
  (`EXPECTED_CODEX_VERSION`) no PATH. Com outra versão, eles **pulam e dizem
  qual encontraram**. Use o binário fixado só no subprocesso, por exemplo
  `PATH=<dir-do-codex-fixado>:$PATH uv run pytest ...`.
- `/tmp` pode ser um tmpfs pequeno. Para suítes completas em paralelo, aponte
  `TMPDIR` e `--basetemp` para o disco.
- `runtime_live` é marcador e **não rola** por padrão (`addopts = "-m 'not
  runtime_live'"`): exige credenciais reais. Não dê sinais de vida a esse caminho
  sem elas.
- `RealImageTests` (em `tests/test_container.py`) exigem a imagem **`kairos:test`**
  construída e são pulados na ausência dela — e deselecionados no job unitário do
  CI (ficam no job `image`).
- Regras de teste que valem o dobro aqui:
  - **Nunca ler o código-fonte em teste.** Um teste que lê um `.py` está testando
    o formato do código, não o comportamento. Extraia a lógica numa função
    testável e chame-a de verdade.
  - **Não escrever change-detector tests** (catálogos de modelos, contagem de
    ferramentas, versões de schema).
  - Testes de gancho/isolamento usam o padrão existente: monkeypatch de
    operações de daemon (`shutil.which` para docker etc.), não de mocks que
    escondem o caminho real.
  - Estado da app Web (`server.app.state`): use a fixture `app_state_patcher`
    (`tests/conftest.py`), nunca `monkeypatch.setattr/delattr`. O `State` do
    Starlette guarda os valores em `_state`, e a partir do pytest 9.2 o desfazer
    do monkeypatch apaga em vez de restaurar.
- Testes de integração opcionais exigem env: `KAIROS_EXTERNAL_SANDBOX_TEST=1`,
  `KAIROS_RUNTIME_SANDBOX_TEST=1` (sandbox interna), `KAIROS_RUNTIME_LIVE=1`.

## Lint

```bash
uv run ruff check .
uv run ruff format --check .
```

A configuração em `pyproject.toml` é **deliberada** — cada família e cada ignore
tem um motivo anotado. Não contorne com `# noqa` genérico nem mude o `select`
para calar um achado; corrija o código. Destaques:

- `skills/` é conteúdo instalável de terceiros e fica fora do ruff — não é para
  "corrigir" ali.
- Import tardio é padrão do projeto (corte de ciclo entre camadas e boot barato);
  `PLC0415` está na lista de ignore por isso.
- `E501` ignorado: o formatador cuida.
- Tradução: o código é em português; `RUF001/002/003` ignorados.

## Shell e Dockerfile

- Shell: `shellcheck` (CI com `SHELLCHECK_OPTS=-e SC1091`; `ignore_names:
  "main-kairos runtime"` são marcadores s6 vazios, `ignore_paths: skills`).
- Dockerfile: `hadolint` (config `.hadolint.yaml`). O `Dockerfile.stub` também é
  lintado — mesmo sendo imagem de teste, é receita. Versão pinada `v2.12.0`.
- `docker build --check` valida **estrutura**; o build real pega o que ele não
  alcança (deriva entre `pyproject.toml` e `COPY`, diretório de destino, PATH de
  runtime). Foram três bugs assim — por isso o build entra no CI.

## Imagem de container

```bash
docker build -t kairos:test .                                  # imagem real
docker build -f Dockerfile.stub -t kairos:stub .               # stub s6 (~segundos)
docker build -f docker/external-sandbox/Dockerfile -t kairos:external-sandbox .   # worker
```

- O `Dockerfile.stub` espelha a ESTRUTURA da imagem real (s6, dispatch, shim,
  stage2, cont-init) trocando o pesado por fantasma — é o alvo dos testes de
  ciclo de vida s6.
- O Codex é pinado por versão **e** SHA (`ARG CODEX_VERSION=0.154.0` + sha256
  do tarball verificado). Ao atualizar, atualize o teste `DockerfileTests` que
  afirma o pin.

## CI

`.github/workflows/ci.yml` — um workflow com jobs por ferramenta: testes,
lint, shell, dockerfile, imagem+integração, sessões Docker isoladas, frontends,
UI ponta a ponta (`qa`), gate de recall, `uv lock --check` e SonarQube Cloud consultivo. Actions
fixadas por **SHA**, nunca por tag. O Sonar roda em PRs e na `main`, consome
a cobertura do job de testes e fica fora de `deploy.needs` nesta fase.
Sem `SONAR_TOKEN`, o scan é pulado explicitamente. Ao relatar aprovação do
Sonar, confira o Quality Gate e a revisão analisada no SonarCloud; sucesso
do job de envio ou de outros checks não comprova aprovação da análise.
Na `main`, o job `deploy` — atrás das verificações obrigatórias — chama a API do Komodo
(`scripts/komodo-deploy.sh`); o smoke pós-deploy (`scripts/smoke-deploy.sh`)
roda no host, como action/procedure do Komodo. Detalhes: `docs/ci-cd-komodo.md`.

`scripts/ci.sh` executa as verificações locais; `--fast` pula Playwright e o que
exige Docker. O job `qa` é obrigatório para deploy. Para reproduzi-lo após o
bootstrap Python, com Node 22:

```bash
npm ci --prefix qa --ignore-scripts
npx --prefix qa playwright install --with-deps chromium
CI=true npm test --prefix qa
```

## Entrega

- Commits e títulos de PR em **português**, conventional commits
  (`feat(runtime):`, `test(providers):`, `fix(auth):`, `docs(runtime):`).
- Squash-merge é o padrão; após merge, verifique o diff `HEAD~1..HEAD` para varrer
  remoções acidentais (um PR de branch velha sobrescreve correções recentes).
- `uv lock` atualizado junto de qualquer mudança em dependências
  (`uv lock --check` é job próprio — lock desatualizado passa local e quebra o
  build da imagem, que resolve com `--frozen`).

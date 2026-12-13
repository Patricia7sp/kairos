#!/usr/bin/env bash
# Roda localmente as verificações normais do CI (.github/workflows/ci.yml).
# A medição opt-in `benchmark-ledger` usa runner exclusivo; o protocolo e os
# artefatos são os do harness scripts/benchmark_skill_writer_pairs.py.
#
# Existe porque descobrir uma quebra no push é um ciclo de minutos e
# descobrir aqui é de segundos — e porque o build da imagem e os testes de
# integração rodam contra o daemon local, que é onde a stack de fato sobe.
#
# Uso:
#   scripts/ci.sh          # tudo que estiver disponível
#   scripts/ci.sh --fast   # pula Playwright e o que exige Docker
#   scripts/ci.sh --sonar-pr N  # solicita análise local do PR
#   scripts/ci.sh --sonar-main  # solicita análise local da main
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

FAST=0
SONAR_MODE=""
SONAR_PR=""
usage() {
  printf 'Uso: scripts/ci.sh [--fast] [--sonar-pr N | --sonar-main]\n'
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --fast) FAST=1; shift ;;
    --sonar-pr)
      if [ -n "$SONAR_MODE" ] || [ "$#" -lt 2 ] || [[ ! "${2:-}" =~ ^[1-9][0-9]*$ ]]; then
        usage >&2
        exit 2
      fi
      SONAR_MODE="pr"
      SONAR_PR="$2"
      shift 2
      ;;
    --sonar-main)
      if [ -n "$SONAR_MODE" ]; then usage >&2; exit 2; fi
      SONAR_MODE="main"
      shift
      ;;
    --help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

falhas=()
run() {
  local nome="$1"; shift
  printf '\n\033[1m▸ %s\033[0m\n' "$nome"
  if "$@"; then
    printf '  \033[32mok\033[0m\n'
  else
    printf '  \033[31mFALHOU\033[0m\n'
    falhas+=("$nome")
  fi
}
skip() { printf '\n\033[1m▸ %s\033[0m\n  \033[33mpulado — %s\033[0m\n' "$1" "$2"; }

# Invocada indiretamente por `run`.
# shellcheck disable=SC2317,SC2329
sonar_local() {
  local top branch revision changes
  if [ -n "${GIT_DIR+x}${GIT_WORK_TREE+x}${GIT_COMMON_DIR+x}${GIT_INDEX_FILE+x}" ]; then
    printf 'erro: Sonar local exige descoberta Git do checkout, sem overrides de árvore, metadados ou índice.\n' >&2
    return 2
  fi
  if ! top="$(git rev-parse --show-toplevel)" \
      || ! branch="$(git symbolic-ref --quiet --short HEAD)" \
      || ! revision="$(git rev-parse --verify HEAD)" \
      || ! changes="$(git status --porcelain --untracked-files=all)"; then
    printf 'erro: Sonar local exige um checkout Git com branch e revisão observáveis.\n' >&2
    return 2
  fi
  if [ "$top" != "$(pwd -P)" ]; then
    printf 'erro: Sonar local exige os metadados Git deste checkout.\n' >&2
    return 2
  fi
  if [ -n "$changes" ]; then
    printf 'erro: Sonar local exige checkout limpo; confirme as alterações antes da análise.\n' >&2
    return 2
  fi
  local -a arguments=("-Dsonar.scm.revision=$revision")
  if [ "$SONAR_MODE" = main ]; then
    if [ "$branch" != main ]; then
      printf 'erro: --sonar-main exige a branch main.\n' >&2
      return 2
    fi
    arguments+=("-Dsonar.branch.name=main")
  else
    if [ "$branch" = main ]; then
      printf 'erro: --sonar-pr exige a branch de origem do PR.\n' >&2
      return 2
    fi
    arguments+=("-Dsonar.pullrequest.key=$SONAR_PR"
      "-Dsonar.pullrequest.branch=$branch" "-Dsonar.pullrequest.base=main")
  fi
  sonar-scanner "${arguments[@]}"
}

UV="${UV:-uv}"
command -v "$UV" >/dev/null 2>&1 || UV="$HOME/.local/bin/uv"

# Mesmo passo "Instalar" do job de testes: os testes rodam com `uv run --no-sync`,
# então o ambiente precisa estar sincronizado antes.
run "Instalar (uv sync)" "$UV" sync --extra dev
run "Cliente v8 para regressão de downgrade" env UV="$UV" bash scripts/prepare-skill-v8-client.sh
run "Cliente v10 para regressão de downgrade" env UV="$UV" bash scripts/prepare-skill-v10-client.sh
run "Cliente v18 para atualização e reversão" env UV="$UV" bash scripts/prepare-skill-v18-client.sh
run "Cliente v20 para atualização e reversão" env UV="$UV" bash scripts/prepare-skill-v20-client.sh

# Cobertura para o Sonar (advisory), espelhando o job `tests` do CI. O
# `COVERAGE_PROCESS_START` ativa o `.pth` permanente do coverage em cada
# subprocesso; o `COVERAGE_FILE` absoluto mantém os data files no repositório.
: "${COVERAGE_PROCESS_START:=$PWD/pyproject.toml}"
: "${COVERAGE_FILE:=$PWD/.coverage}"
export KAIROS_COVERAGE_ROOT="$PWD"
export COVERAGE_PROCESS_START COVERAGE_FILE

run "Testes (unitários, com cobertura)" \
    "$UV" run --frozen --no-sync --no-build coverage run -m pytest -q -rs --deselect tests/test_container.py::RealImageTests
run "Reuso de inode no disco"  env UV="$UV" bash scripts/inode-reuse-tests.sh
run "Combinar cobertura"       "$UV" run coverage combine
run "Relatório de cobertura"   "$UV" run coverage xml

# O scan local também precisa do LCOV desta execução, mesmo se a anterior passou.
rm -f web/.coverage.vitest/lcov.info
for front in ui-tui web apps/desktop; do
  if ! command -v npm >/dev/null 2>&1; then
    skip "$front (vitest + tsc)" "npm não instalado"
  elif [ ! -d "$front/node_modules" ]; then
    skip "$front (vitest + tsc)" "rode: npm install --prefix $front"
  else
    run "$front: tsc"    npx --prefix "$front" tsc --noEmit -p "$front"
    run "$front: vitest" npm test --prefix "$front" --silent
  fi
done

if [ "$FAST" -eq 1 ]; then
  skip "UI ponta a ponta (Playwright)" "--fast"
elif ! command -v npm >/dev/null 2>&1; then
  skip "UI ponta a ponta (Playwright)" "npm não instalado"
elif [ ! -d qa/node_modules ]; then
  skip "UI ponta a ponta (Playwright)" "rode: npm ci --prefix qa --ignore-scripts"
else
  run "UI ponta a ponta (Playwright)" npm test --prefix qa
fi

# O destino é pedido nesta invocação; token herdado não solicita exportação.
if [ -z "$SONAR_MODE" ]; then
  skip "Sonar (análise)" "não solicitado; use --sonar-pr N ou --sonar-main"
elif command -v sonar-scanner >/dev/null 2>&1 && [ -n "${SONAR_TOKEN:-}" ]; then
  run "Sonar (análise)" sonar_local
else
  skip "Sonar (análise)" "sonar-scanner ou SONAR_TOKEN ausente"
fi

run "Lint (ruff check)"  "$UV" run ruff check .
run "Lint (ruff format)" "$UV" run ruff format --check .

if command -v shellcheck >/dev/null 2>&1; then
  # A expansão em palavras é intencional: uma lista de arquivos.
  # shellcheck disable=SC2046
  # `skills/` fora, como no ruff: é conteúdo de terceiros, e os achados ali
  # não têm dono que possa corrigi-los.
  run "Lint de shell" shellcheck $(git ls-files '*.sh' 'docker/bin/*' 'docker/cont-init.d/*' 'scripts/*.sh' | grep -v '^skills/')
else
  skip "Lint de shell" "shellcheck não instalado"
fi

run "Gate de recall (G-19)" "$UV" run pytest -q tests/test_evals.py

run "uv.lock em dia" "$UV" lock --check

if [ "$FAST" -eq 1 ]; then
  skip "Imagem + integração" "--fast"
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  # Invocada indiretamente por `run`.
  # shellcheck disable=SC2317,SC2329
  hadolint_local() {
    docker run --rm -v "$PWD/.hadolint.yaml:/cfg.yaml:ro" -i \
      hadolint/hadolint:v2.12.0 hadolint --config /cfg.yaml - < "$1"
  }
  run "Dockerfile (hadolint)" hadolint_local Dockerfile
  run "Dockerfile.stub (hadolint)" hadolint_local Dockerfile.stub
  run "docker build --check" docker build --check .
  run "Construir a imagem"   docker build -q -t kairos:test .
  run "Construir o broker" docker build --target runtime-broker -t kairos:runtime-broker-test .
  run "Verificar o broker" docker run --rm --entrypoint docker kairos:runtime-broker-test --version
  run "Validar stub" docker build --check -f Dockerfile.stub .
  run "Construir stub" docker build -f Dockerfile.stub -t kairos:stub .
  run "Testes de integração" "$UV" run pytest -q tests/test_container.py::RealImageTests
  run "Validar worker" docker build --check -f docker/external-sandbox/Dockerfile .
  run "Construir worker" docker build -f docker/external-sandbox/Dockerfile -t kairos:external-sandbox .
  run "Sessões Docker isoladas (offline)" env KAIROS_EXTERNAL_SANDBOX_TEST=1 \
    timeout -k 10s 240s "$UV" run pytest -q \
    tests/test_external_sandbox_integration.py tests/test_docker_session_worker.py \
    tests/test_docker_sessions_integration.py
else
  skip "Imagem + integração" "docker indisponível"
fi

printf '\n'
if [ ${#falhas[@]} -eq 0 ]; then
  printf '\033[32m✓ tudo passou\033[0m\n'
  exit 0
fi
printf '\033[31m✗ falhou: %s\033[0m\n' "${falhas[*]}"
exit 1

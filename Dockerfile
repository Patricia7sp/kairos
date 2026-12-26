# syntax=docker/dockerfile:1
#
# Kairos — imagem de container.
#
# CICLO DE VIDA (caminho PID 1):
#   /init monta a árvore de supervisão
#     → roda /etc/cont-init.d/*  (ordem lexicográfica)
#     → sobe os serviços de s6-rc.d/
#     → executa o argv restante como MAIN PROGRAM, herdando
#       stdin/stdout/stderr do container — é isto que faz `--tui` funcionar
#   Quando o main program termina, /init inicia o stage 3 de shutdown e o
#   container sai COM O CÓDIGO DE SAÍDA DO PROGRAMA.

FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv-tool

# Ferramentas de build separadas do ambiente de execução; somente wheels com hash.
FROM python:3.11-slim-bookworm AS python-build-tools
COPY docker/build-requirements.txt /tmp/build-requirements.txt
RUN --mount=from=uv-tool,source=/uv,target=/usr/local/bin/uv \
    uv pip install --target /build-tools --no-build --no-deps --no-cache --require-hashes \
        -r /tmp/build-requirements.txt

FROM python:3.11-slim-bookworm AS base

ARG S6_OVERLAY_VERSION=3.2.0.2
ARG KAIROS_UID=10000
ARG TARGETARCH
ARG CODEX_VERSION=0.154.0
ARG CODEX_SHA256=fc6e3e3b85f2cf7d664520ee5c66a7fe4aa12bae7d46834f47e2f165fd0d6f78
ARG CLAUDE_CODE_VERSION=2.1.358
ARG CLAUDE_CODE_SHA256=b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KAIROS_HOME=/opt/data \
    HOME=/opt/data

RUN apt-get update && apt-get install --no-install-recommends -y \
        ca-certificates \
        curl \
        gcc \
        git \
        libc6-dev \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

# --- s6-overlay --------------------------------------------------------------
# Substitui o tini: precisamos de árvore de supervisão real, não só de um
# reaper de zumbis. O gateway e o dashboard são serviços distintos, e um
# precisa poder cair sem derrubar o outro.
ADD https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-noarch.tar.xz /tmp/
ADD https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-x86_64.tar.xz /tmp/
RUN tar -C / -Jxpf /tmp/s6-overlay-noarch.tar.xz \
    && tar -C / -Jxpf /tmp/s6-overlay-x86_64.tar.xz \
    && rm -f /tmp/s6-overlay-*.tar.xz

# --- Codex CLI ---------------------------------------------------------------
# O s6-overlay desta imagem já é x86_64; recusar outra arquitetura evita uma
# imagem híbrida que constrói e só falha no boot. O pacote standalone inteiro
# é preservado porque bwrap, zsh, rg e o code-mode-host fazem parte do runtime.
RUN test "${TARGETARCH}" = "amd64" \
    && curl -fsSL \
        "https://releases.openai.com/codex/releases/${CODEX_VERSION}/codex-package-x86_64-unknown-linux-musl.tar.gz" \
        -o /tmp/codex-package-x86_64-unknown-linux-musl.tar.gz \
    && printf '%s  %s\n' "${CODEX_SHA256}" /tmp/codex-package-x86_64-unknown-linux-musl.tar.gz > /tmp/codex-package.sha256 \
    && sha256sum -c - < /tmp/codex-package.sha256 \
    && mkdir -p /usr/local/lib/codex \
    && tar -C /usr/local/lib/codex -xzf /tmp/codex-package-x86_64-unknown-linux-musl.tar.gz \
    && ln -s /usr/local/lib/codex/bin/codex /usr/local/bin/codex \
    && rm -f /tmp/codex-package-x86_64-unknown-linux-musl.tar.gz /tmp/codex-package.sha256

# --- Claude Code -------------------------------------------------------------
# Binário oficial, sem alteração, conferido pelo SHA256 do manifesto da versão.
# Só é usado se a pessoa entrar nele com a própria conta e ativar o uso no painel.
RUN curl --proto '=https' --tlsv1.2 -fsSL \
        "https://downloads.claude.ai/claude-code-releases/${CLAUDE_CODE_VERSION}/linux-x64/claude" \
        -o /usr/local/bin/claude \
    && printf '%s  %s\n' "${CLAUDE_CODE_SHA256}" /usr/local/bin/claude > /tmp/claude.sha256 \
    && sha256sum -c - < /tmp/claude.sha256 \
    && chmod 0755 /usr/local/bin/claude \
    && rm -f /tmp/claude.sha256

# --- usuário não-privilegiado -------------------------------------------------
# O container COMEÇA como root de propósito: o stage2 precisa de root para
# usermod/groupmod e para o chown do volume. Cada serviço supervisionado então
# derruba para este usuário no próprio `run`.
# `-l` é essencial com UID alto: sem ele o useradd cria entradas em
# /var/log/lastlog e /var/log/faillog indexadas por UID, produzindo arquivos
# esparsos de centenas de MB na imagem (hadolint DL3046).
RUN useradd -l -u ${KAIROS_UID} -m -d /opt/data kairos

# --- aplicação ---------------------------------------------------------------
WORKDIR /opt/kairos
COPY pyproject.toml uv.lock README.md ./
# A imagem copia os pacotes e instala em modo editável. O wheel usa descoberta
# `kairos*`, incluindo subpacotes de adapters e credenciais.
COPY kairos_state/ ./kairos_state/
COPY kairos_domain/ ./kairos_domain/
COPY kairos_i18n/ ./kairos_i18n/
COPY kairos_container/ ./kairos_container/
COPY kairos_tools/ ./kairos_tools/
COPY kairos_filesystem/ ./kairos_filesystem/
COPY kairos_skills/ ./kairos_skills/
COPY kairos_plugins/ ./kairos_plugins/
COPY kairos_providers/ ./kairos_providers/
COPY kairos_gateway/ ./kairos_gateway/
COPY kairos_mcp/ ./kairos_mcp/
COPY kairos_agent/ ./kairos_agent/
COPY kairos_cron/ ./kairos_cron/
COPY kairos_cli/ ./kairos_cli/
COPY kairos_tui_host/ ./kairos_tui_host/
COPY kairos_acp/ ./kairos_acp/
COPY kairos_integration/ ./kairos_integration/
COPY kairos_observability/ ./kairos_observability/
COPY kairos_runtime/ ./kairos_runtime/
COPY kairos_evals/ ./kairos_evals/
COPY kairos_web/ ./kairos_web/
COPY kairos_memory/ ./kairos_memory/
COPY kairos_security/ ./kairos_security/
COPY skills/ ./skills/
COPY locales/ ./locales/
COPY native/ ./native/

# Dependências de terceiros não podem executar builds de distribuições fonte.
# Só o projeto local usa o backend fixado, montado temporariamente e sem resolver deps.
RUN --mount=from=uv-tool,source=/uv,target=/usr/local/bin/uv \
    --mount=from=python-build-tools,source=/build-tools,target=/opt/build-tools \
    uv sync --locked --no-dev --no-install-project --no-build --no-cache \
        --python /usr/local/bin/python3.11 --no-managed-python \
    && PYTHONPATH=/opt/build-tools /usr/local/bin/python3.11 -c \
        'from setuptools.build_meta import build_editable; build_editable("/tmp/kairos-editable")' \
    && uv pip install --python /opt/kairos/.venv/bin/python --no-build --no-deps --no-cache \
        /tmp/kairos-editable/*.whl \
    && rm -rf /tmp/kairos-editable

# Extensão CJK: opcional por desenho, mas na imagem o gcc existe, então vale
# compilá-la. Falha aqui não derruba o build — a busca degrada.
RUN /opt/kairos/native/fts5_cjk/build.sh /opt/kairos/lib || \
    echo "kairos: extensão CJK não compilou; a busca degrada para FTS5/trigram/LIKE" >&2

# --- scripts de container -----------------------------------------------------
COPY docker/ /opt/kairos/docker/
# `install` não cria o diretório de destino; `-D` cria só o pai do arquivo,
# então os diretórios vêm explícitos.
RUN mkdir -p /opt/kairos/bin /etc/cont-init.d /etc/s6-overlay/s6-rc.d \
    && install -m 0755 /opt/kairos/docker/bin/kairos /opt/kairos/bin/kairos \
    && install -m 0755 /opt/kairos/docker/cont-init.d/01-kairos-setup      /etc/cont-init.d/01-kairos-setup \
    && install -m 0755 /opt/kairos/docker/cont-init.d/015-supervise-perms  /etc/cont-init.d/015-supervise-perms \
    && install -m 0755 /opt/kairos/docker/cont-init.d/02-reconcile-profiles /etc/cont-init.d/02-reconcile-profiles \
    && cp -r /opt/kairos/docker/s6-rc.d/. /etc/s6-overlay/s6-rc.d/

# /opt/kairos/bin ANTES da venv: é o que faz o shim de exec ser alcançado
# primeiro por `docker exec <c> kairos ...`. Inverter esta ordem reintroduz o
# bug de UID.
ENV PATH="/opt/kairos/bin:/opt/kairos/.venv/bin:${PATH}" \
    KAIROS_FTS5_CJK_SO=/opt/kairos/lib/libfts5_cjk.so \
    S6_KEEP_ENV=1

VOLUME ["/opt/data"]
# 9119: dashboard web. O gateway não escuta em porta nenhuma — a spec é
# explícita quanto a não haver canal HTTP de controle; a drenagem é o
# marcador .drain_request.json no volume.
EXPOSE 9119

ENTRYPOINT ["/opt/kairos/docker/entrypoint-dispatch.sh"]

# Broker confiável separado: só este alvo inclui o cliente Docker.
FROM docker:29.7.2-cli@sha256:3f4743208d2338c934d7b8bcfbe1bb54c0b2355c510ad5e0f31c0c4a54bd704e AS docker-client
FROM base AS runtime-broker
COPY --from=docker-client /usr/local/bin/docker /usr/local/bin/docker
USER 10000:10000
ENTRYPOINT ["/opt/kairos/.venv/bin/kairos"]
CMD ["runtime", "serve"]

# O build sem --target continua entregando a aplicação com supervisão s6.
FROM base AS application

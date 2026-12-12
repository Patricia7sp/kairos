# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS node
FROM kairos:external-sandbox AS development

USER root
RUN apt-get update && apt-get install --no-install-recommends -y gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && pip install --only-binary=:all: --no-cache-dir uv==0.12.5

ADD --chown=10000:10000 .devcontainer/source.tar /workspace/kairos/
USER 10000:10000
WORKDIR /workspace/kairos
RUN uv sync --frozen --extra dev \
    && npm --prefix web ci --ignore-scripts \
    && npm --prefix ui-tui ci --ignore-scripts \
    && npm --prefix apps/desktop ci --ignore-scripts
ENV KAIROS_HOME=/home/worker/kairos-dev
CMD ["/bin/sleep", "infinity"]

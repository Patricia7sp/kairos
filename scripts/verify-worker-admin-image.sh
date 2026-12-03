#!/usr/bin/env bash
# Confere a imagem do código que vai receber o socket administrativo.
set -Eeuo pipefail

image=${KAIROS_WORKER_ADMIN_BROKER_IMAGE:-}
if [[ ! "$image" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  printf 'erro: informe o ID imutável da imagem do administrador\n' >&2
  exit 1
fi

installed=$(timeout 8s docker image inspect --format '{{.Id}}' -- "$image")
broker=$(timeout 8s docker image inspect --format '{{.Id}}' -- kairos:runtime-broker)
if [[ "$installed" != "$image" || "$broker" != "$image" ]]; then
  printf 'erro: o administrador não aponta para a imagem instalada do broker\n' >&2
  exit 1
fi
printf 'imagem imutável do administrador confirmada\n'

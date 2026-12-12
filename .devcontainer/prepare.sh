#!/usr/bin/env bash
# A imagem é uma cópia do commit selecionado. Nunca empacote a árvore local.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
temp="$(mktemp .devcontainer/.source.XXXXXXXX)"
trap 'rm -f -- "$temp"' EXIT
# Mesmo em um commit, preserve as exclusões de segredos e artefatos locais.
revision="$(git rev-parse --verify 'HEAD^{commit}')"
excludes=()
for pattern in '.env*' .netrc .npmrc '*.pem' '*.key' '*.pfx' '*.db' '*.db-wal' '*.db-shm' \
    '*.sqlite*' '*.pyc' '*.so' node_modules .venv __pycache__ .superpowers; do
    excludes+=(":(exclude,glob)**/$pattern" ":(exclude,glob)**/$pattern/**")
done
git archive --format=tar "$revision" -- . "${excludes[@]}" > "$temp"
printf 'Dev Container usa %s com exclusões de credenciais e artefatos. Veja .devcontainer/prepare.sh.\n' "$revision" >&2
mv -fT -- "$temp" .devcontainer/source.tar

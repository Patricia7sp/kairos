#!/usr/bin/env bash
# Roda os cenários de reuso de número de inode num disco que reusa inodes.
#
# Os testes de identidade do FD-2/FD-3 só exercitam a correção onde o sistema de
# arquivos devolve um número de inode liberado (ext2/3/4, xfs). Em tmpfs — que pode
# ser o /tmp (padrão do Ubuntu desde 25.10) — eles pulam com motivo; aqui o TMPDIR aponta para
# o disco do runner, e um disco que não reusa inodes é recusado em vez de deixar
# a suíte verde sem cobertura.
set -euo pipefail
cd "$(dirname "$0")/.."

uv_command="${UV:-uv}"
base="${KAIROS_REUSE_TMPDIR:-$PWD/.ci-tmp}"
mkdir -p "$base"
work=$(mktemp -d "$base/reuso.XXXXXXXX")
trap 'rm -rf "$work"' EXIT

printf '/tmp: %s\n' "$(stat -f -c %T /tmp)"
filesystem=$(stat -f -c %T "$work")
printf 'TMPDIR dos cenários de reuso: %s (%s)\n' "$work" "$filesystem"
case "$filesystem" in
  ext2/ext3 | xfs) ;;
  *)
    printf 'O disco de %s (%s) não reusa números de inode; os cenários seriam pulados.\n' \
      "$work" "$filesystem" >&2
    exit 1
    ;;
esac

TMPDIR="$work" "$uv_command" run pytest -q -rs -p no:cacheprovider \
  tests/test_skill_installation_identity.py \
  tests/test_filesystem_inode_reuse.py \
  tests/test_filesystem_tree_identity.py \
  tests/test_filesystem_descriptors.py \
  tests/test_skill_removal_io.py

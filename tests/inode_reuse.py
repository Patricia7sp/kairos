"""Reprodução determinística de reuso de número de inode para os testes de identidade.

Em ext2/3/4 e xfs o número de um inode liberado volta a ser entregue; o alocador
do ext4 entrega o livre mais baixo do grupo. Os testes recriam a árvore e, se o
número não voltou, deixam o candidato ocupando o buraco e tentam de novo. Outra
atividade no mesmo disco pode consumir o número no meio; por isso o cenário é
repetido num home novo antes de desistir. Onde o sistema de arquivos reusa
inodes, não reproduzir é falha, não pulo: um teste verde que não exercitou a
correção é pior que um vermelho.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path

#: Sistemas de arquivos que reusam números de inode liberados.
REUSING = {0xEF53: "ext2/3/4", 0x58465342: "xfs"}
#: Sistemas de arquivos em que o número não volta por natureza.
NOT_REUSING = {
    0x01021994: "tmpfs (números de inode crescentes)",
    0x9123683E: "btrfs (objectids crescentes)",
}
SECONDS_PER_HOME = 10
MAX_HOLDERS = 20000
HOMES = 5


class NoReuse(Exception):
    """O número de inode não voltou neste home."""


def filesystem_type(path: Path) -> int | None:
    from kairos_filesystem import descriptors

    fd = os.open(path, os.O_PATH)
    try:
        return descriptors._filesystem_type(fd)
    finally:
        os.close(fd)


def recreate_on_same_inode(
    target: Path, build: Callable[[Path], None], *, birthplace: Path | None = None
) -> None:
    """Apaga `target` e o recria com `build` até a raiz voltar ao mesmo número.

    O ext4 aloca um subdiretório a partir do grupo do pai: o candidato nasce em
    `birthplace` (o pai em que a raiz original nasceu; por padrão, o de `target`)
    e é movido para o lugar. Candidatos com outro número ficam ocupando o buraco
    — outra atividade também libera inodes, então se insiste por um prazo, não
    por uma contagem. Levanta NoReuse se o número não voltar.
    """
    birthplace = target.parent if birthplace is None else birthplace
    wanted = target.stat().st_ino
    shutil.rmtree(target)
    holders = []
    deadline = time.monotonic() + SECONDS_PER_HOME
    try:
        for index in range(MAX_HOLDERS):
            candidate = birthplace / f".candidato-{index}"
            build(candidate)
            if candidate.stat().st_ino == wanted:
                candidate.rename(target)
                return
            holders.append(candidate)
            if time.monotonic() > deadline:
                break
        raise NoReuse
    finally:
        for holder in holders:
            shutil.rmtree(holder)


def run_with_reuse(
    test, scenario: Callable[[], None], *, fresh_home: Callable[[], None], root: Path
):
    """Roda `scenario` (que chama recreate_on_same_inode) em até HOMES homes novos."""
    kind = filesystem_type(root)
    if kind in NOT_REUSING:
        test.skipTest(f"{NOT_REUSING[kind]} não reusa números de inode; o cenário não se aplica")
    for home in range(1, HOMES + 1):
        try:
            scenario()
        except NoReuse:
            fresh_home()
            continue
        _log(test, home)
        return
    _log(test, None)
    if kind in REUSING:
        test.fail(
            f"{REUSING[kind]} reusa números de inode, mas o reuso não reproduziu em {HOMES} homes "
            f"({SECONDS_PER_HOME} s cada): outra atividade no disco reteve o número. "
            "O cenário não foi exercitado; repita com o disco menos disputado."
        )
    test.skipTest(
        f"sistema de arquivos 0x{kind or 0:x} sem reuso conhecido; cenário não reproduzido"
    )


def _log(test, homes):
    """Registro opcional (KAIROS_REUSE_LOG) para medir quantos homes cada cenário usou."""
    path = os.environ.get("KAIROS_REUSE_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as log:
            log.write(f"{test.id()} {'nao-reproduziu' if homes is None else homes}\n")

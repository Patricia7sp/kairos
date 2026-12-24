"""Onde cada skill instalada está: `skills/NOME` ou dentro de categorias.

O sync canônico instala plano; a imagem de container e o editor da Web usam
`CATEGORIA/NOME` (e `CATEGORIA/GRUPO/NOME`). Os dois formatos convivem, e o
identificador público é sempre o caminho relativo, como na tela de Skills.
"""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
from pathlib import Path

SKILL_FILENAME = "SKILL.md"
DISABLED_SKILLS_FILENAME = "skills-disabled.json"
#: Diretórios entre `skills/` e o nome da skill.
MAX_CATEGORY_DEPTH = 2
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class SkillPreferencesError(ValueError):
    """As preferências existem, mas não dizem o que está desligado."""


def open_nested(stack: ExitStack, root: int, parts: tuple[str, ...]) -> int:
    """Desce por descritores, sem seguir link em nenhum componente."""
    directory = root
    for part in parts:
        directory = os.open(part, _DIRECTORY, dir_fd=directory)
        stack.callback(os.close, directory)
    return directory


def scan_skill_paths(root: int) -> tuple[list[tuple[str, ...]], int]:
    """Caminhos de skills sob `root` e quantas entradas não são utilizáveis.

    Link, pasta ilegível ou sem nenhuma skill conta como omitida: quem
    olha o aviso precisa saber que algo instalado ficou de fora.
    """
    found: list[tuple[str, ...]] = []
    omitted = 0

    def walk(directory: int, prefix: tuple[str, ...]) -> None:
        nonlocal omitted
        with os.scandir(directory) as items:
            entries = sorted(items, key=lambda item: item.name)
        for item in entries:
            if item.is_symlink():
                omitted += 1
                continue
            if not item.is_dir(follow_symlinks=False):
                continue
            path = (*prefix, item.name)
            if item.name.startswith("."):
                continue
            before = len(found), omitted
            try:
                with ExitStack() as stack:
                    child = open_nested(stack, directory, (item.name,))
                    try:
                        os.stat(SKILL_FILENAME, dir_fd=child, follow_symlinks=False)
                    except FileNotFoundError:
                        if len(prefix) < MAX_CATEGORY_DEPTH:
                            walk(child, path)
                    else:
                        found.append(path)
            except OSError:
                omitted += 1
                continue
            if (len(found), omitted) == before:
                omitted += 1

    walk(root, ())
    return found, omitted


def skill_paths_by_name(paths: list[tuple[str, ...]]) -> dict[str, list[tuple[str, ...]]]:
    """Agrupa por nome, com a instalação plana primeiro."""
    grouped: dict[str, list[tuple[str, ...]]] = {}
    for path in sorted(paths, key=lambda parts: (len(parts), parts)):
        grouped.setdefault(path[-1], []).append(path)
    return grouped


def choose_skill_path(candidates: list[tuple[str, ...]]) -> tuple[str, ...] | None:
    """A plana vence; o mesmo nome em duas categorias é ambíguo e não é escolhido."""
    if len(candidates) == 1 or len(candidates[0]) == 1:
        return candidates[0]
    return None


def disabled_skill_ids(home: Path) -> frozenset[str]:
    """Identificadores desligados na tela de Skills."""
    try:
        raw = (Path(home) / DISABLED_SKILLS_FILENAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return frozenset()
    except (OSError, UnicodeError):
        raise SkillPreferencesError("Preferências de skills ilegíveis.") from None
    try:
        values = json.loads(raw)
    except ValueError:
        raise SkillPreferencesError("Preferências de skills inválidas.") from None
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise SkillPreferencesError("Preferências de skills inválidas.")
    return frozenset(values)

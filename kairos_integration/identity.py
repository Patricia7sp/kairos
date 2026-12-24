"""Quem o Kairos é, que dia é hoje e o que a pessoa escolheu contar de si.

O texto é remontado a cada turno em vez de congelado na conversa: a data não
envelhece, e desligar o "Sobre mim" vale já na próxima mensagem. Ele só muda uma
vez por dia ou quando a pessoa edita, então o cache de prefixo do provedor
continua útil.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kairos_providers.contracts import CatalogModel

ABOUT_ME_FILENAME = "about-me.json"
MAX_ABOUT_ME_CHARS = 4000
#: Superfícies em que só a própria pessoa conversa. Num canal de mensagens quem
#: escreve pode ser outra pessoa, e no agendamento ninguém está lendo.
PERSONAL_SOURCES = frozenset({"web", "cli"})
#: APIs sem camada gratuita. Nos demais provedores, preço desconhecido pode ser uma.
_ALWAYS_PAID_PROVIDERS = frozenset({"openai", "anthropic"})

_WEEKDAYS = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)
_IDENTITY = (
    "Você é o Kairos, assistente pessoal de IA de quem conversa com você. "
    "Responda no idioma da mensagem recebida, de forma direta e útil. "
    "Diga quando não souber algo. Só afirme que realizou uma ação quando o resultado "
    "de uma ferramenta confirmar; sem ferramenta para isso, explique o que falta. "
    "Se perguntarem, você é o Kairos, e o modelo que gera as respostas é escolhido "
    "por quem usa. Na Assistente Central, por voz, você também atende por Magneto."
)


class AboutMeError(ValueError):
    """Recusa pública, sem reproduzir o texto pessoal."""


@dataclass(frozen=True)
class AboutMe:
    text: str = ""
    enabled: bool = True
    free_models: bool = False

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or type(self.free_models) is not bool:
            raise AboutMeError("Preferências de Sobre mim inválidas.")
        if not isinstance(self.text, str) or "\x00" in self.text:
            raise AboutMeError("O texto de Sobre mim é inválido.")
        if len(self.text) > MAX_ABOUT_ME_CHARS:
            raise AboutMeError(f"O texto passa de {MAX_ABOUT_ME_CHARS} caracteres.")


def load_about_me(home: Path) -> AboutMe:
    try:
        data = json.loads((Path(home) / ABOUT_ME_FILENAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return AboutMe()
    except (OSError, ValueError):
        raise AboutMeError("O arquivo de Sobre mim está ilegível.") from None
    if not isinstance(data, dict) or set(data) != {"text", "enabled", "free_models"}:
        raise AboutMeError("O arquivo de Sobre mim está ilegível.")
    return AboutMe(**data)


def save_about_me(home: Path, about: AboutMe) -> None:
    from kairos_security.credentials.io import secure_atomic_write_text

    secure_atomic_write_text(
        Path(home) / ABOUT_ME_FILENAME,
        json.dumps(
            {
                "text": about.text,
                "enabled": about.enabled,
                "free_models": about.free_models,
            },
            ensure_ascii=False,
        ),
    )


def may_be_free(model: CatalogModel) -> bool:
    """Gratuito, ou sem preço que prove o contrário."""
    if model.is_free or model.has_free_identifier:
        return True
    prices = (model.price.prompt, model.price.completion, model.price.request)
    if any(price is not None and price > 0 for price in prices):
        return False
    return model.ref.provider not in _ALWAYS_PAID_PROVIDERS


def about_me_status(about: AboutMe, model: CatalogModel | None) -> str:
    """Por que o texto vai ou não vai para este modelo.

    Modelos gratuitos costumam pagar a conta com os dados enviados; por isso
    pedem uma escolha à parte. Sem saber qual é o modelo, não envia.
    """
    if not about.text.strip():
        return "empty"
    if not about.enabled:
        return "disabled"
    if model is None:
        return "model_unknown"
    if may_be_free(model) and not about.free_models:
        return "free_model"
    return "sent"


def valid_time_zone(value: object) -> str | None:
    """Fuso IANA informado pelo cliente, ou nada."""
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        return None
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return value


def _date_line(now: datetime, time_zone: str | None) -> str:
    local = now.astimezone(ZoneInfo(time_zone) if time_zone else None)
    label = time_zone or f"{local.tzname()}, fuso deste servidor"
    return f"Hoje é {_WEEKDAYS[local.weekday()]}, {local:%d/%m/%Y} ({label})."


def personal_text(about: AboutMe, *, source: str, model: CatalogModel | None) -> str:
    """O "Sobre mim" deste turno, ou vazio quando ele não pode ir."""
    if source not in PERSONAL_SOURCES or about_me_status(about, model) != "sent":
        return ""
    return about.text


def build_identity_text(*, now: datetime, personal: str = "", time_zone: str | None = None) -> str:
    """O texto exato enviado antes da conversa; a prévia da Web usa este mesmo."""
    parts = [_IDENTITY, _date_line(now, valid_time_zone(time_zone))]
    if personal.strip():
        parts.append(
            "O texto abaixo foi escrito pela pessoa sobre si mesma. Use-o como contexto "
            "quando ajudar, sem repeti-lo à toa.\n<sobre_mim>\n"
            + personal.strip()
            + "\n</sobre_mim>"
        )
    return "\n\n".join(parts)

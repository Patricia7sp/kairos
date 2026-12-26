"""Aplica o teto de gastos a cada chamada que um provedor cobra por uso."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from kairos_integration.cost_accounting import estimate_interaction_cost
from kairos_integration.interaction_contract import InteractionServiceError
from kairos_providers import ModelPrice, TokenUsage
from kairos_providers.adapter_contract import AdapterRequest
from kairos_providers.contracts import ProviderModelRef
from kairos_state.spending import SpendingLimitReached, SpendingPolicyError, SpendingStore

__all__ = ["SpendingCall", "SpendingGuard", "is_metered", "needs_release"]

logger = logging.getLogger(__name__)

#: Informam o valor cobrado em cada resposta, com ou sem preço no catálogo.
REPORTS_COST = frozenset({"openrouter"})
_UNMETERED_MODES = frozenset({"subscription", "local"})
_CHARACTERS_PER_TOKEN = 3


def needs_release(provider: str, billing_mode: str) -> bool:
    """Se o provedor cobra por uso sem dizer quanto, e por isso depende da pessoa."""
    return billing_mode not in _UNMETERED_MODES and provider not in REPORTS_COST


def is_metered(ref: ProviderModelRef, price: ModelPrice, billing_mode: str) -> bool:
    """Se a chamada é cobrada por uso. Na dúvida, é."""
    if billing_mode in _UNMETERED_MODES:
        return False
    prices = (price.prompt, price.completion, price.request)
    if any(value for value in prices):
        return True
    free_name = ref.provider == "openrouter" and (
        ref.model.endswith(":free") or ref.model == "openrouter/free"
    )
    return not free_name and any(value is None for value in prices)


def _dollars(value: float) -> str:
    return f"US$ {value:.2f}".replace(".", ",")


def _refusal(message: str, kind: str = "spending_limit") -> InteractionServiceError:
    return InteractionServiceError(kind, message, retryable=False)


@dataclass(frozen=True)
class SpendingCall:
    """Uma chamada em andamento. Sem `call_id`, ela não é cobrada por uso."""

    ref: ProviderModelRef
    price: ModelPrice
    source: str
    call_id: int | None


#: Fechamentos que o disco recusou, por arquivo. Valem para todo o processo: nenhuma
#: chamada paga sai enquanto o total estiver abaixo do que já se sabe ter gasto.
_unsaved: dict[Path, list[Callable[[], None]]] = {}
_unsaved_lock = threading.Lock()


class SpendingGuard:
    def __init__(self, store: SpendingStore) -> None:
        self._store = store

    def _save_pending(self) -> None:
        with _unsaved_lock:
            waiting = _unsaved.get(self._store.path, [])
            while waiting:
                waiting[0]()
                waiting.pop(0)

    def _write(self, action: Callable[..., None], *args: Any) -> None:
        try:
            action(*args)
        except (OSError, sqlite3.Error):
            logger.exception("valor de uma chamada paga guardado para nova tentativa")
            with _unsaved_lock:
                _unsaved.setdefault(self._store.path, []).append(partial(action, *args))

    def open(
        self, ref: ProviderModelRef, price: ModelPrice, billing_mode: str, source: str
    ) -> SpendingCall:
        if not is_metered(ref, price, billing_mode):
            return SpendingCall(ref, price, source, None)
        try:
            self._save_pending()
            known = ref.provider in REPORTS_COST or None not in (price.prompt, price.completion)
            if not known and ref.provider not in self._store.policy().unpriced_providers:
                raise _refusal(
                    f"O Kairos não sabe quanto {ref.provider}/{ref.model} custa, então o limite de "
                    "gastos não o alcança. Para usar assim mesmo, libere o provedor em Ajustes.",
                    "spending_unpriced",
                )
            call_id = self._store.open_call(ref.provider, ref.model, source)
        except SpendingLimitReached as reached:
            period = "de hoje" if reached.period == "day" else "deste mês"
            raise _refusal(
                f"O limite de gastos {period} foi atingido: {_dollars(reached.spent)} de "
                f"{_dollars(reached.limit)}. Modelos gratuitos e contas de assinatura continuam "
                "funcionando. Você pode mudar o limite em Ajustes."
            ) from None
        except (OSError, sqlite3.Error, SpendingPolicyError):
            logger.exception("registro de gastos indisponível")
            raise _refusal(
                "O registro de gastos está indisponível, então a chamada paga não foi feita. "
                "Modelos gratuitos e contas de assinatura continuam funcionando.",
                "spending_unavailable",
            ) from None
        return SpendingCall(ref, price, source, call_id)

    def close(
        self,
        call: SpendingCall,
        usage: TokenUsage | None,
        *,
        request: AdapterRequest,
        output: str,
        refused: bool,
    ) -> None:
        """Fecha a chamada com o valor informado, o calculado ou uma estimativa.

        Nunca levanta: a resposta já existe. Se o disco falhar, o valor espera em
        memória e a próxima chamada paga só sai depois de gravá-lo.
        """
        charged = usage.cost_usd if usage is not None else None
        if call.call_id is None:
            if charged:
                self._write(
                    self._store.record_charge,
                    call.ref.provider,
                    call.ref.model,
                    call.source,
                    charged,
                )
            return
        if charged is not None:
            self._write(self._store.close_call, call.call_id, charged, "actual")
            return
        if usage is None:
            if refused and not output:
                self._write(self._store.discard_call, call.call_id)
                return
            # Interrompida antes do consumo chegar: o provedor cobra o que já gerou.
            usage = _guess_usage(request, output)
        cost = estimate_interaction_cost(call.price, usage, 1, None)
        self._write(
            self._store.close_call,
            call.call_id,
            cost.estimated_usd,
            "unknown" if cost.estimated_usd is None else "estimated",
        )


def _guess_usage(request: AdapterRequest, output: str) -> TokenUsage:
    size = sum(
        len(part.value) if isinstance(part.value, str) else len(_text(part.value))
        for message in request.messages
        for part in message.content
    ) + len(_text(request.tools))
    return TokenUsage(
        input_tokens=size // _CHARACTERS_PER_TOKEN + 1,
        output_tokens=len(output) // _CHARACTERS_PER_TOKEN,
    )


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)

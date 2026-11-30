"""Evidência HTTPS do ingresso protegido antes dos headers legados."""

from ipaddress import AddressValueError, IPv4Address

from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

_PROTECTED_SCHEME = "kairos.protected_scheme"


def _proxy_ip(value: str) -> str | None:
    if not value:
        return None
    error = "KAIROS_WEB_PROTECTED_PROXY_IP exige um único endereço IPv4 privado do proxy."
    try:
        address = IPv4Address(value)
    except AddressValueError:
        raise ValueError(error) from None
    first, second = address.packed[:2]
    if not (first == 10 or (first == 172 and 16 <= second <= 31) or (first, second) == (192, 168)):
        raise ValueError(error)
    return str(address)


def protected_scheme(scope: Scope) -> str | None:
    """Usa a evidência do dashboard ou o esquema nativo em composição ASGI direta."""
    return scope.get(_PROTECTED_SCHEME, scope.get("scheme"))


class DashboardTransport:
    def __init__(self, app: ASGIApp, *, protected_proxy: str, legacy_proxies: str) -> None:
        self._proxy = _proxy_ip(protected_proxy)
        self._legacy = ProxyHeadersMiddleware(app, trusted_hosts=legacy_proxies)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            scheme = scope.get("scheme")
            peer = scope.get("client")
            if (
                scheme in {"http", "ws"}
                and self._proxy is not None
                and peer is not None
                and peer[0] == self._proxy
                and [value for name, value in scope["headers"] if name == b"x-forwarded-proto"]
                == [b"https"]
            ):
                scheme += "s"
            # O Uvicorn consulta este mesmo escopo ao registrar o acesso.
            scope[_PROTECTED_SCHEME] = scheme
        await self._legacy(scope, receive, send)

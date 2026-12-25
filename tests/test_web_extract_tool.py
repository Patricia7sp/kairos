"""web_extract: abre URL e devolve corpo legível, com limites de custo."""

import asyncio

import httpx
import pytest

from kairos_tools import web_extract as mod

PAGE = """<html><head>
<style>body{color:red}</style>
<title>Guia &amp; Manual</title></head>
<body><script>alert(1)</script>
<h1>Título</h1>
<p>Primeiro parágrafo com <b>negrito</b>.</p>
<ul><li>item</li></ul>
</body></html>"""


def upstream(monkeypatch, body, *, status=200, content_type="text/html"):
    real_client = httpx.AsyncClient
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(status, text=body, headers={"Content-Type": content_type})

    monkeypatch.setattr(
        mod.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(**kwargs, transport=httpx.MockTransport(handle)),
    )
    return requests


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    """Nomes resolvidos no teste, sem consultar a rede."""
    names = {"exemplo.org": ["93.184.215.14"]}

    async def resolve(_loop, host, port, **_kwargs):
        return [(2, 1, 6, "", (address, port)) for address in names.get(host, [host])]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolve)
    return names


def _run(**kwargs):
    return asyncio.run(mod.web_extract_tool(**kwargs))


def test_extrai_texto_e_titulo_ignorando_script_e_style(monkeypatch):
    upstream(monkeypatch, PAGE)
    result = _run(url="https://exemplo.org/guia")

    assert result["status"] == "ok"
    assert result["title"] == "Guia & Manual"
    assert "alert(1)" not in result["content"]
    assert "Primeiro parágrafo com negrito." in result["content"]
    assert "Título" in result["content"]


def test_html_to_text_trata_bloco_e_paragrafo_como_quebra(tmp_path):
    pagina = "<div><p>A</p><p>B</p><span>C <b>D</b></span></div>"
    texto, titulo = mod.html_to_text(pagina)
    assert titulo is None
    linhas = [linha for linha in texto.splitlines() if linha.strip()]
    assert "A" in "\n".join(linhas)
    assert "B" in "\n".join(linhas)
    assert "C D" in "\n".join(linhas)


def test_status_nao_200_e_unavailable(monkeypatch):
    upstream(monkeypatch, "erro", status=503)
    result = _run(url="https://exemplo.org/queda")
    assert result["status"] == "unavailable"
    assert result.get("error")


def test_resposta_nao_html_e_unavailable(monkeypatch):
    upstream(monkeypatch, '{"json": true}', content_type="application/json")
    result = _run(url="https://exemplo.org/api")
    assert result["status"] == "unavailable"
    assert result.get("error")


def test_corpo_grande_demais_e_unavailable(monkeypatch):
    upstream(monkeypatch, "<p>" + "x" * 1_200_000 + "</p>")
    result = _run(url="https://exemplo.org/lista")
    assert result["status"] == "unavailable"
    assert result.get("error")


def test_limite_de_caracteres_trunca_e_sinaliza(monkeypatch):
    upstream(monkeypatch, "<p>" + "palavra " * 1000 + "</p>")
    result = _run(url="https://exemplo.org/fonte", max_chars=200)
    assert result["status"] == "ok"
    assert result["truncated"] is True
    assert len(result["content"]) <= 200


def test_pagina_sem_texto_e_unavailable(monkeypatch):
    upstream(monkeypatch, "<html><head></head><body><!-- vazio --></body></html>")
    result = _run(url="https://exemplo.org/vazio")
    assert result["status"] == "unavailable"
    assert result.get("error")


@pytest.mark.parametrize("url", ["ftp://exemplo.org/x", "not a url", ""])
def test_url_invalida_nao_envia_requisicao(monkeypatch, url):
    requests = upstream(monkeypatch, PAGE)
    result = _run(url=url)
    assert result["status"] == "invalid_arguments"
    assert result.get("error")
    assert requests == []


@pytest.mark.parametrize("chars", [50, 100_000, "5", 3.5])
def test_max_chars_invalido_e_recusado(monkeypatch, chars):
    requests = upstream(monkeypatch, PAGE)
    result = _run(url="https://exemplo.org/x", max_chars=chars)
    assert result["status"] == "invalid_arguments"
    assert requests == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.8",
        "172.18.0.2",
        "192.168.15.7",
        "100.87.25.101",
        "169.254.169.254",
        "0.0.0.0",  # noqa: S104 — endereço recusado, nada escuta nele
        "::1",
        "fd7a:115c:a1e0::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
    ],
)
def test_rede_interna_nao_recebe_requisicao(monkeypatch, dns, address):
    requests = upstream(monkeypatch, PAGE)
    dns["interno.exemplo"] = [address]
    result = _run(url="http://interno.exemplo/api")
    assert result["status"] == "unavailable"
    assert requests == []


def test_nome_com_um_endereco_interno_entre_publicos_e_recusado(monkeypatch, dns):
    requests = upstream(monkeypatch, PAGE)
    dns["misto.exemplo"] = ["93.184.215.14", "127.0.0.1"]
    assert _run(url="https://misto.exemplo/")["status"] == "unavailable"
    assert requests == []


def redirecting(monkeypatch, location):
    real_client = httpx.AsyncClient
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/inicio":
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text=PAGE, headers={"Content-Type": "text/html"})

    monkeypatch.setattr(
        mod.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(**kwargs, transport=httpx.MockTransport(handle)),
    )
    return requests


@pytest.mark.parametrize("location", ["http://127.0.0.1:9119/api/config", "file:///etc/passwd"])
def test_redirecionamento_para_fora_da_internet_publica_e_recusado(monkeypatch, location):
    requests = redirecting(monkeypatch, location)
    assert _run(url="https://exemplo.org/inicio")["status"] == "unavailable"
    assert len(requests) == 1


def test_redirecionamento_publico_e_seguido_no_ip_conferido(monkeypatch):
    requests = redirecting(monkeypatch, "/destino")
    assert _run(url="https://exemplo.org/inicio")["status"] == "ok"
    assert [request.url.host for request in requests] == ["93.184.215.14"] * 2
    assert requests[1].headers["host"] == "exemplo.org"
    assert requests[1].extensions["sni_hostname"] == "exemplo.org"


def test_redirecionamento_sem_fim_e_interrompido(monkeypatch):
    requests = redirecting(monkeypatch, "/inicio")
    assert _run(url="https://exemplo.org/inicio")["status"] == "unavailable"
    assert len(requests) == mod.MAX_REDIRECTS + 1


def scripted(monkeypatch, handle):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        mod.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(**kwargs, transport=httpx.MockTransport(handle)),
    )


def test_endereco_fora_do_ar_passa_ao_proximo(monkeypatch, dns):
    dns["exemplo.org"] = ["93.184.215.14", "93.184.215.15"]
    tried = []

    def handle(request):
        tried.append(request.url.host)
        if len(tried) == 1:
            raise httpx.ConnectError("recusado")
        return httpx.Response(200, text=PAGE, headers={"Content-Type": "text/html"})

    scripted(monkeypatch, handle)
    assert _run(url="https://exemplo.org/")["status"] == "ok"
    assert tried == dns["exemplo.org"]


def test_cookie_de_um_site_nao_vai_para_outro_no_mesmo_ip(monkeypatch, dns):
    dns["outro.exemplo"] = dns["exemplo.org"]
    received = []

    def handle(request):
        received.append(request.headers.get("cookie"))
        if request.headers["host"] == "exemplo.org":
            headers = {"Location": "https://outro.exemplo/", "Set-Cookie": "sessao=1; Path=/"}
            return httpx.Response(302, headers=headers)
        return httpx.Response(200, text=PAGE, headers={"Content-Type": "text/html"})

    scripted(monkeypatch, handle)
    assert _run(url="https://exemplo.org/")["status"] == "ok"
    assert received == [None, None]


def test_dominio_internacional_e_resolvido_com_o_mesmo_nome_enviado(monkeypatch, dns):
    requests = upstream(monkeypatch, PAGE)
    dns["xn--fa-hia.exemplo"] = ["93.184.215.14"]
    assert _run(url="https://faß.exemplo/")["status"] == "ok"
    assert requests[0].headers["host"] == "xn--fa-hia.exemplo"

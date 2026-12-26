"""Servidor MCP que só descreve as ferramentas do Kairos ao Claude Code.

O Claude Code precisa de um servidor para conhecer uma ferramenta. Este lê as
descrições de um arquivo e recusa qualquer execução: quem executa, com as
aprovações de sempre, é o Kairos.
"""

from __future__ import annotations

import json
import sys


def answer(message: dict, tools: list) -> dict | None:
    if "id" not in message:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    method = message.get("method")
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion", "2025-06-18")
        reply["result"] = {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "kairos", "version": "1"},
        }
    elif method == "tools/list":
        reply["result"] = {"tools": tools}
    elif method == "ping":
        reply["result"] = {}
    else:
        reply["error"] = {"code": -32601, "message": "não executado aqui"}
    return reply


def main(path: str) -> None:
    with open(path, encoding="utf-8") as source:
        tools = json.load(source)
    for line in sys.stdin:
        reply = answer(json.loads(line), tools)
        if reply is not None:
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])

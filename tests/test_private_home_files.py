"""Ferramentas de arquivo não alcançam o texto pessoal nem os segredos do home."""

import asyncio
import os

import pytest

from kairos_tools import workspace as fs
from kairos_tools.builtin import list_dir_tool, read_file_tool, write_file_tool
from kairos_tools.file_search import search_files_tool


@pytest.fixture(params=["livre", "workspace"])
def home(request, tmp_path, monkeypatch):
    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    (tmp_path / "about-me.json").write_text("segredo pessoal", encoding="utf-8")
    (tmp_path / "notas.txt").write_text("segredo de exemplo", encoding="utf-8")
    with fs.workspace_scope(tmp_path if request.param == "workspace" else None):
        yield tmp_path


def refused(call):
    """Recusa por exceção ou por erro declarado; devolve o texto para inspeção."""
    try:
        result = asyncio.run(call)
    except fs.WorkspaceDenied as error:
        return str(error)
    assert "error" in result
    return str(result)


def test_leitura_escrita_e_links_sao_recusados(home):
    private = home / "about-me.json"
    (home / "atalho").symlink_to(private)
    os.link(private, home / "copia")
    for path in (private, home / "x/../about-me.json", home / "atalho", home / "copia"):
        assert "segredo pessoal" not in refused(read_file_tool(str(path)))
        refused(write_file_tool(str(path), "trocado"))
    assert private.read_text(encoding="utf-8") == "segredo pessoal"


def test_ferramenta_nao_cria_o_arquivo_que_ainda_nao_existe(home):
    (home / "about-me.json").unlink()
    refused(write_file_tool(str(home / "about-me.json"), "{}"))
    assert not (home / "about-me.json").exists()


def test_busca_e_listagem_mostram_so_o_que_nao_e_privado(home):
    found = asyncio.run(search_files_tool(pattern="segredo", target="content", path=str(home)))
    assert "de exemplo" in str(found)
    assert "pessoal" not in str(found)
    listed = asyncio.run(list_dir_tool(str(home)))
    names = {item["name"] for item in listed["entries"]}
    assert "notas.txt" in names
    assert "about-me.json" not in names

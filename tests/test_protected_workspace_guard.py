import json
import os
import time
from types import SimpleNamespace

import pytest
from test_cli_tools import install as cli_install
from test_web_protected_chat import SESSION
from test_web_protected_chat import site as protected_site

from kairos_cli.main import main
from kairos_providers import CanonicalToolCall
from kairos_state.repositories.chat_approvals import ChatApprovalDenied
from kairos_tools import workspace
from kairos_tools.builtin import register_builtin_tools
from kairos_tools.registry import ToolRegistry
from kairos_web import server

_INVENTORY = "KAIROS_PROTECTED_WORKSPACE_INVENTORY"
install = cli_install
site = protected_site


@pytest.fixture
def guard(site, tmp_path, monkeypatch):
    _, target, _, _ = site
    registered = server.app.state.protected_chat.flow.binding(SESSION).target.root
    observed = registered.stat()
    manifest = tmp_path / "inventory.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "directories": [
                    {
                        "path": str(registered),
                        "device": observed.st_dev,
                        "inode": observed.st_ino,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manifest.chmod(0o444)
    monkeypatch.setenv(_INVENTORY, str(manifest))
    monkeypatch.setenv("KAIROS_ALLOW_TOOLS_IN_TESTS", "1")
    fstatvfs = os.fstatvfs

    def mounted_readonly(fd):
        if os.fstat(fd).st_ino == manifest.stat().st_ino:
            return SimpleNamespace(f_flag=os.ST_RDONLY)
        return fstatvfs(fd)

    monkeypatch.setattr(os, "fstatvfs", mounted_readonly)
    registry = ToolRegistry()
    register_builtin_tools(registry)
    return target, manifest, registry


def test_registry_recusa_raiz_cadastrada_e_preserva_workspace_legado(guard, tmp_path):
    target, _, registry = guard
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    with workspace.workspace_scope(legacy):
        result = registry.dispatch("write_file", {"path": target.name, "content": "controle"})
    assert result["success"] is True
    assert (legacy / target.name).read_text() == "controle"

    with pytest.raises(workspace.WorkspaceDenied), workspace.workspace_scope(target.parent):
        registry.dispatch("write_file", {"path": target.name, "content": "fixture"})
    assert not target.exists()


def test_cli_recusa_raiz_cadastrada_mesmo_com_permissao_legada(guard, install):
    target, _, _ = guard
    gateway = install(
        CanonicalToolCall(
            "fixture", "write_file", json.dumps({"path": target.name, "content": "fixture"})
        )
    )
    status = main(
        [
            "run",
            "--session",
            "legacy-acceptance",
            "--tools",
            "--workspace",
            str(target.parent),
            "--allow-tool",
            "write_file",
            "Teste de recusa da raiz cadastrada",
        ]
    )
    assert status != 0
    assert not target.exists()
    assert not gateway.requests


def test_diretorio_movido_ainda_e_recusado_pelo_inode(guard, tmp_path):
    target, _, registry = guard
    before = target.parent.stat()
    alternate = target.parent.rename(tmp_path / "alternate")
    after = alternate.stat()
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    result = registry.dispatch(
        "write_file", {"path": str(alternate / "novo" / target.name), "content": "fixture"}
    )
    assert "error" in result
    assert not (alternate / "novo").exists()


def test_inventario_indisponivel_fecha_escrita_sem_criar_diretorio(guard, tmp_path):
    _, manifest, registry = guard
    manifest.unlink()
    folder = tmp_path / "outro"
    result = registry.dispatch(
        "write_file", {"path": str(folder / "arquivo.txt"), "content": "fixture"}
    )
    assert "error" in result
    assert not folder.exists()


def test_workspace_ancestral_recusa_criacao_na_raiz_cadastrada(guard, tmp_path):
    target, _, registry = guard
    with workspace.workspace_scope(tmp_path):
        denied = registry.dispatch(
            "write_file", {"path": str(target.parent / "novo" / target.name), "content": "fixture"}
        )
    assert "error" in denied
    assert not (target.parent / "novo").exists()


def test_patch_em_lote_recusa_destino_protegido_antes_de_editar(guard, tmp_path):
    target, _, registry = guard
    legacy = tmp_path / "legacy.txt"
    legacy.write_text("original\n")
    target.write_text("original\n")
    blocks = [
        f"<<<<<<< SEARCH {file}\noriginal\n=======\neditado\n>>>>>>> REPLACE\n"
        for file in (legacy, target)
    ]
    denied = registry.dispatch("patch", {"mode": "patch", "patch": "".join(blocks)})
    assert denied["error"].startswith("WorkspaceDenied:")
    assert legacy.read_text() == target.read_text() == "original\n"

    allowed = registry.dispatch("patch", {"mode": "patch", "patch": blocks[0]})
    assert allowed["applied"] == 1
    assert legacy.read_text() == "editado\n"


@pytest.mark.parametrize("tool", ["write_file", "edit_file", "patch"])
def test_registry_recusa_override_de_escrita_fora_de_workspace(guard, tool):
    target, _, registry = guard
    dispatches = []

    def override(**kwargs):
        dispatches.append(kwargs)
        return {"success": True}

    registry.apply_plugin_override(tool, override, plugin="fixture", generation=1)
    denied = registry.dispatch(tool, {"path": str(target)})
    assert denied["status"] == "denied"
    assert not dispatches


def test_executor_vincula_identidade_do_inventario(guard):
    target, manifest, _ = guard
    writer = server.app.state.protected_chat.flow.writer
    verified = writer.register(SESSION, target.parent, target.name, expires_at=time.time() + 60)
    assert verified.directory[:2] == (target.parent.stat().st_dev, target.parent.stat().st_ino)

    document = json.loads(manifest.read_bytes())
    document["directories"][0]["inode"] += 1
    manifest.chmod(0o644)
    manifest.write_text(json.dumps(document), encoding="utf-8")
    manifest.chmod(0o444)
    with pytest.raises(ChatApprovalDenied):
        writer.register(SESSION, target.parent, target.name, expires_at=time.time() + 60)
    assert not target.exists()


@pytest.mark.parametrize("malformed", ["", '{"version":1,"directories":"catalog"}'])
def test_inventario_malformado_recusa_escrita(guard, tmp_path, malformed):
    _, manifest, registry = guard
    manifest.chmod(0o644)
    manifest.write_text(malformed, encoding="utf-8")
    manifest.chmod(0o444)
    target = tmp_path / "novo.txt"
    result = registry.dispatch("write_file", {"path": str(target), "content": "fixture"})
    assert "error" in result
    assert not target.exists()


def test_inventario_em_mount_gravavel_recusa_escrita(tmp_path, monkeypatch):
    manifest = tmp_path / "inventory.json"
    manifest.write_text('{"version":1,"directories":[]}', encoding="utf-8")
    manifest.chmod(0o444)
    monkeypatch.setenv(_INVENTORY, str(manifest))
    monkeypatch.setenv("KAIROS_ALLOW_TOOLS_IN_TESTS", "1")
    registry = ToolRegistry()
    register_builtin_tools(registry)
    target = tmp_path / "novo.txt"
    result = registry.dispatch("write_file", {"path": str(target), "content": "fixture"})
    assert "error" in result
    assert not target.exists()

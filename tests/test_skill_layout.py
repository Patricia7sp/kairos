"""Skills em categorias são lidas como as planas, e desligar tem efeito."""

import json

import pytest
from test_skill_runtime import skill_text, write_skill

from kairos_skills.catalog import SkillCatalogError, catalog_asset
from kairos_skills.catalog_io import capture_optional_skill_catalog, capture_skill_catalog
from kairos_skills.catalog_io import read_catalog_asset as read_asset
from kairos_skills.runtime import SkillSelectionError, load_selected_skills


def install(home, path, body="Procedimento fictício."):
    return write_skill(home, path, skill_text(path.rsplit("/", 1)[-1], body))


def disable(home, *ids):
    (home / "skills-disabled.json").write_text(json.dumps(ids), encoding="utf-8")


def names(snapshot):
    return [entry.name for entry in snapshot.entries]


def test_plana_categoria_e_grupo_entram_no_mesmo_catalogo(tmp_path):
    install(tmp_path, "plana")
    install(tmp_path, "github/revisar-pr", "corpo da categoria")
    grupo = install(tmp_path, "mlops/treino/ajuste-fino")
    (grupo.parent / "references").mkdir()
    (grupo.parent / "references/guia.md").write_text("guia fictício", encoding="utf-8")
    (tmp_path / "skills/github/DESCRIPTION.md").write_text("só descreve", encoding="utf-8")

    snapshot = capture_skill_catalog(tmp_path)

    assert names(snapshot) == ["ajuste-fino", "plana", "revisar-pr"]
    assert snapshot.omitted_skills == 0
    assert "corpo da categoria" in read_asset(tmp_path, catalog_asset(snapshot, "revisar-pr"))
    reference = catalog_asset(snapshot, "ajuste-fino", "references/guia.md")
    assert read_asset(tmp_path, reference) == "guia fictício"
    assert load_selected_skills(tmp_path, ["revisar-pr"])[0].text.endswith("corpo da categoria\n")


def test_desligada_sai_do_catalogo_pelo_identificador_da_tela(tmp_path):
    install(tmp_path, "github/revisar-pr")
    install(tmp_path, "github/abrir-issue")
    disable(tmp_path, "github/revisar-pr")
    assert names(capture_skill_catalog(tmp_path)) == ["abrir-issue"]
    disable(tmp_path, "github/revisar-pr", "github/abrir-issue")
    assert capture_optional_skill_catalog(tmp_path) is None


@pytest.mark.parametrize("raw", ["{", '{"a": 1}', "[1]"])
def test_preferencia_ilegivel_nao_religa_skills(tmp_path, raw):
    install(tmp_path, "github/revisar-pr")
    (tmp_path / "skills-disabled.json").write_text(raw, encoding="utf-8")
    with pytest.raises(SkillCatalogError, match="Preferências"):
        capture_optional_skill_catalog(tmp_path)


def test_nome_repetido_so_e_escolhido_sem_ambiguidade(tmp_path):
    install(tmp_path, "a/igual", "da categoria a")
    install(tmp_path, "b/igual", "da categoria b")
    install(tmp_path, "outra")
    ambiguous = capture_skill_catalog(tmp_path)
    assert names(ambiguous) == ["outra"]
    assert ambiguous.omitted_skills == 2
    with pytest.raises(SkillSelectionError, match="mais de uma categoria"):
        load_selected_skills(tmp_path, ["igual"])

    # Com uma desligada resta uma só, e é o corpo dela que o modelo lê.
    disable(tmp_path, "a/igual")
    snapshot = capture_skill_catalog(tmp_path)
    assert "da categoria b" in read_asset(tmp_path, catalog_asset(snapshot, "igual"))

    (tmp_path / "skills-disabled.json").unlink()
    install(tmp_path, "igual", "a plana")
    flat = capture_skill_catalog(tmp_path)
    assert "a plana" in read_asset(tmp_path, catalog_asset(flat, "igual"))


def test_link_em_categoria_nao_e_seguido(tmp_path):
    outside = tmp_path / "fora"
    install(outside, "github/segredo")
    install(tmp_path, "plana")
    (tmp_path / "skills/github").symlink_to(outside / "skills/github", target_is_directory=True)
    (tmp_path / "skills/dev").mkdir()
    (tmp_path / "skills/dev/segredo").symlink_to(
        outside / "skills/github/segredo", target_is_directory=True
    )
    snapshot = capture_skill_catalog(tmp_path)
    assert names(snapshot) == ["plana"]
    assert snapshot.omitted_skills == 2


def test_corpo_trocado_depois_do_anuncio_e_recusado(tmp_path):
    path = install(tmp_path, "github/revisar-pr")
    asset = catalog_asset(capture_skill_catalog(tmp_path), "revisar-pr")
    path.write_text(skill_text("revisar-pr", "outro corpo"), encoding="utf-8")
    with pytest.raises(SkillCatalogError):
        read_asset(tmp_path, asset)

"""Exercita o preparo do contexto com um repositório Git descartável."""

import shutil
import subprocess
import tarfile
from pathlib import Path


def test_devcontainer_empacota_apenas_fontes_do_commit(tmp_path):
    setup = Path(__file__).resolve().parents[1] / ".devcontainer" / "prepare.sh"
    dev = tmp_path / ".devcontainer"
    dev.mkdir()
    shutil.copyfile(setup, dev / "prepare.sh")
    web = tmp_path / "web"
    web.mkdir()
    source = web / "index.html"
    source.write_bytes(b"publicado")
    for filename in (".npmrc", "local.key", "local.pem", ".env.live", "local.sqlite", "local.db"):
        (web / filename).write_bytes(b"fixture")

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    git("add", "web")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@example.org",
        "commit",
        "--no-gpg-sign",
        "-qm",
        "base",
    )
    source.write_bytes(b"local")
    (web / "extra.json").write_bytes(b"nao versionado")
    subprocess.run(["bash", ".devcontainer/prepare.sh"], cwd=tmp_path, check=True)
    with tarfile.open(dev / "source.tar") as archive:
        assert [item.name for item in archive if item.isfile()] == ["web/index.html"]
        assert archive.extractfile("web/index.html").read() == b"publicado"

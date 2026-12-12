"""Exercita o preparo do contexto com um repositório Git descartável."""

import os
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
    excluded = [
        ".env.live",
        "web/.npmrc",
        "web/local.key",
        "web/local.pem",
        "web/local.sqlite",
        "web/local.db",
        "web/node_modules/lib/index.js",
        ".venv/bin/python",
        ".superpowers/notes/note.md",
    ]
    for filename in excluded:
        path = tmp_path / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")

    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, env=env, text=True)

    git("init", "-q")
    git("add", "-f", "web/index.html", *excluded)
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
    tracked = git("ls-tree", "-r", "--name-only", "HEAD").splitlines()
    assert set(excluded).issubset(tracked)
    source.write_bytes(b"local")
    (web / "extra.json").write_bytes(b"nao versionado")
    subprocess.run(["bash", ".devcontainer/prepare.sh"], cwd=tmp_path, env=env, check=True)
    with tarfile.open(dev / "source.tar") as archive:
        assert [item.name for item in archive if item.isfile()] == ["web/index.html"]
        assert archive.extractfile("web/index.html").read() == b"publicado"

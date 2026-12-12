"""Executa o manifesto V0 sem autorizar promoção."""

import json
import platform
import shutil
import subprocess
import sys

from kairos_evals.phase2 import load_manifest, run_scenario


def main():
    manifest = load_manifest()
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git indisponível; revisão não atestada")
    sha = subprocess.check_output([git, "rev-parse", "HEAD"], text=True).strip()  # noqa: S603
    dirty = bool(subprocess.check_output([git, "status", "--porcelain"], text=True).strip())  # noqa: S603
    results = [run_scenario(case) for case in manifest["scenarios"]]
    print(
        json.dumps(
            {
                "sha": sha,
                "dirty": dirty,
                "python": platform.python_version(),
                "platform": platform.platform(),
                "backend": "local determinístico; sem modelo",
                "manifest_version": manifest["version"],
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return int(any(result["status"] in {"failed", "harness_error"} for result in results))


if __name__ == "__main__":
    sys.exit(main())

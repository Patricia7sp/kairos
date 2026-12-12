"""Executa o manifesto V0 sem autorizar promoção."""

import argparse
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from kairos_evals.phase2 import (
    compare_reports_with_reason,
    load_manifest,
    manifest_hash,
    run_scenario,
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    manifest = load_manifest()
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git indisponível; revisão não atestada")
    root = Path(__file__).resolve().parents[1]
    sha = subprocess.check_output([git, "rev-parse", "HEAD"], text=True, cwd=root).strip()  # noqa: S603
    dirty = bool(
        subprocess.check_output([git, "status", "--porcelain"], text=True, cwd=root).strip()  # noqa: S603
    )
    results = [run_scenario(case) for case in manifest["scenarios"]]
    conclusive = all(result["status"] == "passed" for result in results)
    report = {
        "sha": sha,
        "dirty": dirty,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "backend": "local determinístico; sem modelo",
        "manifest_version": manifest["version"],
        "manifest_sha256": manifest_hash(manifest),
        "conclusive": conclusive,
        "results": results,
    }
    if args.compare:
        try:
            baseline = json.loads(args.compare.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            verdict, reason = "inconclusive", "baseline inacessível ou inválido"
        else:
            verdict, reason = compare_reports_with_reason(manifest, baseline, report)
        print(json.dumps({"verdict": verdict, "reason": reason}, ensure_ascii=False))
        return {"passed": 0, "failed": 1, "inconclusive": 3}[verdict]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if any(result["status"] in {"failed", "harness_error"} for result in results):
        return 1
    return 0 if conclusive else 3


if __name__ == "__main__":
    sys.exit(main())

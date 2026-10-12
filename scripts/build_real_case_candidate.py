"""Package a local review candidate; never installs it or assumes live baselines."""

import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDITIONS = (
    "src/huahai_iot_admin/real_cases.py",
    "src/huahai_iot_admin/real_case_engine.py",
    "src/huahai_iot_admin/pathogen_knowledge.py",
    "src/huahai_iot_admin/data/pathogen_knowledge.json",
    "src/huahai_iot/real_case_worker.py",
    "sql/postgresql/migrations/026_real_pond_case_chain.sql",
    "sql/postgresql/migrations/027_multi_active_aquaculture_batches.sql",
    "deploy/real-cases/huahai-real-case-worker.service",
    "deploy/real-cases/README.md",
    "docs/REAL_POND_CASE_CHAIN_20261009.md",
    "docs/REAL_POND_CASE_CHAIN_PLAN_20261009.md",
    "docs/NITROGEN_KNOWLEDGE_20261011.md",
)
INTEGRATION = (
    "src/huahai_iot_admin/api.py",
    "src/huahai_iot_admin/production.py",
    "src/huahai_iot_admin/phase3_repository.py",
    "src/huahai_iot/catalog.py",
    "pyproject.toml",
)


def build():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    if git("status", "--porcelain").strip():
        raise RuntimeError("COMMITTED_CLEAN_CANDIDATE_REQUIRED")
    sha = git("rev-parse", "HEAD").decode().strip()
    subprocess.run(["npm", "--prefix", str(ROOT / "admin-web"), "run", "build:api"], cwd=ROOT, check=True)
    if git("status", "--porcelain").strip() or git("rev-parse", "HEAD").decode().strip() != sha:
        raise RuntimeError("SOURCE_CHANGED_DURING_FRONTEND_BUILD")
    out = ROOT / "release" / ("real-pond-case-chain-" + sha[:12])
    if out.exists():
        raise RuntimeError("FRESH_OUTPUT_REQUIRED")
    out.mkdir(parents=True)
    for relative in ADDITIONS:
        dest = out / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, dest)
    baseline = "e34a94d"
    (out / "integration.patch").write_bytes(git("diff", baseline, sha, "--", *INTEGRATION))
    if not (ROOT / "admin-web/dist/api/index.html").is_file():
        raise RuntimeError("API_FRONTEND_BUILD_REQUIRED")
    shutil.copytree(ROOT / "admin-web/dist/api", out / "frontend")
    records = {
        p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(out.rglob("*"))
        if p.is_file()
    }
    manifest = {
        "candidate_sha": sha,
        "local_integration_baseline": baseline,
        "frontend_build_sha": sha,
        "production_installable": False,
        "production_before_hashes": "UNVERIFIED",
        "reason": "Live backend overlays require exact semantic integration before deployment.",
        "files": records,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    archive = out.with_suffix(".tar.gz")
    with tarfile.open(archive, "w:gz") as package:
        for file in sorted(out.rglob("*")):
            if file.is_file():
                package.add(file, arcname=file.relative_to(out).as_posix())
    # Reopen and verify every packaged payload against the review manifest.
    with tarfile.open(archive) as package:
        for name, digest in records.items():
            assert hashlib.sha256(package.extractfile(name).read()).hexdigest() == digest
    print(
        json.dumps(
            {
                "candidate_sha": sha,
                "archive": str(archive),
                "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "files": len(records),
                "production_installable": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    build()

import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[2]
PLATFORMS = [f"manylinux_2_{minor}_x86_64" for minor in range(5, 35)] + [
    "manylinux1_x86_64", "manylinux2014_x86_64"
]
SUPPORTED_TAGS = set(cpython_tags((3, 12), platforms=PLATFORMS)) | set(
    compatible_tags((3, 12), interpreter="cp312", platforms=PLATFORMS)
)


def validate_manifest_entry(filename: str, digest: str, url: str) -> tuple[str, str, str]:
    name, version, _, tags = parse_wheel_filename(filename)
    parsed = urlsplit(url)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert parsed.scheme == "https" and parsed.netloc == "files.pythonhosted.org"
    assert not parsed.query and not parsed.fragment and parsed.path.rsplit("/", 1)[-1] == filename
    assert tags & SUPPORTED_TAGS
    return canonicalize_name(name), str(version), digest


def test_report_runtime_candidate_keeps_core_pins():
    core = {}
    for line in (ROOT / "deploy/requirements-runtime.lock").read_text().splitlines():
        if line and not line.startswith("#"):
            name, version = line.split("==")
            core[canonicalize_name(name)] = version

    candidates = {}
    for line in (ROOT / "deploy/farm/requirements-report-runtime.candidate.lock").read_text().splitlines():
        pin, digest = line.split(" --hash=sha256:")
        name, version = pin.split("==")
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert canonicalize_name(name) not in candidates
        candidates[canonicalize_name(name)] = (version, digest)

    assert all(candidates[name][0] == version for name, version in core.items())
    assert candidates["cryptography"][0] == "50.0.2"
    assert candidates["pillow"][0] == "13.0.0"
    assert candidates["pypdf"][0] == "6.21.4"

    manifest = {}
    for line in (ROOT / "deploy/farm/report-runtime-wheelhouse.candidate.tsv").read_text().splitlines():
        filename, digest, url = line.split("\t")
        name, version, digest = validate_manifest_entry(filename, digest, url)
        assert name not in manifest
        manifest[name] = (version, digest)

    assert manifest == candidates


def test_core_wheelhouse_manifest_matches_runtime_lock():
    """主机上的轮子按这份清单取：版本要和运行锁一样，同一个包和报告候选用同一个轮子。"""
    core = dict(
        (canonicalize_name(name), version)
        for name, version in (
            line.split("==")
            for line in (ROOT / "deploy/requirements-runtime.lock").read_text().splitlines()
            if line and not line.startswith("#")
        )
    )
    candidate = set((ROOT / "deploy/farm/report-runtime-wheelhouse.candidate.tsv").read_text().splitlines())
    manifest = {}
    for line in (ROOT / "deploy/runtime-wheelhouse-manifest.tsv").read_text().splitlines():
        name, version, _ = validate_manifest_entry(*line.split("\t"))
        assert name not in manifest and line in candidate
        manifest[name] = version
    assert manifest == core


def test_development_lock_contains_the_exact_deployed_runtime_wheels():
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    for line in (ROOT / "deploy/farm/report-runtime-wheelhouse.candidate.tsv").read_text().splitlines():
        filename, digest, url = line.split("\t")
        name, version, digest = validate_manifest_entry(filename, digest, url)
        if name in {"setuptools", "wheel"}:
            continue
        package = next(p for p in packages
                       if canonicalize_name(p["name"]) == name and p["version"] == version)
        assert any(w["url"] == url and w["hash"] == "sha256:" + digest for w in package["wheels"])


@pytest.mark.parametrize(
    ("filename", "digest", "url"),
    [
        ("cffi-2.1.1-cp312-cp312-manylinux_2_17_x86_64.whl", "z" * 64,
         "https://files.pythonhosted.org/cffi-2.1.1-cp312-cp312-manylinux_2_17_x86_64.whl"),
        ("cffi-2.1.1-cp312-cp312-manylinux_2_17_x86_64.whl", "a" * 64,
         "https://files.pythonhosted.org/other.whl"),
        ("cffi-2.1.1-cp312-cp312-manylinux_2_17_aarch64.whl", "a" * 64,
         "https://files.pythonhosted.org/cffi-2.1.1-cp312-cp312-manylinux_2_17_aarch64.whl"),
        ("cffi-2.1.1-cp312-cp312-musllinux_1_2_x86_64.whl", "a" * 64,
         "https://files.pythonhosted.org/cffi-2.1.1-cp312-cp312-musllinux_1_2_x86_64.whl"),
        ("cffi-2.1.1-cp313-cp313-manylinux_2_17_x86_64.whl", "a" * 64,
         "https://files.pythonhosted.org/cffi-2.1.1-cp313-cp313-manylinux_2_17_x86_64.whl"),
        ("cffi-2.1.1-cp312-cp312-manylinux_2_35_x86_64.whl", "a" * 64,
         "https://files.pythonhosted.org/cffi-2.1.1-cp312-cp312-manylinux_2_35_x86_64.whl"),
        ("cffi-2.1.1-cp312-cp312-manylinux_2_17_x86_64.whl", "a" * 64,
         "https://files.pythonhosted.org.evil.test/cffi-2.1.1-cp312-cp312-manylinux_2_17_x86_64.whl"),
    ],
)
def test_report_runtime_candidate_rejects_invalid_manifest_entry(filename, digest, url):
    with pytest.raises(AssertionError):
        validate_manifest_entry(filename, digest, url)

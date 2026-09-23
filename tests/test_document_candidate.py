import tarfile
from pathlib import Path

import pytest

from scripts.build_document_candidate import build
from scripts.install_sensor_runtime_release import DOCUMENT_PATHS

ROOT = Path(__file__).resolve().parents[1]


def test_candidate_inventory_is_complete_but_not_a_deployment_approval(tmp_path):
    destination = tmp_path / "candidate"
    report = build(ROOT, destination)
    assert report["deployable"] is False
    assert DOCUMENT_PATHS <= report["files"].keys()
    assert any(name.endswith("015_draft_discard.sql") for name in report["files"])
    assert not any(
        "password" in name or name.endswith(".key") or name.endswith(".env") for name in report["files"]
    )
    with tarfile.open(destination / "candidate.tar.gz") as archive:
        assert set(archive.getnames()) == set(report["files"])
        assert all(member.isfile() for member in archive.getmembers())
    with pytest.raises(ValueError, match="DESTINATION_EXISTS"):
        build(ROOT, destination)

"""Local-only tests for the incremental sensor release preflight."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from scripts.sensor_release_preflight import (
    DEFAULT_AQUACULTURE,
    DEFAULT_BASELINE,
    DEFAULT_CANDIDATE,
    PreflightError,
    emit_online_probe,
    load_online_manifest,
    main,
    preflight,
)

ROOT = Path(__file__).resolve().parents[1]
ONLINE_BASELINE = {
    "src/huahai_iot/api.py": "414cb24c281d9bf1204e124409cae812d8bf471a68f1b6551ad9831624822c1c",
    "src/huahai_iot_admin/production.py": "ce3352685232abb3301125397bcc747038cad282cb6602fa50642864aa1fe036",
}
ONLINE_AQUACULTURE = {
    "src/huahai_iot_admin/api.py": "23dea46df19cb5ea924b1945261f11e796a8a389d85a1958e2bd02af097faf1a",
    "src/huahai_iot_admin/postgres_repository.py": (
        "a6c139a5de42d456da7c694a6a16a3e4998a97619ce31035debd308249191c19"
    ),
}


def test_known_online_hashes_are_classified_without_overwrite_plan():
    report = preflight(
        repository=ROOT,
        online_manifest=ONLINE_BASELINE | ONLINE_AQUACULTURE,
    )
    assert report["schema"] == "HUAI-SENSOR-RELEASE-PREFLIGHT-v1"
    assert report["baseline_ref"] == "aa418d981fde49ca92ca7945b192a1475db866df"
    assert report["candidate_ref"] == "5a2951c8d501ab448125b1f2be1944074113de97"
    assert report["changed_path_count"] >= 4
    rows = {item["path"]: item for item in report["files"]}

    assert rows["src/huahai_iot/api.py"]["classification"] == "BASELINE_MATCH"
    assert rows["src/huahai_iot/api.py"]["action"] == "REPLACE"
    assert rows["src/huahai_iot_admin/production.py"]["classification"] == "BASELINE_MATCH"
    assert rows["src/huahai_iot_admin/api.py"]["classification"] == "AQUACULTURE_EXISTING_MATCH"
    assert rows["src/huahai_iot_admin/api.py"]["action"] == "PRESERVE_FOR_MANUAL_MERGE"
    assert rows["src/huahai_iot_admin/api.py"]["known_aquaculture_refs"] == list(DEFAULT_AQUACULTURE)
    assert (
        rows["src/huahai_iot_admin/postgres_repository.py"]["classification"] == "AQUACULTURE_EXISTING_MATCH"
    )
    assert report["safe_to_apply"] is False
    assert any(item.endswith(":PRESERVE_FOR_MANUAL_MERGE") for item in report["blocking_paths"])
    assert any(item.endswith(":BLOCK_UNKNOWN_ONLINE_HASH") for item in report["blocking_paths"])


def test_unknown_online_hash_is_blocked_and_git_tree_is_untouched():
    target = ROOT / "src/huahai_iot/api.py"
    before = target.read_bytes()
    report = preflight(
        repository=ROOT,
        online_manifest={target.relative_to(ROOT).as_posix(): "0" * 64},
    )
    row = next(item for item in report["files"] if item["path"] == target.relative_to(ROOT).as_posix())
    assert row["classification"] == "UNKNOWN_ONLINE_HASH"
    assert row["action"] == "BLOCK_UNKNOWN_ONLINE_HASH"
    assert row["safe_to_apply"] is False
    assert target.read_bytes() == before


def test_candidate_hash_is_a_noop_and_new_candidate_file_can_only_be_created_when_absent(tmp_path):
    target_path = "src/huahai_iot/sensor_configuration.py"
    candidate_bytes = subprocess.check_output(["git", "show", f"{DEFAULT_CANDIDATE}:{target_path}"], cwd=ROOT)
    candidate_sha = hashlib.sha256(candidate_bytes).hexdigest()
    report = preflight(repository=ROOT, online_manifest={target_path: candidate_sha})
    row = next(item for item in report["files"] if item["path"] == target_path)
    assert row["candidate_sha256"] == candidate_sha
    assert row["classification"] == "CANDIDATE_MATCH"
    assert row["action"] == "NOOP"
    assert row["safe_to_replace"] is True

    mirror = tmp_path / "online"
    mirror.mkdir()
    missing_report = preflight(repository=ROOT, online_root=mirror)
    missing = next(item for item in missing_report["files"] if item["path"] == target_path)
    assert missing["classification"] == "NEW_PATH_MISSING_ONLINE"
    assert missing["action"] == "CREATE_NEW"
    assert missing["safe_to_apply"] is True
    assert missing["safe_to_replace"] is False

    (mirror / target_path).parent.mkdir(parents=True)
    (mirror / target_path).write_bytes(candidate_bytes)
    mirrored_report = preflight(repository=ROOT, online_root=mirror)
    mirrored = next(item for item in mirrored_report["files"] if item["path"] == target_path)
    assert mirrored["online_sha256"] == candidate_sha
    assert mirrored["classification"] == "CANDIDATE_MATCH"

    (mirror / target_path).unlink()
    (mirror / target_path).symlink_to(ROOT / target_path)
    with pytest.raises(PreflightError, match="ONLINE_PATH_SYMLINK"):
        preflight(repository=ROOT, online_root=mirror)


def test_online_manifest_is_local_strict_path_to_digest_data(tmp_path):
    manifest = tmp_path / "online.json"
    manifest.write_text(json.dumps({"src/file.py": "a" * 64}), encoding="utf-8")
    assert load_online_manifest(manifest) == {"src/file.py": "a" * 64}

    manifest.write_text(json.dumps({"../secret": "a" * 64}), encoding="utf-8")
    with pytest.raises(PreflightError, match="RELEASE_PATH_INVALID"):
        load_online_manifest(manifest)
    manifest.write_text(json.dumps({"src/file.py": "A" * 64}), encoding="utf-8")
    with pytest.raises(PreflightError, match="ONLINE_HASH_INVALID"):
        load_online_manifest(manifest)
    manifest.write_text(json.dumps({"src/file.py": None}), encoding="utf-8")
    assert load_online_manifest(manifest) == {"src/file.py": None}
    report = preflight(
        repository=ROOT,
        online_manifest={"src/huahai_iot/api.py": None},
    )
    missing = next(item for item in report["files"] if item["path"] == "src/huahai_iot/api.py")
    assert missing["online_hash_provided"] is True
    assert missing["classification"] == "ONLINE_PATH_MISSING"
    assert missing["action"] == "BLOCK_MISSING_ONLINE_PATH"
    manifest.write_text('{"src/file.py":"' + "a" * 64 + '","src/file.py":null}', encoding="utf-8")
    with pytest.raises(PreflightError, match="ONLINE_MANIFEST_AMBIGUOUS"):
        load_online_manifest(manifest)
    manifest.write_text(json.dumps({"src/./file.py": "a" * 64}), encoding="utf-8")
    with pytest.raises(PreflightError, match="RELEASE_PATH_INVALID"):
        load_online_manifest(manifest)


def test_preflight_requires_exact_refs_and_one_local_online_source():
    with pytest.raises(PreflightError, match="ONE_ONLINE_SOURCE_REQUIRED"):
        preflight(repository=ROOT)
    with pytest.raises(PreflightError, match="ONE_ONLINE_SOURCE_REQUIRED"):
        preflight(repository=ROOT, online_root=ROOT, online_manifest={})
    with pytest.raises(PreflightError, match="GIT_OBJECT_UNAVAILABLE"):
        preflight(repository=ROOT, online_manifest={}, candidate_ref="not-a-local-ref")
    assert DEFAULT_BASELINE == "aa418d9"
    assert DEFAULT_CANDIDATE == "5a2951c"


def test_emitted_online_probe_is_small_stdlib_only_and_classifies_local_mirror(tmp_path):
    source = emit_online_probe(repository=ROOT)
    assert len(source.encode("utf-8")) < 24 * 1024
    assert 'ROOT = "/opt/huahai-iot-platform"' in source
    assert "import huahai" not in source
    assert "urllib" not in source and "socket" not in source and "subprocess" not in source
    compile(source, "<online-probe>", "exec")
    metadata: dict[str, object] = {"__name__": "not-main"}
    exec(compile(source, "<online-probe-metadata>", "exec"), metadata)
    records = metadata["RECORDS"]  # type: ignore[assignment]
    assert len(records) == 36
    assert all(item["path"].startswith("src/") for item in records)
    assert all(set(item["aquaculture_sha256"]) == set(DEFAULT_AQUACULTURE) for item in records)

    mirror = tmp_path / "online"
    mirror.mkdir()
    baseline_path = "src/huahai_iot/api.py"
    aqua_path = "src/huahai_iot_admin/api.py"
    unknown_path = "src/huahai_iot/config_control.py"
    missing_new_path = "src/huahai_iot/app_release.py"
    for relative, reference in ((baseline_path, DEFAULT_BASELINE), (aqua_path, "a4cfb09")):
        target = mirror / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.check_output(["git", "show", f"{reference}:{relative}"], cwd=ROOT))
    unknown = mirror / unknown_path
    unknown.parent.mkdir(parents=True, exist_ok=True)
    unknown.write_bytes(b"known path with unknown online content")

    patched = source.replace('ROOT = "/opt/huahai-iot-platform"', f"ROOT = {str(mirror)!r}")
    namespace: dict[str, object] = {"__name__": "not-main"}
    exec(compile(patched, "<online-probe>", "exec"), namespace)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        namespace["main"]()  # type: ignore[index]
    report = json.loads(output.getvalue())
    assert report["safe_to_apply"] is False
    rows = {item["path"]: item for item in report["files"]}
    assert rows[baseline_path] == {
        "path": baseline_path,
        "classification": "BASELINE_MATCH",
        "online_sha256": ONLINE_BASELINE[baseline_path],
    }
    assert rows[aqua_path]["classification"] == "AQUACULTURE_EXISTING_MATCH"
    assert rows[unknown_path]["classification"] == "UNKNOWN_ONLINE_HASH"
    assert rows[unknown_path]["online_sha256"] == hashlib.sha256(unknown.read_bytes()).hexdigest()
    assert rows[missing_new_path]["classification"] == "NEW_PATH_MISSING_ONLINE"


def test_emitted_online_probe_rejects_symlink_and_over_limit_file(tmp_path):
    source = emit_online_probe(repository=ROOT)
    mirror = tmp_path / "online"
    mirror.mkdir()
    relative = "src/huahai_iot/app_release.py"
    target = mirror / relative
    target.parent.mkdir(parents=True)
    target.symlink_to(ROOT / relative)
    patched = source.replace('ROOT = "/opt/huahai-iot-platform"', f"ROOT = {str(mirror)!r}")
    namespace: dict[str, object] = {"__name__": "not-main"}
    exec(compile(patched, "<online-probe>", "exec"), namespace)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        namespace["main"]()  # type: ignore[index]
    rows = {item["path"]: item for item in json.loads(output.getvalue())["files"]}
    assert rows[relative]["classification"] == "ONLINE_PATH_SYMLINK"

    target.unlink()
    target.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        namespace["main"]()  # type: ignore[index]
    rows = {item["path"]: item for item in json.loads(output.getvalue())["files"]}
    assert rows[relative]["classification"] == "ONLINE_FILE_TOO_LARGE"

    target.unlink()
    os.mkfifo(target)
    assert namespace["_inspect"](relative) == ("ONLINE_PATH_NOT_REGULAR", None)


def test_cli_emit_mode_writes_only_probe_source_to_stdout(capsys):
    assert main(["--repository", str(ROOT), "--emit-online-probe"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("#!/usr/bin/env python3\n")
    assert len(output.encode("utf-8")) < 24 * 1024
    assert not output.lstrip().startswith("{")


def test_cli_probe_output_is_new_private_file_and_stdout_is_unchanged(tmp_path, capsys):
    target = tmp_path / "probe.py"
    assert main(["--repository", str(ROOT), "--emit-online-probe", "--probe-output", str(target)]) == 0
    stdout = capsys.readouterr().out
    before = target.read_bytes()
    assert before.decode("utf-8") == stdout
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    assert main(["--repository", str(ROOT), "--emit-online-probe", "--probe-output", str(target)]) == 2
    assert target.read_bytes() == before
    link = tmp_path / "probe-link.py"
    link.symlink_to(target)
    assert main(["--repository", str(ROOT), "--emit-online-probe", "--probe-output", str(link)]) == 2

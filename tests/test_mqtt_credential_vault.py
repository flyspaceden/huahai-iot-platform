"""Credential persistence must precede any external mutation."""

import json
import os
from dataclasses import replace

import pytest
from test_mqtt_identity import desired

from huahai_iot.mqtt_provision_worker import FileCredentialVault


def test_credential_is_stable_and_approval_bound(tmp_path):
    vault = FileCredentialVault(tmp_path / "private")
    approval = desired()
    secret = vault.get_or_create(approval)
    assert vault.get_or_create(approval).value == secret.value
    path = vault.directory / f"{approval.approval_id}.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(vault.directory.glob(".pending-*"))
    with pytest.raises(ValueError, match="frozen approval"):
        vault.get_or_create(replace(approval, node_id="different-node"))


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "wide", "truncated"])
def test_unsafe_existing_credentials_fail_closed(tmp_path, unsafe):
    vault = FileCredentialVault(tmp_path / "private")
    approval = desired()
    path = vault.directory / f"{approval.approval_id}.json"
    if unsafe == "symlink":
        path.symlink_to(tmp_path / "missing")
    else:
        vault.get_or_create(approval)
        if unsafe == "hardlink":
            os.link(path, tmp_path / "copy")
        elif unsafe == "wide":
            path.chmod(0o644)
        else:
            path.write_text("{")
    with pytest.raises((ValueError, OSError, json.JSONDecodeError)):
        vault.get_or_create(approval)


def test_wide_directory_rejected(tmp_path):
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        FileCredentialVault(tmp_path)

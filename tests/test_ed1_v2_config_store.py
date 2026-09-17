import ast
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "firmware/ed1_v2/config_store.py"
spec = importlib.util.spec_from_file_location("config_store", MODULE_PATH)
store_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store_module)


def test_first_commit_round_trips_raw_payload_and_metadata(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    payload = b'{"schema":"HH-CONFIG-v1","revision":1}\nraw\x00bytes'
    assert store.load() is None
    record = store.commit(payload, epoch=4, seq=7)
    assert record["slot"] == 0
    assert record["generation"] == 1
    assert record["epoch"] == 4
    assert record["seq"] == 7
    assert record["length"] == len(payload)
    assert record["sha256"] == hashlib.sha256(payload).hexdigest()
    assert record["payload"] == payload
    assert store.load() == record


def test_alternates_two_slots_and_selects_highest_generation(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    first = store.commit(b"payload-a", 1, 1)
    second = store.commit(b"payload-b", 1, 2)
    third = store.commit(b"payload-c", 1, 3)
    assert (first["slot"], second["slot"], third["slot"]) == (0, 1, 0)
    assert store.load() == third
    assert Path(store._paths[1]).read_bytes() == store_module.encode_record(
        second["generation"], second["epoch"], second["seq"], second["payload"]
    )


def test_sequence_and_epoch_replay_are_rejected_without_mutating_old_record(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    old = store.commit(b"payload-a", 3, 9)
    for epoch, seq, reason in (
        (2, 10, "STALE_CONFIG_EPOCH"),
        (3, 9, "STALE_CONFIG_SEQUENCE"),
        (3, 8, "STALE_CONFIG_SEQUENCE"),
    ):
        with pytest.raises(store_module.ConfigStoreError, match=reason):
            store.commit(b"changed", epoch, seq)
    assert store.load() == old


def test_expected_generation_is_optimistic_concurrency_guard(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    old = store.commit(b"payload-a", 1, 1)
    with pytest.raises(store_module.ConfigStoreError, match="CONFIG_GENERATION_CONFLICT"):
        store.commit(b"payload-b", 1, 2, expected_generation=old["generation"] + 1)
    assert store.load() == old


def test_write_failure_before_rename_preserves_previous_complete_record(tmp_path, monkeypatch):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    old = store.commit(b"payload-a", 1, 1)
    store.commit(b"payload-b", 1, 2)
    old = store.load()

    def fail_rename(source, target):
        raise OSError("simulated power cut before slot switch")

    monkeypatch.setattr(store, "_rename", fail_rename)
    with pytest.raises(OSError, match="power cut"):
        store.commit(b"payload-c", 1, 3)
    assert store.load() == old
    assert not Path(store._temporary_paths[0]).exists()
    assert not Path(store._temporary_paths[1]).exists()


def test_flush_failure_preserves_previous_complete_record(tmp_path, monkeypatch):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    old = store.commit(b"payload-a", 1, 1)

    def fail_fsync(_fd):
        raise OSError("simulated power cut while flushing")

    monkeypatch.setattr(store_module.os, "fsync", fail_fsync)
    with pytest.raises(OSError, match="flushing"):
        store.commit(b"payload-b", 1, 2)
    assert store.load() == old


def test_corrupt_newest_slot_falls_back_to_other_complete_slot(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    older = store.commit(b"payload-a", 1, 1)
    newer = store.commit(b"payload-b", 1, 2)
    path = Path(store._paths[newer["slot"]])
    corrupted = bytearray(path.read_bytes())
    corrupted[-1] ^= 1
    path.write_bytes(corrupted)
    assert store.load() == older


def test_corrupt_both_slots_never_becomes_empty_configuration(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    store.commit(b"payload-a", 1, 1)
    store.commit(b"payload-b", 1, 2)
    for path in store._paths:
        Path(path).write_bytes(b"torn-record")
    with pytest.raises(store_module.ConfigStoreError, match="NO_VALID_CONFIG_RECORD"):
        store.load()


def test_same_generation_conflicting_records_are_rejected(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    record = store.commit(b"payload-a", 1, 1)
    Path(store._paths[1]).write_bytes(
        store_module.encode_record(record["generation"], 1, 2, b"payload-b")
    )
    with pytest.raises(store_module.ConfigStoreError, match="GENERATION_CONFLICT"):
        store.load()


@pytest.mark.parametrize(
    "payload,reason",
    [
        (b"", "EMPTY_PAYLOAD"),
        (bytearray(b"bytes"), "INVALID_PAYLOAD_TYPE"),
        (b"x" * (store_module.MAX_PAYLOAD_BYTES + 1), "PAYLOAD_TOO_LARGE"),
    ],
)
def test_payload_type_and_size_are_strict(tmp_path, payload, reason):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    with pytest.raises(store_module.ConfigStoreError, match=reason):
        store.commit(payload, 1, 1)


@pytest.mark.parametrize("directory", ["", ".", "/", "../escape", "a/../escape", "bad\x00path"])
def test_store_path_is_bounded_to_a_named_directory(directory):
    with pytest.raises(store_module.ConfigStoreError):
        store_module.ConfigStore(directory)


def test_symlinked_state_directory_or_slot_is_not_followed(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(store_module.ConfigStoreError, match="STORE_DIRECTORY_SYMLINK"):
        store_module.ConfigStore(str(link)).load()

    store = store_module.ConfigStore(str(real))
    target = tmp_path / "outside"
    target.write_bytes(b"outside")
    Path(store._paths[0]).symlink_to(target)
    with pytest.raises(store_module.ConfigStoreError, match="NO_VALID_CONFIG_RECORD"):
        store.load()


def test_record_header_has_exact_fields_and_payload_hash(tmp_path):
    store = store_module.ConfigStore(str(tmp_path / "state"))
    payload = b"raw payload\nwith whitespace"
    record = store.commit(payload, 2, 5)
    raw = Path(store._paths[record["slot"]]).read_bytes()
    header = raw[len(b"HHCFGSTORE1\n"):].split(b"\n", 1)[0]
    parsed = json.loads(header)
    assert set(parsed) == {"schema", "generation", "epoch", "seq", "length", "sha256"}
    assert parsed["length"] == len(payload)
    assert parsed["sha256"] == hashlib.sha256(payload).hexdigest()


def test_firmware_store_uses_portable_vendor_api_subset():
    source = (MODULE_PATH).read_text()
    assert "import stat" not in source
    assert "os.makedirs" not in source
    assert ".hexdigest(" not in source
    ast.parse(source)

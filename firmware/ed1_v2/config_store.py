"""Two-record durable configuration store for the ED1 V2 launcher.

The store keeps complete raw configuration payloads in two alternating files.
Each record carries its generation, control epoch/sequence, byte length, and
SHA-256.  A new record is written to a temporary file and renamed over the
inactive slot only after the bytes have been flushed.  A torn write therefore
cannot destroy the other complete record, and a startup never silently turns
corrupt state into an empty configuration.

The directory is supplied by the launcher (normally its private ``state``
directory).  Slot names are fixed; callers cannot select an arbitrary output
path.  No network or device APIs are used here.
"""

import binascii
import hashlib
import json
import os

STORE_SCHEMA = "HH-CONFIG-STORE-v1"
MAX_COUNTER = (1 << 63) - 1
MAX_PAYLOAD_BYTES = 32 * 1024
MAX_HEADER_BYTES = 512
MAX_RECORD_BYTES = len(b"HHCFGSTORE1\n") + MAX_HEADER_BYTES + 1 + MAX_PAYLOAD_BYTES
_MAGIC = b"HHCFGSTORE1\n"
_HEADER_KEYS = frozenset(("schema", "generation", "epoch", "seq", "length", "sha256"))


class ConfigStoreError(ValueError):
    """Stable reason for rejected or unavailable durable configuration state."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # 盒子上的 MicroPython 没有 ValueError.__init__，调用会变成 AttributeError。


StoreError = ConfigStoreError


def _error(reason):
    raise ConfigStoreError(reason)


def _validate_counter(value, field, minimum=0):
    if type(value) is not int:
        _error("INVALID_" + field.upper() + "_TYPE")
    if value < minimum:
        _error("INVALID_" + field.upper())
    if value > MAX_COUNTER:
        _error(field.upper() + "_TOO_LARGE")
    return value


def _validate_directory(directory):
    if type(directory) is not str or not directory or "\x00" in directory:
        _error("INVALID_STORE_DIRECTORY")
    cleaned = directory.rstrip("/")
    if not cleaned or cleaned == ".":
        _error("UNSAFE_STORE_DIRECTORY")
    if any(part == ".." for part in cleaned.split("/")):
        _error("UNSAFE_STORE_DIRECTORY")
    return directory


def _validate_payload(payload):
    if type(payload) is not bytes:
        _error("INVALID_PAYLOAD_TYPE")
    if not payload:
        _error("EMPTY_PAYLOAD")
    if len(payload) > MAX_PAYLOAD_BYTES:
        _error("PAYLOAD_TOO_LARGE")
    return payload


def _digest_hex(payload):
    return binascii.hexlify(hashlib.sha256(payload).digest()).decode("ascii")


def _mode_is_directory(mode):
    return (mode & 0o170000) == 0o040000


def _mode_is_regular(mode):
    return (mode & 0o170000) == 0o100000


def _mode_is_symlink(mode):
    return (mode & 0o170000) == 0o120000


def _path_info(path):
    try:
        return os.lstat(path) if hasattr(os, "lstat") else os.stat(path)
    except OSError as error:
        if _missing(error):
            return None
        raise


def _mkdir_recursive(path):
    if path in ("", "."):
        return
    absolute = path.startswith("/")
    current = "/" if absolute else ""
    for part in path.split("/"):
        if not part:
            continue
        current = (current + part) if current in ("", "/") else (current + "/" + part)
        info = _path_info(current)
        if info is None:
            os.mkdir(current)
        elif _mode_is_symlink(info[0]):
            _error("STORE_DIRECTORY_SYMLINK")
        elif not _mode_is_directory(info[0]):
            _error("STORE_DIRECTORY_NOT_DIRECTORY")


def _validate_digest(value):
    if type(value) is not str or len(value) != 64:
        _error("INVALID_PAYLOAD_SHA256")
    for char in value:
        if char not in "0123456789abcdef":
            _error("INVALID_PAYLOAD_SHA256")
    return value


def _json_load(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _error("DUPLICATE_RECORD_HEADER_KEY")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("ascii"), object_pairs_hook=unique_pairs)
    except TypeError:
        try:
            return json.loads(raw.decode("ascii"))
        except Exception:
            _error("CORRUPT_RECORD")
    except ConfigStoreError:
        raise
    except Exception:
        _error("CORRUPT_RECORD")


def _json_header(generation, epoch, seq, payload):
    raw = (b'{"epoch":' + str(epoch).encode("ascii") +
           b',"generation":' + str(generation).encode("ascii") +
           b',"length":' + str(len(payload)).encode("ascii") +
           b',"seq":' + str(seq).encode("ascii") +
           b',"sha256":"' + _digest_hex(payload).encode("ascii") +
           b'","schema":"' + STORE_SCHEMA.encode("ascii") + b'"}')
    if len(raw) > MAX_HEADER_BYTES:
        _error("RECORD_HEADER_TOO_LARGE")
    return raw


def encode_record(generation, epoch, seq, payload):
    """Encode one bounded complete record without touching the filesystem."""
    generation = _validate_counter(generation, "generation", 1)
    epoch = _validate_counter(epoch, "epoch")
    seq = _validate_counter(seq, "seq")
    payload = _validate_payload(payload)
    return _MAGIC + _json_header(generation, epoch, seq, payload) + b"\n" + payload


def _parse_record(raw, slot):
    if type(raw) is not bytes or len(raw) > MAX_RECORD_BYTES:
        _error("CORRUPT_RECORD")
    if not raw.startswith(_MAGIC):
        _error("CORRUPT_RECORD")
    header_start = len(_MAGIC)
    header_end = raw.find(b"\n", header_start)
    if header_end < 0 or header_end - header_start > MAX_HEADER_BYTES:
        _error("CORRUPT_RECORD")
    header = _json_load(raw[header_start:header_end])
    if type(header) is not dict or set(header.keys()) != _HEADER_KEYS:
        _error("CORRUPT_RECORD_HEADER")
    if header["schema"] != STORE_SCHEMA:
        _error("CORRUPT_RECORD_SCHEMA")
    generation = _validate_counter(header["generation"], "generation", 1)
    epoch = _validate_counter(header["epoch"], "epoch")
    seq = _validate_counter(header["seq"], "seq")
    length = header["length"]
    if type(length) is not int or not 1 <= length <= MAX_PAYLOAD_BYTES:
        _error("CORRUPT_RECORD_LENGTH")
    digest = _validate_digest(header["sha256"])
    payload = raw[header_end + 1:]
    if len(payload) != length:
        _error("CORRUPT_RECORD_LENGTH")
    if _digest_hex(payload) != digest:
        _error("CORRUPT_RECORD_HASH")
    return {
        "slot": slot,
        "generation": generation,
        "epoch": epoch,
        "seq": seq,
        "length": length,
        "sha256": digest,
        "payload": payload,
    }


def _missing(error):
    return bool(error.args) and error.args[0] in (2, "ENOENT", "No such file or directory")


class ConfigStore:
    """Alternating raw-payload store rooted in one launcher-owned directory."""

    def __init__(self, directory):
        self.directory = _validate_directory(directory)
        self._paths = (
            self.directory.rstrip("/") + "/config.a",
            self.directory.rstrip("/") + "/config.b",
        )
        self._temporary_paths = (
            self._paths[0] + ".tmp",
            self._paths[1] + ".tmp",
        )

    def _ensure_directory(self):
        _mkdir_recursive(self.directory)
        info = _path_info(self.directory)
        if info is None or _mode_is_symlink(info[0]):
            _error("STORE_DIRECTORY_SYMLINK")
        if not _mode_is_directory(info[0]):
            _error("STORE_DIRECTORY_NOT_DIRECTORY")

    def _read_slot(self, slot):
        path = self._paths[slot]
        info = _path_info(path)
        if info is None:
            return None, None
        mode = info[0]
        if _mode_is_symlink(mode) or not _mode_is_regular(mode):
            return None, "CORRUPT_RECORD_PATH"
        if info[6] > MAX_RECORD_BYTES:
            return None, "CORRUPT_RECORD"
        try:
            with open(path, "rb") as stream:
                raw = stream.read(MAX_RECORD_BYTES + 1)
        except OSError as error:
            if _missing(error):
                return None, None
            raise
        if len(raw) > MAX_RECORD_BYTES:
            return None, "CORRUPT_RECORD"
        try:
            return _parse_record(raw, slot), None
        except ConfigStoreError as error:
            return None, error.reason_code

    def load(self):
        """Return the newest valid record, or ``None`` before first install.

        A corrupt inactive slot is ignored if the other slot is valid.  If
        neither slot is valid and at least one slot exists, corruption is
        reported instead of being interpreted as an empty configuration.
        """
        self._ensure_directory_for_read()
        records = []
        errors = []
        for slot in (0, 1):
            record, error = self._read_slot(slot)
            if record is not None:
                records.append(record)
            elif error is not None:
                errors.append(error)
        if not records:
            if errors:
                _error("NO_VALID_CONFIG_RECORD")
            return None
        highest = max(item["generation"] for item in records)
        newest = [item for item in records if item["generation"] == highest]
        if len(newest) > 1:
            first = newest[0]
            for item in newest[1:]:
                if (item["epoch"], item["seq"], item["sha256"], item["payload"]) != (
                        first["epoch"], first["seq"], first["sha256"], first["payload"]):
                    _error("GENERATION_CONFLICT")
            newest.sort(key=lambda item: item["slot"])
        return newest[0]

    read = load
    current = load
    latest = load

    def _ensure_directory_for_read(self):
        info = _path_info(self.directory)
        if info is None:
            return
        if _mode_is_symlink(info[0]):
            _error("STORE_DIRECTORY_SYMLINK")
        if not _mode_is_directory(info[0]):
            _error("STORE_DIRECTORY_NOT_DIRECTORY")

    def _rename(self, source, target):
        # CPython offers replace; ED1 MicroPython exposes rename.  Both are
        # invoked only after the complete temporary record has been flushed.
        rename = getattr(os, "rename", None)
        if callable(rename):
            rename(source, target)
        else:
            os.replace(source, target)

    def _write_slot(self, slot, raw):
        self._ensure_directory()
        temporary = self._temporary_paths[slot]
        target = self._paths[slot]
        temporary_info = self._read_path_info(temporary)
        if temporary_info is not None:
            _error("TEMPORARY_RECORD_EXISTS")
        target_info = self._read_path_info(target)
        if target_info is not None and _mode_is_symlink(target_info[0]):
            _error("CORRUPT_RECORD_PATH")
        try:
            with open(temporary, "wb") as stream:
                written = stream.write(raw)
                if type(written) is int and written != len(raw):
                    _error("PARTIAL_RECORD_WRITE")
                stream.flush()
                fileno = getattr(stream, "fileno", None)
                fsync = getattr(os, "fsync", None)
                if callable(fileno) and callable(fsync):
                    fsync(fileno())
            self._rename(temporary, target)
        except Exception:
            # Cleanup is best effort.  Crucially, target was never opened for
            # writing, so a failure before rename leaves its old record intact.
            try:  # noqa: SIM105 - cleanup must not mask the original write fault
                os.remove(temporary)
            except Exception:
                pass
            raise

    def _read_path_info(self, path):
        return _path_info(path)

    def commit(self, payload, epoch, seq, expected_generation=None):
        """Persist a newer raw payload in the inactive slot atomically."""
        payload = _validate_payload(payload)
        epoch = _validate_counter(epoch, "epoch")
        seq = _validate_counter(seq, "seq")
        if expected_generation is not None:
            expected_generation = _validate_counter(expected_generation, "expected_generation")
        current = self.load()
        current_generation = 0 if current is None else current["generation"]
        if expected_generation is not None and expected_generation != current_generation:
            _error("CONFIG_GENERATION_CONFLICT")
        if current is not None:
            if epoch < current["epoch"]:
                _error("STALE_CONFIG_EPOCH")
            if epoch == current["epoch"] and seq <= current["seq"]:
                _error("STALE_CONFIG_SEQUENCE")
        if current_generation >= MAX_COUNTER:
            _error("CONFIG_GENERATION_EXHAUSTED")
        generation = current_generation + 1
        slot = 0 if current is None else 1 - current["slot"]
        raw = encode_record(generation, epoch, seq, payload)
        self._write_slot(slot, raw)
        digest = _digest_hex(payload)
        return {
            "slot": slot,
            "generation": generation,
            "epoch": epoch,
            "seq": seq,
            "length": len(payload),
            "sha256": digest,
            "payload": payload,
        }

    save = commit
    write = commit
    persist = commit


__all__ = (
    "ConfigStore", "ConfigStoreError", "MAX_COUNTER", "MAX_HEADER_BYTES",
    "MAX_PAYLOAD_BYTES", "MAX_RECORD_BYTES", "STORE_SCHEMA", "StoreError",
    "encode_record",
)

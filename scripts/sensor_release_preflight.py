"""Read-only local preflight for an incremental sensor release.

The production checkout is not assumed to be a Git repository.  Before an
operator copies candidate files to it, provide either a local mirror of the
current tree (``--online-root``) or a manually captured SHA-256 manifest
(``--online-manifest``).  This tool never opens a network connection, writes a
file, changes permissions, or performs a copy.  Unknown or unprovided online
hashes are never classified as safe to replace.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import stat
import subprocess
from pathlib import Path, PurePosixPath
from typing import Iterable


SCHEMA = "HUAI-SENSOR-RELEASE-PREFLIGHT-v1"
DEFAULT_BASELINE = "aa418d9"
DEFAULT_CANDIDATE = "5a2951c"
DEFAULT_AQUACULTURE = ("a4cfb09", "31e4795", "20bbd46")
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_READ_CHUNK = 1024 * 1024
MAX_EMITTED_PROBE_BYTES = 24 * 1024
SHA256_HEX_LENGTH = 64


class PreflightError(ValueError):
    """A safe, non-secret local preflight failure."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _safe_relative_path(value: object) -> str:
    if (
        type(value) is not str
        or not value
        or "\\" in value
        or "\x00" in value
        or "//" in value
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise PreflightError("RELEASE_PATH_INVALID")
    raw_parts = value.split("/")
    if any(part in ("", ".", "..") for part in raw_parts):
        raise PreflightError("RELEASE_PATH_INVALID")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise PreflightError("RELEASE_PATH_INVALID")
    return value


def _digest(value: object) -> str:
    if type(value) is not str or len(value) != SHA256_HEX_LENGTH:
        raise PreflightError("ONLINE_HASH_INVALID")
    if any(character not in "0123456789abcdef" for character in value):
        raise PreflightError("ONLINE_HASH_INVALID")
    return value


def _repository(path: str | os.PathLike[str]) -> Path:
    root = Path(path).absolute()
    if not root.is_dir() or root.is_symlink():
        raise PreflightError("GIT_REPOSITORY_INVALID")
    if not (root / ".git").exists():
        raise PreflightError("GIT_REPOSITORY_REQUIRED")
    return root


def _run_git(root: Path, *arguments: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError as error:
        raise PreflightError("GIT_UNAVAILABLE") from error
    if result.returncode != 0:
        raise PreflightError("GIT_OBJECT_UNAVAILABLE")
    return result.stdout


def _resolve_ref(root: Path, reference: str) -> str:
    if (
        type(reference) is not str
        or not reference
        or reference.startswith("-")
        or any(character.isspace() for character in reference)
    ):
        raise PreflightError("GIT_REF_INVALID")
    resolved = _run_git(root, "rev-parse", "--verify", f"{reference}^{{commit}}").decode("ascii", "strict").strip()
    if len(resolved) != 40 or any(character not in "0123456789abcdef" for character in resolved):
        raise PreflightError("GIT_REF_INVALID")
    return resolved


def _changed_paths(root: Path, baseline: str, candidate: str) -> tuple[str, ...]:
    raw = _run_git(root, "diff", "--name-only", "-z", baseline, candidate, "--")
    paths: list[str] = []
    for item in raw.split(b"\x00"):
        if not item:
            continue
        try:
            path = _safe_relative_path(item.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise PreflightError("RELEASE_PATH_INVALID") from error
        paths.append(path)
    if len(paths) != len(set(paths)):
        raise PreflightError("GIT_PATH_LIST_AMBIGUOUS")
    return tuple(sorted(paths))


def _ref_changed_paths(root: Path, reference: str) -> frozenset[str]:
    parent = _run_git(root, "rev-parse", "--verify", f"{reference}^").decode("ascii", "strict").strip()
    if len(parent) != 40 or any(character not in "0123456789abcdef" for character in parent):
        raise PreflightError("GIT_REF_INVALID")
    raw = _run_git(root, "diff", "--name-only", "-z", parent, reference, "--")
    paths = []
    for item in raw.split(b"\x00"):
        if item:
            try:
                paths.append(_safe_relative_path(item.decode("utf-8")))
            except UnicodeDecodeError as error:
                raise PreflightError("RELEASE_PATH_INVALID") from error
    return frozenset(paths)


def _git_sha256_many(root: Path, reference: str, paths: Iterable[str]) -> dict[str, str | None]:
    """Hash one ref's candidate paths through one bounded Git batch process."""

    requested = tuple(paths)
    if not requested:
        return {}
    try:
        process = subprocess.Popen(
            ["git", "-C", str(root), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        output, _ = process.communicate(
            b"".join(f"{reference}:{path}\n".encode("utf-8") for path in requested)
        )
    except OSError as error:
        raise PreflightError("GIT_UNAVAILABLE") from error
    if process.returncode != 0:
        raise PreflightError("GIT_OBJECT_UNAVAILABLE")
    stream = io.BytesIO(output)
    result: dict[str, str | None] = {}
    for path in requested:
        header = stream.readline().split()
        if len(header) == 2 and header[1] == b"missing":
            result[path] = None
            continue
        if len(header) != 3 or header[1] != b"blob":
            raise PreflightError("GIT_OBJECT_UNAVAILABLE")
        try:
            size = int(header[2])
        except (TypeError, ValueError) as error:
            raise PreflightError("GIT_OBJECT_UNAVAILABLE") from error
        payload = stream.read(size)
        if len(payload) != size or stream.read(1) != b"\n":
            raise PreflightError("GIT_OBJECT_UNAVAILABLE")
        result[path] = hashlib.sha256(payload).hexdigest()
    return result


def _local_sha256(root: Path, path: str) -> str | None:
    current = root
    for component in PurePosixPath(path).parts:
        current = current / component
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise PreflightError("ONLINE_PATH_UNREADABLE") from error
        if stat.S_ISLNK(info.st_mode):
            raise PreflightError("ONLINE_PATH_SYMLINK")
    if not current.is_file():
        raise PreflightError("ONLINE_PATH_NOT_REGULAR")
    digest = hashlib.sha256()
    try:
        with current.open("rb") as stream:
            while data := stream.read(MAX_READ_CHUNK):
                digest.update(data)
    except OSError as error:
        raise PreflightError("ONLINE_PATH_UNREADABLE") from error
    return digest.hexdigest()


def _unique_pairs(pairs: list[tuple[object, object]]) -> dict[object, object]:
    result: dict[object, object] = {}
    for key, value in pairs:
        if key in result:
            raise PreflightError("ONLINE_MANIFEST_AMBIGUOUS")
        result[key] = value
    return result


def load_online_manifest(path: str | os.PathLike[str]) -> dict[str, str | None]:
    """Load a local path-to-SHA256 map; no URLs or remote transports are accepted."""

    manifest_path = Path(path).absolute()
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise PreflightError("ONLINE_MANIFEST_INVALID")
    try:
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise PreflightError("ONLINE_MANIFEST_TOO_LARGE")
        value = json.loads(
            manifest_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs
        )
    except PreflightError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PreflightError("ONLINE_MANIFEST_INVALID") from error
    if type(value) is not dict:
        raise PreflightError("ONLINE_MANIFEST_INVALID")
    result: dict[str, str | None] = {}
    for path_value, digest_value in value.items():
        path = _safe_relative_path(path_value)
        if path in result:
            raise PreflightError("ONLINE_MANIFEST_AMBIGUOUS")
        result[path] = None if digest_value is None else _digest(digest_value)
    return result


def _online_hashes(
    *,
    online_root: str | os.PathLike[str] | None,
    online_manifest: dict[str, str | None] | None,
) -> tuple[dict[str, str | None], str]:
    if (online_root is None) == (online_manifest is None):
        raise PreflightError("ONE_ONLINE_SOURCE_REQUIRED")
    if online_manifest is not None:
        if type(online_manifest) is not dict:
            raise PreflightError("ONLINE_MANIFEST_INVALID")
        normalized: dict[str, str | None] = {}
        for path_value, digest_value in online_manifest.items():
            path = _safe_relative_path(path_value)
            if path in normalized:
                raise PreflightError("ONLINE_MANIFEST_AMBIGUOUS")
            normalized[path] = None if digest_value is None else _digest(digest_value)
        return normalized, "manifest"
    root = Path(online_root).absolute()  # type: ignore[arg-type]
    if root.is_symlink() or not root.is_dir():
        raise PreflightError("ONLINE_ROOT_INVALID")
    # Hashing is deliberately deferred per candidate path, so a large local
    # mirror does not cause an unbounded scan or any write side effect.
    return {"__root__": str(root)}, "root"


def _classify(
    *,
    baseline_sha256: str | None,
    candidate_sha256: str | None,
    online_sha256: str | None,
    baseline_exists: bool,
    known_aquaculture: tuple[str, ...],
    online_provided: bool,
) -> tuple[str, str, bool]:
    if not online_provided:
        return "ONLINE_HASH_NOT_PROVIDED", "BLOCK_UNKNOWN_ONLINE_HASH", False
    if candidate_sha256 is None:
        if online_sha256 is None:
            return "ONLINE_PATH_MISSING", "BLOCK_MISSING_ONLINE_PATH", False
        if baseline_sha256 is not None and online_sha256 == baseline_sha256:
            return "CANDIDATE_DELETE_MATCHES_BASELINE", "BLOCK_CANDIDATE_DELETE", False
        return "UNKNOWN_ONLINE_HASH", "BLOCK_UNKNOWN_ONLINE_HASH", False
    if online_sha256 is None:
        if not baseline_exists and candidate_sha256 is not None:
            return "NEW_PATH_MISSING_ONLINE", "CREATE_NEW", True
        return "ONLINE_PATH_MISSING", "BLOCK_MISSING_ONLINE_PATH", False
    if candidate_sha256 is not None and online_sha256 == candidate_sha256:
        return "CANDIDATE_MATCH", "NOOP", True
    if baseline_sha256 is not None and online_sha256 == baseline_sha256:
        return "BASELINE_MATCH", "REPLACE", True
    if known_aquaculture:
        return "AQUACULTURE_EXISTING_MATCH", "PRESERVE_FOR_MANUAL_MERGE", False
    return "UNKNOWN_ONLINE_HASH", "BLOCK_UNKNOWN_ONLINE_HASH", False


def preflight(
    *,
    repository: str | os.PathLike[str],
    online_root: str | os.PathLike[str] | None = None,
    online_manifest: dict[str, str | None] | None = None,
    baseline_ref: str = DEFAULT_BASELINE,
    candidate_ref: str = DEFAULT_CANDIDATE,
    aquaculture_refs: Iterable[str] = DEFAULT_AQUACULTURE,
) -> dict[str, object]:
    """Return a deterministic report for one local candidate tree and online snapshot."""

    root = _repository(repository)
    baseline = _resolve_ref(root, baseline_ref)
    candidate = _resolve_ref(root, candidate_ref)
    aqua_input = tuple(aquaculture_refs)
    aqua = {reference: _resolve_ref(root, reference) for reference in aqua_input}
    changed = _changed_paths(root, baseline, candidate)
    online_values, source = _online_hashes(online_root=online_root, online_manifest=online_manifest)
    online_root_path = Path(online_values["__root__"]) if source == "root" else None
    aqua_changed = {reference: _ref_changed_paths(root, reference) for reference in aqua}
    aqua_changed_union = frozenset().union(*aqua_changed.values())
    refs = (baseline, candidate, *aqua.values())
    ref_hashes = {
        reference: _git_sha256_many(root, reference, changed)
        for reference in dict.fromkeys(refs)
    }
    files: list[dict[str, object]] = []
    blockers: list[str] = []
    counts: dict[str, int] = {}
    for path in changed:
        baseline_sha = ref_hashes[baseline][path]
        candidate_sha = ref_hashes[candidate][path]
        if source == "manifest":
            online_provided = path in online_values
            online_sha = online_values.get(path)
        else:
            online_sha = _local_sha256(online_root_path, path)  # type: ignore[arg-type]
            online_provided = True
        known = tuple(
            reference
            for reference in aqua
            if path in aqua_changed_union
            and (known_sha := ref_hashes[aqua[reference]][path]) is not None
            and online_sha == known_sha
        )
        classification, action, safe = _classify(
            baseline_sha256=baseline_sha,
            candidate_sha256=candidate_sha,
            online_sha256=online_sha,
            baseline_exists=baseline_sha is not None,
            known_aquaculture=known,
            online_provided=online_provided,
        )
        counts[classification] = counts.get(classification, 0) + 1
        if not safe:
            blockers.append(f"{path}:{action}")
        files.append(
            {
                "path": path,
                "baseline_sha256": baseline_sha,
                "candidate_sha256": candidate_sha,
                "online_sha256": online_sha,
                "online_hash_provided": online_provided,
                "known_aquaculture_refs": list(known),
                "classification": classification,
                "action": action,
                "safe_to_apply": safe,
                "safe_to_replace": safe and action in {"REPLACE", "NOOP"},
            }
        )
    return {
        "schema": SCHEMA,
        "repository": str(root),
        "baseline_ref": baseline,
        "candidate_ref": candidate,
        "known_aquaculture_refs": {reference: value for reference, value in aqua.items()},
        "online_source": source,
        "changed_path_count": len(files),
        "files": files,
        "summary": counts,
        "blocking_paths": blockers,
        "safe_to_apply": not blockers,
    }


def emit_online_probe(
    *,
    repository: str | os.PathLike[str],
    baseline_ref: str = DEFAULT_BASELINE,
    candidate_ref: str = DEFAULT_CANDIDATE,
    aquaculture_refs: Iterable[str] = DEFAULT_AQUACULTURE,
) -> str:
    """Emit a self-contained stdlib probe for a manually run local server check."""

    root = _repository(repository)
    baseline = _resolve_ref(root, baseline_ref)
    candidate = _resolve_ref(root, candidate_ref)
    aqua_input = tuple(aquaculture_refs)
    aqua = {reference: _resolve_ref(root, reference) for reference in aqua_input}
    changed = tuple(path for path in _changed_paths(root, baseline, candidate) if path.startswith("src/"))
    aqua_changed = {reference: _ref_changed_paths(root, reference) for reference in aqua}
    aqua_changed_union = frozenset().union(*aqua_changed.values())
    refs = (baseline, candidate, *aqua.values())
    ref_hashes = {
        reference: _git_sha256_many(root, reference, changed)
        for reference in dict.fromkeys(refs)
    }
    records = tuple(
        {
            "path": path,
            "baseline_sha256": ref_hashes[baseline][path],
            "candidate_sha256": ref_hashes[candidate][path],
            "aquaculture_sha256": {
                reference: ref_hashes[aqua[reference]][path] for reference in aqua
            },
            "aquaculture_changed": path in aqua_changed_union,
        }
        for path in changed
    )
    source = _ONLINE_PROBE_TEMPLATE.replace(
        "__RECORDS__", repr(records)
    )
    if len(source.encode("utf-8")) >= MAX_EMITTED_PROBE_BYTES:
        raise PreflightError("ONLINE_PROBE_TOO_LARGE")
    return source


def write_probe_output(path: str | os.PathLike[str], source: str) -> Path:
    """Create one private new probe artifact without replacing any file."""

    target = Path(path)
    if not target.is_absolute() or target.is_symlink() or target.exists():
        raise PreflightError("PROBE_OUTPUT_MUST_BE_NEW")
    parent = target.parent
    if parent.is_symlink() or not parent.is_dir():
        raise PreflightError("PROBE_OUTPUT_PARENT_INVALID")
    descriptor: int | None = None
    try:
        descriptor = os.open(
            str(target),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        os.fchmod(descriptor, 0o600)
        payload = source.encode("utf-8")
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
    except FileExistsError as error:
        raise PreflightError("PROBE_OUTPUT_MUST_BE_NEW") from error
    except OSError as error:
        raise PreflightError("PROBE_OUTPUT_WRITE_FAILED") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return target


_ONLINE_PROBE_TEMPLATE = r'''#!/usr/bin/env python3
import hashlib
import json
import os
import stat
from pathlib import Path

ROOT = "/opt/huahai-iot-platform"
MAX_FILE_BYTES = 2 * 1024 * 1024
RECORDS = __RECORDS__


def _root_status():
    current = Path("/")
    try:
        for part in Path(ROOT).parts:
            current = current / part
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode):
                return "ONLINE_ROOT_SYMLINK"
        if not stat.S_ISDIR(info.st_mode):
            return "ONLINE_ROOT_NOT_DIRECTORY"
    except FileNotFoundError:
        return "ONLINE_ROOT_MISSING"
    except OSError:
        return "ONLINE_ROOT_UNREADABLE"
    return "PRESENT"


def _inspect(relative):
    current = Path(ROOT)
    try:
        for part in Path(relative).parts:
            current = current / part
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode):
                return "ONLINE_PATH_SYMLINK", None
        if not stat.S_ISREG(info.st_mode):
            return "ONLINE_PATH_NOT_REGULAR", None
        fd = os.open(current, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return "ONLINE_PATH_NOT_REGULAR", None
            if info.st_size > MAX_FILE_BYTES:
                return "ONLINE_FILE_TOO_LARGE", None
            digest = hashlib.sha256()
            size = 0
            with os.fdopen(fd, "rb") as stream:
                fd = None
                while data := stream.read(1024 * 1024):
                    size += len(data)
                    if size > MAX_FILE_BYTES:
                        return "ONLINE_FILE_TOO_LARGE", None
                    digest.update(data)
            return "PRESENT", digest.hexdigest()
        finally:
            if fd is not None:
                os.close(fd)
    except FileNotFoundError:
        return "MISSING", None
    except OSError:
        return "ONLINE_PATH_UNREADABLE", None


def _classify(record, status, online):
    if status != "PRESENT":
        if status == "MISSING":
            if record["baseline_sha256"] is None and record["candidate_sha256"] is not None:
                return "NEW_PATH_MISSING_ONLINE", True
            return "ONLINE_PATH_MISSING", False
        return status, False
    candidate = record["candidate_sha256"]
    baseline = record["baseline_sha256"]
    if candidate is None:
        if baseline is not None and online == baseline:
            return "CANDIDATE_DELETE_MATCH", False
        return "UNKNOWN_ONLINE_HASH", False
    if online == candidate:
        return "CANDIDATE_MATCH", True
    if baseline is not None and online == baseline:
        return "BASELINE_MATCH", True
    if record["aquaculture_changed"] and online in {
        value for value in record["aquaculture_sha256"].values() if value is not None
    }:
        return "AQUACULTURE_EXISTING_MATCH", False
    return "UNKNOWN_ONLINE_HASH", False


def main():
    root_status = _root_status()
    files = []
    safe = True
    for record in RECORDS:
        status, online = (root_status, None) if root_status != "PRESENT" else _inspect(record["path"])
        classification, allowed = _classify(record, status, online)
        safe = safe and allowed
        files.append({"path": record["path"], "classification": classification, "online_sha256": online})
    print(json.dumps({"schema": "HUAI-SENSOR-ONLINE-PROBE-v1", "safe_to_apply": safe, "files": files}, separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    main()
'''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default=str(Path(__file__).resolve().parents[1]))
    source = parser.add_mutually_exclusive_group(required=False)
    source.add_argument("--online-root", help="local mirror of the non-Git online tree")
    source.add_argument("--online-manifest", help="local JSON object mapping paths to SHA-256")
    parser.add_argument("--emit-online-probe", action="store_true")
    parser.add_argument("--probe-output", help="new local file for a private probe artifact")
    parser.add_argument("--baseline-ref", default=DEFAULT_BASELINE)
    parser.add_argument("--candidate-ref", default=DEFAULT_CANDIDATE)
    parser.add_argument("--aquaculture-ref", action="append", dest="aquaculture_refs")
    args = parser.parse_args(argv)
    try:
        if args.emit_online_probe:
            if args.online_root or args.online_manifest:
                raise PreflightError("ONLINE_PROBE_SOURCE_CONFLICT")
            probe = emit_online_probe(
                repository=args.repository,
                baseline_ref=args.baseline_ref,
                candidate_ref=args.candidate_ref,
                aquaculture_refs=tuple(args.aquaculture_refs or DEFAULT_AQUACULTURE),
            )
            if args.probe_output:
                write_probe_output(args.probe_output, probe)
            print(probe, end="")
            return 0
        if args.probe_output:
            raise PreflightError("PROBE_OUTPUT_REQUIRES_EMIT")
        if not args.online_root and not args.online_manifest:
            raise PreflightError("ONE_ONLINE_SOURCE_REQUIRED")
        manifest = load_online_manifest(args.online_manifest) if args.online_manifest else None
        report = preflight(
            repository=args.repository,
            online_root=args.online_root,
            online_manifest=manifest,
            baseline_ref=args.baseline_ref,
            candidate_ref=args.candidate_ref,
            aquaculture_refs=tuple(args.aquaculture_refs or DEFAULT_AQUACULTURE),
        )
    except PreflightError as error:
        print(json.dumps({"schema": SCHEMA, "status": "BLOCKED", "reason": error.reason_code}))
        return 2
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0 if report["safe_to_apply"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

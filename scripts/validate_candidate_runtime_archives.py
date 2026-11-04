#!/usr/bin/env python3
"""Check candidate runtime archives before extraction into a new directory."""

import posixpath
import sys
import tarfile
from pathlib import PurePosixPath


def validate(path: str, root: str) -> None:
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
    if not members:
        raise ValueError("empty archive")

    by_name = {}
    for member in members:
        parts = PurePosixPath(member.name).parts
        if not parts or PurePosixPath(member.name).is_absolute() or ".." in parts or parts[0] != root:
            raise ValueError("archive member outside root")
        name = "/".join(parts)
        if name in by_name or not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
            raise ValueError("duplicate or unsupported archive member")
        if not member.isdir() and member.name.split("/")[-1] in ("", "."):
            raise ValueError("non-directory archive member has directory suffix")
        if name == root and not member.isdir():
            raise ValueError("archive root must be a directory")
        by_name[name] = member

    symlinks = {name: member.linkname for name, member in by_name.items() if member.issym()}
    positions = {name: index for index, name in enumerate(by_name)}
    for name in by_name:
        parents = PurePosixPath(name).parents
        if any(str(parent) in by_name and not by_name[str(parent)].isdir() for parent in parents):
            raise ValueError("archive member through non-directory")

    for name, target in symlinks.items():
        if not target or target.startswith("/"):
            raise ValueError("absolute or empty symlink target")
        resolved = list(PurePosixPath(name).parent.parts)
        pending = target.split("/")
        followed = 0
        while pending:
            part = pending.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if len(resolved) <= 1:
                    raise ValueError("symlink target outside root")
                resolved.pop()
                continue
            resolved.append(part)
            nested = symlinks.get("/".join(resolved))
            if nested is not None:
                if not nested or nested.startswith("/"):
                    raise ValueError("absolute or empty symlink target")
                followed += 1
                if followed > 40:
                    raise ValueError("symlink cycle")
                resolved.pop()
                pending = nested.split("/") + pending

    for member in members:
        if member.islnk():
            target = member.linkname
            normalized = posixpath.normpath(target)
            if (
                target.startswith("/")
                or ".." in PurePosixPath(target).parts
                or target.split("/")[-1] in ("", ".")
                or not normalized.startswith(root + "/")
            ):
                raise ValueError("hardlink target outside root")
            destination = by_name.get(normalized)
            if (destination is None or not destination.isfile()
                    or positions[normalized] >= positions[str(PurePosixPath(member.name))]):
                raise ValueError("hardlink target is not an archive file")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("expected Python and wheelhouse archive paths")
    validate(sys.argv[1], "python")
    validate(sys.argv[2], "wheelhouse")

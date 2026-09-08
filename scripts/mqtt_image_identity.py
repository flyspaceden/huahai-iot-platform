"""Content-pinned identity checks for the reviewed offline Mosquitto archive.

Classic Docker exposes the config digest as Id; containerd exposes the OCI
manifest digest. Neither mutable tags nor arbitrary alternate IDs are accepted.
This module performs no Docker calls or installation.
"""
import hashlib
import json
import tarfile

ARCHIVE_SHA = '4e9e25b56477eacd5538c312233d923577b7035b6b3513c0d04ed84615579a43'

CONFIG_ID = 'sha256:93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3'
MANIFEST_ID = 'sha256:fea15f5ae5618af61bdc660d0b498b51012ee11c55272bcf47a52494d7730273'
LAYER_IDS = [
    'sha256:31ad4a471c6852bfec14d757cc75a566c82a9769f12c3918cf6bf52cc0eeb3d0',
    'sha256:4e08d840cf16332d0dbd24dadd186a2a7e5786b7f1e7e6a651e04d17fd71cb8f',
    'sha256:6867e3451468beb40ce75dbbf20fc5ee325314a659562c49b72a440ccf14c1ad',
]


def validate_archive(path):
    """Verify the frozen bytes and OCI index -> manifest -> config/layers."""
    with open(path, 'rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
        if digest.hexdigest() != ARCHIVE_SHA:
            raise ValueError('ARCHIVE_DIGEST_MISMATCH')
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode='r:*') as archive:
            entries = archive.getmembers()
            members = {entry.name: entry for entry in entries}
            if len(members) != len(entries):
                raise ValueError('DUPLICATE_ARCHIVE_MEMBER')

            def read(name, maximum=16 * 1024 * 1024):
                member = members.get(name)
                if member is None or not member.isfile() or member.size > maximum:
                    raise ValueError('INVALID_ARCHIVE_MEMBER')
                return archive.extractfile(member).read(maximum + 1)

            def blob(identity):
                raw = read('blobs/sha256/' + identity.removeprefix('sha256:'))
                if 'sha256:' + hashlib.sha256(raw).hexdigest() != identity:
                    raise ValueError('BLOB_DIGEST_MISMATCH')
                return raw

            index = json.loads(read('index.json'))
            descriptors = index.get('manifests', [])
            if len(descriptors) != 1 or descriptors[0].get('digest') != MANIFEST_ID:
                raise ValueError('ARCHIVE_INDEX_MISMATCH')
            manifest = json.loads(blob(MANIFEST_ID))
            config_raw = blob(CONFIG_ID)
            config = json.loads(config_raw)
            if (manifest.get('schemaVersion') != 2
                    or manifest.get('config', {}).get('digest') != CONFIG_ID
                    or manifest['config'].get('size') != len(config_raw)
                    or [layer.get('digest') for layer in manifest.get('layers', [])] != LAYER_IDS
                    or config.get('architecture') != 'amd64' or config.get('os') != 'linux'
                    or config.get('rootfs', {}).get('diff_ids') != LAYER_IDS):
                raise ValueError('ARCHIVE_CONTENT_CHAIN_MISMATCH')
            for layer in manifest['layers']:
                raw = blob(layer['digest'])
                if (layer.get('size') != len(raw)
                        or layer.get('mediaType') != 'application/vnd.oci.image.layer.v1.tar'):
                    raise ValueError('ARCHIVE_LAYER_MISMATCH')
    return (CONFIG_ID, MANIFEST_ID)


def validate_identity(info, requested_id):
    """Return a verified immutable runtime ID, or fail closed.

Caller must first validate the independently frozen archive SHA and its
manifest/config/layer relationship. Inspect must be queried by requested_id.
"""
    if requested_id not in (CONFIG_ID, MANIFEST_ID):
        raise ValueError('UNAPPROVED_IMAGE_REFERENCE')
    if not isinstance(info, list) or len(info) != 1 or not isinstance(info[0], dict):
        raise ValueError('INVALID_IMAGE_INSPECTION')
    image = info[0]
    root = image.get('RootFS')
    if (image.get('Id') != requested_id
            or image.get('Architecture') != 'amd64' or image.get('Os') != 'linux'
            or not isinstance(root, dict) or root.get('Type') != 'layers'
            or root.get('Layers') != LAYER_IDS):
        raise ValueError('IMAGE_CONTENT_IDENTITY_MISMATCH')
    descriptor = image.get('Descriptor')
    if requested_id == MANIFEST_ID and (
            not isinstance(descriptor, dict)
            or descriptor.get('digest') != MANIFEST_ID
            or descriptor.get('mediaType') != 'application/vnd.oci.image.manifest.v1+json'):
        raise ValueError('IMAGE_MANIFEST_DESCRIPTOR_MISMATCH')
    return requested_id

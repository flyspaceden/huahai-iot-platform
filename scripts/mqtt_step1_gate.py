"""Read-only offline MQTT step-1 checks. Never loads images or installs files.

The independently reviewed freeze file has exactly {sha256, members}; members
maps every regular payload archive member to its SHA256. Plan schema is shown
in validate_plan. Registry digest pins are provenance, not registry verification.
"""
import argparse
import email.parser
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import zipfile

DEPENDENCIES = Path('/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-mqtt-release/release/mqtt-dependencies')
IMAGE_SHA = '4e9e25b56477eacd5538c312233d923577b7035b6b3513c0d04ed84615579a43'
IMAGE_ID = 'sha256:93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3'
OFFICIAL_INDEX = 'sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c'
OFFICIAL_CHILD = 'sha256:54c90ecc78645241b6aa272b2a5ac8fc20b0eaf02cc4dd431c0cc8d2fd4447dd'
WHEEL_SHA = '6db9ba9b34ed5bc6b6e3812718c7e06e2fd7444540df2455d2c51bd58808feee'
MAX_ARCHIVE = 128 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_JSON = 2 * 1024 * 1024


class GateError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise GateError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_name(name):
    require(isinstance(name, str) and bool(name), 'empty member name')
    parts = name.rstrip('/').split('/')
    require(not name.startswith('/') and '\\' not in name and ':' not in name and
            all(p not in ('', '.', '..', '__MACOSX') and not p.startswith('._')
                for p in parts) and not any(ord(c) < 32 for c in name),
            'unsafe or AppleDouble member: ' + name)
    return str(PurePosixPath(name))


def file_sha(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(), 'expected regular artifact file')
    require(path.stat().st_size <= MAX_ARCHIVE, 'archive size limit exceeded')
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate JSON key: ' + key)
        result[key] = value
    return result


def parse_json(data):
    require(len(data) <= MAX_JSON, 'JSON size limit exceeded')
    return json.loads(data, object_pairs_hook=unique_object)


def read_json(path):
    with Path(path).open('rb') as stream:
        return parse_json(stream.read(MAX_JSON + 1))


def tar_members(archive):
    members, total = {}, 0
    for member in archive:
        name = safe_name(member.name)
        require(name not in members, 'duplicate archive member: ' + name)
        require(member.isfile() or member.isdir(), 'links and special archive entries forbidden')
        total += member.size
        require(len(members) < MAX_MEMBERS and total <= MAX_EXPANDED,
                'archive expansion limit exceeded')
        members[name] = member
    return members


def member_bytes(archive, members, name, limit=MAX_JSON):
    name = safe_name(name)
    require(name in members and members[name].isfile(), 'missing regular member: ' + name)
    require(members[name].size <= limit, 'member size limit exceeded: ' + name)
    with archive.extractfile(members[name]) as stream:
        return stream.read(limit + 1)


def validate_image(path, expected_sha=IMAGE_SHA, expected_id=IMAGE_ID):
    actual = file_sha(path)
    require(actual == expected_sha, 'image archive SHA256 mismatch')
    with tarfile.open(path, 'r:*') as archive:
        members = tar_members(archive)
        manifest = parse_json(member_bytes(archive, members, 'manifest.json'))
        require(isinstance(manifest, list) and len(manifest) == 1, 'one image manifest required')
        entry = manifest[0]
        require(isinstance(entry, dict), 'invalid manifest entry')
        config = member_bytes(archive, members, entry.get('Config'))
        require('sha256:' + digest(config) == expected_id, 'image config ID mismatch')
        parsed = parse_json(config)
        require(isinstance(parsed, dict) and parsed.get('architecture') == 'amd64' and parsed.get('os') == 'linux',
                'image must be linux/amd64')
        layers = entry.get('Layers')
        require(isinstance(layers, list) and bool(layers), 'missing image layers')
        require(all(isinstance(x, str) for x in layers) and len(layers) == len(set(layers)),
                'invalid or duplicate layer references')
        for layer in layers:
            name = safe_name(layer)
            require(name in members and members[name].isfile(), 'missing image layer')
    return {'archive_sha256': actual, 'image_id': expected_id, 'platform': 'linux/amd64'}


def validate_wheel(path, expected_sha=WHEEL_SHA):
    actual = file_sha(path)
    require(actual == expected_sha, 'wheel SHA256 mismatch')
    with zipfile.ZipFile(path) as wheel:
        entries = wheel.infolist()
        require(len(entries) <= MAX_MEMBERS and sum(e.file_size for e in entries) <= MAX_EXPANDED,
                'wheel expansion limit exceeded')
        seen = set()
        for entry in entries:
            name = safe_name(entry.filename)
            require(name not in seen, 'duplicate wheel member')
            seen.add(name)
            mode = entry.external_attr >> 16
            require(stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR), 'wheel links forbidden')
        metadata = [e for e in entries if e.filename.endswith('.dist-info/METADATA')]
        require(len(metadata) == 1 and metadata[0].file_size <= MAX_JSON, 'one bounded METADATA required')
        meta = email.parser.BytesParser().parsebytes(wheel.read(metadata[0]))
        require(len(meta.get_all('Name', [])) == 1 and len(meta.get_all('Version', [])) == 1,
                'ambiguous wheel metadata')
        require(re.sub(r'[-_.]+', '-', meta['Name']).lower() == 'paho-mqtt' and meta['Version'] == '2.1.0',
                'wheel must be paho-mqtt 2.1.0')
    return {'archive_sha256': actual, 'name': 'paho-mqtt', 'version': '2.1.0'}


def exact_keys(value, keys, label):
    require(isinstance(value, dict) and set(value) == set(keys), 'unexpected fields in ' + label)


def validate_plan(plan, frozen):
    """Validate only a frozen loopback transport/payload envelope, not installation readiness.

    plan = {scope, image_id, binding: {host, host_port, container_port},
            payload: {path, sha256, members}, public_ports: [],
            website_tls_source: null, production_key_path: null,
            sender_timers: false, device_enable: false}
    frozen = {sha256, members: {archive_member: sha256, ...}}
    """
    exact_keys(plan, ['scope', 'image_id', 'binding', 'payload', 'public_ports',
                     'website_tls_source', 'production_key_path', 'sender_timers', 'device_enable'], 'plan')
    require(plan['scope'] == 'step1_loopback_test_only', 'wrong scope')
    require(plan['image_id'] == IMAGE_ID, 'unapproved image ID')
    exact_keys(plan['binding'], ['host', 'host_port', 'container_port'], 'binding')
    require(type(plan['binding']['host_port']) is int and type(plan['binding']['container_port']) is int,
            'binding ports must be integers')
    require(plan['binding'] == {'host': '127.0.0.1', 'host_port': 18883, 'container_port': 8883},
            'only 127.0.0.1:18883 -> 8883 allowed')
    require(plan['public_ports'] == [] and plan['website_tls_source'] is None and
            plan['production_key_path'] is None and plan['sender_timers'] is False and
            plan['device_enable'] is False, 'step1 prohibited capability enabled')
    exact_keys(frozen, ['sha256', 'members'], 'independent freeze')
    exact_keys(plan['payload'], ['path', 'sha256', 'members'], 'payload')
    payload = plan['payload']
    require(payload['sha256'] == frozen['sha256'] and payload['members'] == frozen['members'],
            'payload differs from independent freeze')
    require(isinstance(frozen['members'], dict) and bool(frozen['members']), 'empty frozen member set')
    require(isinstance(frozen['sha256'], str) and re.fullmatch('[0-9a-f]{64}', frozen['sha256']),
            'invalid frozen archive digest')
    for name, sha in frozen['members'].items():
        require(safe_name(name) == name and isinstance(sha, str) and re.fullmatch('[0-9a-f]{64}', sha),
                'invalid frozen member')
    require(file_sha(payload['path']) == frozen['sha256'], 'payload archive SHA256 mismatch')
    with tarfile.open(payload['path'], 'r:*') as archive:
        members = tar_members(archive)
        # Exact membership includes no extra directory entries: release builder
        # must create only explicitly frozen regular files.
        require(set(members) == set(frozen['members']) and all(m.isfile() for m in members.values()),
                'payload archive membership differs from freeze')
        for name, sha in frozen['members'].items():
            require(digest(member_bytes(archive, members, name, MAX_EXPANDED)) == sha,
                    'payload member SHA256 mismatch: ' + name)
    return {'scope': plan['scope'], 'payload_sha256': frozen['sha256'],
            'members_verified': len(frozen['members']), 'installation_ready': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    artifacts = sub.add_parser('artifacts')
    artifacts.add_argument('--image', type=Path, default=DEPENDENCIES / 'mosquitto-amd64.tar')
    artifacts.add_argument('--wheel', type=Path, default=DEPENDENCIES / 'wheelhouse/paho_mqtt-2.1.0-py3-none-any.whl')
    plan = sub.add_parser('plan')
    plan.add_argument('--plan', type=Path, required=True)
    plan.add_argument('--freeze', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'artifacts':
            result = {'image': validate_image(args.image), 'wheel': validate_wheel(args.wheel),
                      'installation_ready': False, 'registry_provenance_verified_by_this_check': False}
        else:
            result = validate_plan(read_json(args.plan), read_json(args.freeze))
        print(json.dumps(result, indent=2))
    except (GateError, OSError, ValueError, KeyError, TypeError, tarfile.TarError, zipfile.BadZipFile) as exc:
        parser.exit(1, 'FAIL: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()

"""Build candidate only; no network, credentials, database writes or deployment."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import argparse

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    'src/huahai_iot/measurement_admission.py',
    'src/huahai_iot/mqtt_storage.py',
    'src/huahai_iot/mqtt_ingest.py',
    'src/huahai_iot_admin/mqtt_admin_repository.py',
    'sql/postgresql/mqtt/011_simple_management_mode.sql',
    'sql/postgresql/mqtt/012_direct_mqtt_management.sql',
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output')
    args = parser.parse_args()
    files = {name: (ROOT / name).read_bytes() for name in FILES}
    def sha(raw): return hashlib.sha256(raw).hexdigest()
    baseline = {}
    for name in FILES:
        if name.startswith('src/') and not name.endswith('measurement_admission.py'):
            baseline[name] = sha(subprocess.check_output(['git', 'show', '87c3f3b:' + name], cwd=ROOT))
    files['manifest.json'] = json.dumps({
        'files': {name: sha(raw) for name, raw in files.items()},
        'expected_before': baseline,
        'commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip(),
        'not_deployed': True,
        'frontend_included': False,
    }, sort_keys=True).encode()
    with tarfile.open(args.output, 'x:gz') as archive:
        for name, raw in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(raw), 0o600
            archive.addfile(info, io.BytesIO(raw))
    print(json.dumps({'path': args.output, 'sha256': sha(Path(args.output).read_bytes()),
                      'bytes': Path(args.output).stat().st_size}))


if __name__ == '__main__':
    main()

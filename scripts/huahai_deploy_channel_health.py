"""Harmless approved-action probe: no files, services, credentials or network."""
import json
import os

if os.geteuid() != 0:
    raise SystemExit(1)
print(json.dumps({'status': 'CHANNEL_READY'}))

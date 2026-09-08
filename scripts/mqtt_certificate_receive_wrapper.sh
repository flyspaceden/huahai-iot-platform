#!/bin/sh
# Fixed sudo/forced-command entrypoint. Never accept remote argv or a command.
set -eu
[ "$#" -eq 0 ] || exit 64
[ -z "${SSH_ORIGINAL_COMMAND:-}" ] || exit 64
[ "$(/usr/bin/id -u)" -eq 0 ] || exit 77
umask 077
# /run parent is root-controlled; flock covers stdin reading as well as rotation.
exec /usr/bin/flock -n /run/huahai-mqtt-certificate-receiver.lock \
  /usr/bin/timeout --signal=TERM --kill-after=10s 180s \
  /usr/bin/env -i PATH=/usr/bin:/bin \
  /opt/huahai-iot-platform/.venv/bin/python -I -S \
  /opt/huahai-mqtt-certificate/receive_mqtt_certificate.py

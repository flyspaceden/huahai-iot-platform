#!/bin/sh
set -eu
# Existing website nginx renewal hook remains independent and unchanged.
[ "${RENEWED_LINEAGE:-}" = /etc/letsencrypt/live/iot-admin.huahainongke.com ] || exit 0
exec /usr/bin/systemctl start huahai-mqtt-certificate-sync.service

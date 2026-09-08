#!/bin/sh
# Root-owned forced command, run as the unprivileged SSH delivery account.
set -eu
[ "$#" -eq 0 ] || exit 64
[ -z "${SSH_ORIGINAL_COMMAND:-}" ] || exit 64
exec /usr/bin/sudo -n -- /opt/huahai-mqtt-certificate/mqtt_certificate_receive_wrapper.sh

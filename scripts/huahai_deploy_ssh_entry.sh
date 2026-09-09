#!/bin/sh
# Root-owned ForceCommand entry. sudoers must match this exact argv, NOSETENV.
set -eu
if [ "$#" -ne 0 ] || [ "${SSH_ORIGINAL_COMMAND-}" != 'huahai-deploy-v1' ]; then
    exit 64
fi
exec /usr/bin/sudo -n -- /usr/bin/python3 -I -S -B /etc/huahai-deploy/huahai_deploy_dispatcher.py

"""Install only the reviewed provisional water EC ingress policy."""

from pathlib import Path

import install_ld764c_v2_server_rule as installer


installer.TARGET = Path("/opt/huahai-iot-platform/src/huahai_iot/mqtt_v2_storage.py")
installer.SOURCE = Path("/data/releases/huahai-field-ec-20260928/mqtt_v2_storage.py")
installer.BACKUP = Path("/data/backups/huahai-field-ec-20260928/mqtt_v2_storage.py")
installer.OLD_SHA256 = "028ebd57ba85d349bb63e10cc9d166bc0bce14982e539c57f1c76cfdb861a8a0"
installer.NEW_SHA256 = "2044c7659b03019bac5ff80b1ecc802d30a7d461d423a65f1d4b45d9e30f7cff"


if __name__ == "__main__":
    raise SystemExit(installer.main())

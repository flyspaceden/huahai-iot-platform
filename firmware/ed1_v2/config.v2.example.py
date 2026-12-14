"""ED1 V2 private device configuration template.

Copy this file to a device-only ``device_config.py`` and replace every
placeholder locally.  This example intentionally contains no credentials or
control key.  Upload/configuration remains disabled until all values pass
``validate``; never commit the private copy.
"""

NODE_ID = "replace-ed1-node"
BOOT_ID = None  # generated with CSPRNG by the application at each boot
APP_VERSION = "2.0.0"
HARDWARE = "ED1-V1"
VENDOR_FIRMWARE = "填写厂商固件版本"
LAUNCHER_VERSION = "1.0.0"
CONFIG_SCHEMA = "HH-CONFIG-v1"
CONTROL_EPOCH = 1
CONTROL_KEY_HEX = ""

# One physical UART/RS485 bus is supported in the first ED1 profile.  These
# values are applied with UART(2).init(); a stored snapshot may replace them
# only when it still describes exactly one bus.
UART_BUS_ID = "rs485-1"
UART_BAUDRATE = 9600
UART_DATA_BITS = 8
UART_PARITY = "N"
UART_STOP_BITS = 1

NETWORK_MODE = "WIFI"  # LTE for a reviewed ED1 V2 profile
LTE_APN = ""  # Only fill a carrier-supplied APN when required

WIFI_SSID = "填写现场Wi-Fi"
WIFI_PASSWORD = "填写现场Wi-Fi密码"
MQTT_HOST = "iot-admin.huahainongke.com"
MQTT_PORT = 8883
MQTT_CLIENT_ID = "replace-mqtt-client-id"
MQTT_USERNAME = "填写设备MQTT用户名"
MQTT_PASSWORD = "填写设备MQTT密码"
MQTT_CREDENTIAL_VERSION = 1
CREDENTIAL_MIGRATION_ENABLED = False  # reviewed app + private maintenance commissioning required
RELEASE_ORIGIN = "https://iot-admin.huahainongke.com"
CA_FILE = "isrgrootx1.pem"

# The V1 queue remains untouched.  V2 uses a separate queue path.
CONFIG_STATE_DIR = "/ed1/state/config"
TELEMETRY_QUEUE_PATH = "/ed1/state/telemetry-v2-queue.json"
# Existing ED1 V1 queue/config paths remain separate and are never overwritten.
V1_TELEMETRY_QUEUE_PATH = "/ed1/telemetry-queue.json"
APP_ROOT = "/ed1"
APP_BUNDLE_MANIFEST_PATH = "/ed1/manifest.json"
APP_BUNDLE_SOURCE_DIR = "/ed1/apps/candidate"
SUPPORT_PATH = "/ed1/support"

UPLOAD_ENABLED = False
REPORT_CHANNELS_PROVIDER = None
MANUAL_OPERATOR_PROFILE = False
TEST_ITERATIONS = None


def validate():
    """Fail closed on placeholders and unsafe endpoint/configuration values."""
    values = (
        NODE_ID, MQTT_CLIENT_ID, MQTT_USERNAME, MQTT_PASSWORD, VENDOR_FIRMWARE,
    )
    if NETWORK_MODE not in ("WIFI", "LTE"):
        raise ValueError("unsupported network mode")
    if NETWORK_MODE == "WIFI":
        values += (WIFI_SSID, WIFI_PASSWORD)
    if any(type(value) is not str or not value or value.startswith("replace-") or value.startswith("填写")
           for value in values):
        raise ValueError("fill private gateway V2 configuration placeholders")
    if type(CONTROL_KEY_HEX) is not str or len(CONTROL_KEY_HEX) != 64:
        raise ValueError("64-hex control key required")
    for char in CONTROL_KEY_HEX:
        if char not in "0123456789abcdefABCDEF":
            raise ValueError("control key must be hexadecimal")
    if type(CONTROL_EPOCH) is not int or CONTROL_EPOCH < 1:
        raise ValueError("positive control epoch required")
    if HARDWARE not in ("ED1-V1", "ED1-V2", "ED2-V1") or CONFIG_SCHEMA != "HH-CONFIG-v1":
        raise ValueError("unexpected gateway compatibility profile")
    if HARDWARE == "ED2-V1" and NETWORK_MODE != "WIFI":
        raise ValueError("gateway model requires WIFI")
    if MQTT_HOST != "iot-admin.huahainongke.com" or MQTT_PORT != 8883:
        raise ValueError("unexpected MQTT endpoint")
    if type(UPLOAD_ENABLED) is not bool:
        raise ValueError("UPLOAD_ENABLED must be a boolean")
    if type(MANUAL_OPERATOR_PROFILE) is not bool:
        raise ValueError("MANUAL_OPERATOR_PROFILE must be a boolean")
    if (
        type(UART_BUS_ID) is not str
        or not UART_BUS_ID
        or type(UART_BAUDRATE) is not int
        or UART_BAUDRATE not in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
        or type(UART_DATA_BITS) is not int
        or UART_DATA_BITS != 8
        or UART_PARITY not in ("N", "E", "O")
        or type(UART_STOP_BITS) is not int
        or UART_STOP_BITS not in (1, 2)
    ):
        raise ValueError("unsupported UART/RS485 settings")
    return True

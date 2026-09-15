"""Run manually in Thonny, not as main.py. No connection or UART writes."""

import sys
import os
import time


def main():
    print("ED1_RUNTIME_PROBE_V1")
    implementation = getattr(sys.implementation, "name", "unknown")
    print("IMPLEMENTATION", implementation)
    if implementation != "micropython":
        print("NOT_DEVICE: select the device MicroPython interpreter in Thonny")
        return
    print("VERSION", sys.version)
    print("PLATFORM", sys.platform)
    if hasattr(os, "uname"):
        print("FIRMWARE", os.uname())
    print("EPOCH_YEAR", time.gmtime(0)[0])
    print("RANDOM_SOURCE_AVAILABLE", hasattr(os, "urandom"))
    try:
        import ssl

        print(
            "TLS_CAPABILITIES",
            [
                name
                for name in ("SSLContext", "CERT_REQUIRED", "PROTOCOL_TLS_CLIENT", "wrap_socket")
                if hasattr(ssl, name)
            ],
        )
    except ImportError:
        print("TLS_MODULE_UNAVAILABLE")
    try:
        import network

        print("NETWORK_CAPABILITIES", [name for name in ("LTE", "LAN", "WLAN") if hasattr(network, name)])
    except ImportError:
        print("NETWORK_MODULE_UNAVAILABLE")
    try:
        from umqtt.simple import MQTTClient

        print(
            "MQTT_METHODS",
            [
                name
                for name in (
                    "connect",
                    "publish",
                    "subscribe",
                    "set_callback",
                    "check_msg",
                    "ping",
                    "disconnect",
                )
                if hasattr(MQTTClient, name)
            ],
        )
        print("MQTT_INIT_DOC", getattr(MQTTClient.__init__, "__doc__", None))
    except ImportError:
        print("MQTT_MODULE_UNAVAILABLE")
    print("PROBE_DONE_NO_CONNECTION_NO_UART_WRITE")


if __name__ == "__main__":
    main()

"""Manual TLS-only probe. No credentials, MQTT messages, UART or relay writes.

Run after wifi_test.py in the same device session, or append:
    import tls_test
    tls_test.run()
to wifi_test.py. Does not store Wi-Fi credentials here.
"""
import socket
import ssl
import time

HOST = 'iot-admin.huahainongke.com'
PORT = 8883
CA_FILE = 'isrgrootx1.pem'


def connect_tls():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=CA_FILE)
    address = socket.getaddrinfo(HOST, PORT, socket.AF_INET, socket.SOCK_STREAM)[0][-1]
    raw = socket.socket()
    wrapped = None
    try:
        raw.settimeout(10)
        raw.connect(address)
        wrapped = context.wrap_socket(raw, server_hostname=HOST)
        print('TLS_HANDSHAKE_OK_CA_AND_HOSTNAME_REQUIRED')
    finally:
        if wrapped is not None:
            wrapped.close()
        else:
            raw.close()


def run():
    stage = 'WIFI_CHECK'
    try:
        import network
        if not network.WLAN(network.STA_IF).isconnected():
            print('WIFI_NOT_CONNECTED_RUN_WIFI_TEST_FIRST')
            return
        stage = 'TIME_SYNC'
        import ntptime
        ntptime.timeout = 5
        synced = False
        for host in ('ntp.aliyun.com', 'pool.ntp.org'):
            try:
                ntptime.host = host
                ntptime.settime()
                synced = True
                break
            except OSError:
                print('NTP_RETRY', host)
        if not synced:
            print('TIME_SYNC_FAILED_NO_TLS_ATTEMPT')
            return
        if not 2026 <= time.gmtime()[0] <= 2035:
            print('CLOCK_OUT_OF_RANGE_NO_TLS_ATTEMPT')
            return
        print('UTC_TIME', time.gmtime()[:6])
        stage = 'CA_LOAD_AND_TLS'
        connect_tls()
        print('TLS_TEST_DONE_NO_MQTT_LOGIN_NO_UPLOAD')
    except Exception as error:
        print('TLS_TEST_FAILED_STAGE', stage)
        print('ERROR', repr(error))


if __name__ == '__main__':
    run()

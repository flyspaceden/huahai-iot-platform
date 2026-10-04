"""Run the installed ED1 V2 app for up to about two minutes from Thonny.

Requires the verified factory backup. A reappeared factory entry is allowed
only when its hash matches that inspected original; it is never run or removed.
Does not replace startup files or private identity. The existing app may apply
the already saved signed config and persist/upload normal sensor samples.
Debug hooks live only in RAM. Do not save this script to the device.
"""
import os
import sys
import time
import binascii
try:
    import hashlib
except ImportError:
    import uhashlib as hashlib

DEVICE_ROOT = '/'
EXPECTED_NODE = 'pending-node-0a2ba766c9fb4a97f72cf1af'
EXPECTED_MAIN = '98041ee05f36ec6d2f7d97ccceb9a100dad6692979ed8eec4cb27d620e8f6639'
EXPECTED_FACTORY = 'b39c4a774b00dee44921feb595a7624d2c1c0a6728b83b8ec411cbaa1cc41e11'
DURATION_MS = 120000

def path(relative):
    return DEVICE_ROOT.rstrip('/') + '/' + relative

def digest(filename):
    try:
        with open(filename, 'rb') as stream:
            h = hashlib.sha256()
            while True:
                block = stream.read(1024)
                if not block:
                    break
                h.update(block)
        return binascii.hexlify(h.digest()).decode()
    except OSError as error:
        if error.args and error.args[0] == 2:
            return None
        raise

def safe_code(value):
    if value is None:
        return None
    if isinstance(value, str) and len(value) <= 64 and all(
            'A' <= c <= 'Z' or 'a' <= c <= 'z' or '0' <= c <= '9' or c == '_'
            for c in value):
        return value
    return 'UNCLASSIFIED'

def error_summary(error):
    reason = safe_code(getattr(error, 'reason_code', None)) or type(error).__name__
    args = getattr(error, 'args', ())
    return reason, args[0] if args and type(args[0]) is int else None

def fail(reason):
    print('TRACE_STOP_REASON', reason)
    raise ValueError(reason)

class RedactedWriter:
    def __init__(self, config, emit=print):
        self.emit = emit
        self.buffer = ''
        self.secrets = [getattr(config, name, '') for name in ('MQTT_PASSWORD', 'MQTT_USERNAME', 'MQTT_CLIENT_ID', 'CONTROL_KEY_HEX', 'WIFI_PASSWORD', 'WIFI_SSID', 'LTE_APN', 'ONBOARDING_INSTALL_NONCE')]
        self.secrets = [value for value in self.secrets if isinstance(value, str) and value]
    def write(self, text):
        self.buffer += text
        while '\n' in self.buffer:
            line, self.buffer = self.buffer.split('\n', 1)
            for secret in self.secrets:
                line = line.replace(secret, '<redacted>')
            self.emit(line)
        return len(text)
    def flush(self):
        if self.buffer:
            self.write('\n')

def preflight(config):
    config.validate()
    if (getattr(config, 'NODE_ID', None) != EXPECTED_NODE
            or getattr(config, 'HARDWARE', None) != 'ED1-V2'
            or getattr(config, 'VENDOR_FIRMWARE', None) != '2.1.6'
            or getattr(config, 'APP_ROOT', None) != path('ed1')
            or getattr(config, 'NETWORK_MODE', None) != 'LTE'
            or getattr(config, 'UPLOAD_ENABLED', None) is not True):
        fail('TRACE_TARGET_PROFILE_MISMATCH')
    factory = digest(path('factory.py'))
    backup = digest(path('ed1/vendor-factory-backup-20261004/factory.py.original'))
    print('FACTORY_PRESENT', factory is not None, 'FACTORY_BACKUP_VALID', backup == EXPECTED_FACTORY)
    print('FACTORY_MATCHES_INSPECTED', factory == EXPECTED_FACTORY)
    if backup != EXPECTED_FACTORY:
        fail('TRACE_FACTORY_BACKUP_NOT_VERIFIED')
    if factory is not None and factory != EXPECTED_FACTORY:
        fail('TRACE_FACTORY_SOURCE_CHANGED')
    if factory is not None:
        print('TRACE_FACTORY_PRESERVED_NOT_IMPORTED')
    if digest(path('main.py')) != EXPECTED_MAIN:
        fail('TRACE_ROOT_MAIN_CHANGED')

def run_trace():
    print('HH_ED1_V2_RUNTIME_TRACE_V3')
    import device_config as config
    preflight(config)
    if os.uname().machine != 'HaaS506-ED1 module V2.1.6 with ESP32S3':
        fail('TRACE_PHYSICAL_FIRMWARE_MISMATCH')
    print('TRACE_PREFLIGHT_OK', os.uname().machine)
    if 'application' in sys.modules:
        print('TRACE_EXISTING_APP_MODULE', getattr(sys.modules['application'], '__file__', 'unknown'))
        print('TRACE_STOPPED_APPLICATION_ALREADY_IMPORTED')
        return
    protected_files = {name: digest(path(name)) for name in ('main.py', 'boot.py', 'device_config.py', 'factory.py', 'ed1/vendor-factory-backup-20261004/factory.py.original')}
    import main as launcher
    selected = launcher.select_slot(config.APP_ROOT, config.HARDWARE, config.VENDOR_FIRMWARE,
        getattr(config, 'CONFIG_SCHEMA', 'HH-CONFIG-v1'), getattr(config, 'LAUNCHER_VERSION', '1.0.0'),
        getattr(config, 'MANUAL_OPERATOR_PROFILE', False))
    state = selected['state']
    if state.get('status') != 'HEALTHY' or state.get('active_version') != '1.1.0' or state.get('pending_slot') is not None:
        fail('TRACE_APPLICATION_STATE_CHANGED')
    manager = launcher._manager(config.APP_ROOT, config.HARDWARE, config.VENDOR_FIRMWARE,
        getattr(config, 'CONFIG_SCHEMA', 'HH-CONFIG-v1'), getattr(config, 'LAUNCHER_VERSION', '1.0.0'),
        getattr(config, 'MANUAL_OPERATOR_PROFILE', False))
    manager.verify_slot(selected['slot'], state['active_version'], state.get('active_package_sha256'))
    print('TRACE_SELECTED_APP', selected['slot'], state['active_version'])
    for directory in (getattr(config, 'SUPPORT_PATH', path('ed1/support')), selected['path']):
        if directory not in sys.path:
            sys.path.insert(0, directory)
    import network_runtime
    from wifi_runtime import Client
    class TraceClient(Client):
        def _call(self, operation, *args, **kwargs):
            try:
                return super()._call(operation, *args, **kwargs)
            except Exception as error:
                print('MQTT_IO_ERROR', getattr(operation, '__name__', 'operation'), error_summary(error))
                raise
        def connect(self, *args, **kwargs):
            print('MQTT_CONNECT_BEGIN')
            try:
                value = super().connect(*args, **kwargs)
                print('MQTT_CONNECT_OK')
                return value
            except Exception as error:
                print('MQTT_CONNECT_ERROR', error_summary(error))
                raise
    print('RUNTIME_BUILD_BEGIN')
    runtime = network_runtime.Runtime(config, mqtt_client_class=TraceClient)
    print('RUNTIME_BUILD_OK', runtime.network_mode)
    raw_lte = runtime.lte
    class TraceLTE:
        reported = None
        status_value = None
        def __getattr__(self, name):
            return getattr(raw_lte, name)
        def active(self, enabled):
            print('LTE_ACTIVE_BEGIN', enabled)
            try:
                value = raw_lte.active(enabled)
                print('LTE_ACTIVE_OK')
                return value
            except Exception as error:
                print('LTE_ACTIVE_ERROR', error_summary(error))
                raise
        def connect_unb(self):
            print('LTE_CONNECT_UNB_BEGIN')
            try:
                value = raw_lte.connect_unb()
                print('LTE_CONNECT_UNB_RETURN', value if type(value) in (bool, int, type(None)) else type(value).__name__)
                return value
            except Exception as error:
                print('LTE_CONNECT_UNB_ERROR', error_summary(error))
                raise
        def isconnected(self):
            value = raw_lte.isconnected()
            self.reported = value if type(value) in (bool, int, type(None)) else type(value).__name__
            return value
        def status(self):
            value = raw_lte.status()
            self.status_value = value if type(value) in (bool, int, type(None)) else type(value).__name__
            return value
    runtime.lte = TraceLTE()
    ntp = runtime._ntptime()
    if ntp is not None:
        class TraceNTP:
            host = 'ntp.aliyun.com'
            timeout = 5
            def settime(self):
                ntp.host, ntp.timeout = self.host, self.timeout
                print('NTP_BEGIN', self.host)
                try:
                    value = ntp.settime()
                    print('NTP_OK', time.gmtime())
                    return value
                except Exception as error:
                    print('NTP_ERROR', error_summary(error))
                    raise
        runtime.ntptime_module = TraceNTP()
    else:
        print('NTP_MODULE_ABSENT')
    original_prepare = runtime.prepare
    previous_state = [None]
    def prepare():
        value = original_prepare()
        status = (runtime.lte_phase, runtime.network_connected, value is True, runtime.lte.reported, runtime.lte.status_value)
        if status != previous_state[0]:
            print('NETWORK_STATE', status)
            previous_state[0] = status
        return value
    runtime.prepare = prepare
    print('APPLICATION_START_BEGIN')
    app = None
    try:
        result = launcher.run(runtime=runtime, config=config, iterations=1, sleep_ms=0)
        if not isinstance(result, dict) or 'application' not in result:
            print('APPLICATION_START_RESULT', safe_code(result))
            return
        app = result['application']
        print('APPLICATION_START_OK', time.gmtime())
        started = time.ticks_ms()
        last_markers = None
        progress_due = 0
        while time.ticks_diff(time.ticks_ms(), started) < DURATION_MS:
            markers = tuple(app.step())
            if markers != last_markers:
                print('APP_MARKERS', markers, 'ERROR', safe_code(app.last_error))
                last_markers = markers
            elapsed = time.ticks_diff(time.ticks_ms(), started)
            if elapsed >= progress_due:
                print('TRACE_SECONDS', elapsed // 1000)
                progress_due = elapsed + 10000
            time.sleep_ms(100)
        print('TRACE_FINAL_CONFIG_REVISION', app.current.get('seq') if app.current else None)
        print('TRACE_FINAL_ERROR', safe_code(app.last_error))
    except Exception as error:
        print('TRACE_ERROR', error_summary(error))
        printer = getattr(sys, 'print_exception', None)
        if callable(printer):
            try:
                try:
                    import io
                except ImportError:
                    import uio as io
                captured = io.StringIO()
                printer(error, captured)
                writer = RedactedWriter(config)
                writer.write(captured.getvalue())
                writer.flush()
            except Exception:
                print('TRACEBACK_CAPTURE_UNAVAILABLE')
    finally:
        if app is not None:
            app._disconnect()
    same_files = protected_files == {name: digest(path(name)) for name in protected_files}
    print('TRACE_DONE_STARTUP_FILES_UNCHANGED', same_files)

if __name__ == '__main__':
    try:
        run_trace()
    except Exception as error:
        print('TRACE_STOPPED', error_summary(error))

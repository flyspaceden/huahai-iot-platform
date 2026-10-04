"""Read only vendor startup references; do not import or run main/factory.

Run in Thonny without saving to the device. String literals unrelated to the
startup entrypoint and sensitive lines are omitted from the output.
"""
SAFE_LITERALS = ('main', 'main.py', '/main.py', '__main__', '__name__', 'factory', 'factory.py', '/factory.py', 'boot.py')
SENSITIVE_WORDS = ('password', 'passwd', 'secret', 'token', 'ssid', 'apn', 'credential', 'control_key', 'mqtt_user')

def redact_source(line):
    if any(word in line.lower() for word in SENSITIVE_WORDS):
        return '<sensitive line omitted>'
    line = line.split('#', 1)[0]
    out = ''
    i = 0
    while i < len(line):
        if line[i] not in ('"', "'"):
            out += line[i]
            i += 1
            continue
        quote = line[i]
        i += 1
        value = ''
        while i < len(line) and line[i] != quote:
            if line[i] == '\\' and i + 1 < len(line):
                value += line[i:i + 2]
                i += 2
            else:
                value += line[i]
                i += 1
        if i < len(line):
            i += 1
        out += quote + (value if value in SAFE_LITERALS else '<literal>') + quote
    return out[:350]

def relevant(line):
    value = line.strip()
    if not value or value.startswith('#'):
        return False
    return value.startswith(('import ', 'from ', 'def ', 'if ', 'elif ', 'else:', 'try:', 'except ', 'while ')) or any(token in value for token in ('main', 'factory', '__name__', '_thread', 'exec(', 'execfile(', '.active(', '.connect(', '.connect_unb(', 'network.LTE'))

def read_startup(path):
    try:
        with open(path, 'rb') as stream:
            raw = stream.read(32769)
        if len(raw) > 32768:
            print('SOURCE_TOO_LARGE', path)
            return
        print('STARTUP_SOURCE_BEGIN', path)
        count = 0
        for number, line in enumerate(raw.decode('utf-8').splitlines(), 1):
            if relevant(line):
                print('SOURCE', number, redact_source(line))
                count += 1
                if count >= 100:
                    print('SOURCE_LIMIT_REACHED')
                    break
        print('STARTUP_SOURCE_END', path)
    except Exception as error:
        print('SOURCE_READ_ERROR', path, type(error).__name__)

def main():
    print('HH_ED1_V2_VENDOR_BOOT_READ_ONLY_V1')
    read_startup('/boot.py')
    read_startup('/factory.py')
    print('DONE_NO_IMPORT_MAIN_NO_NETWORK_NO_WRITES')

if __name__ == '__main__':
    main()

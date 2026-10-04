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

def entry_reference(line):
    value = line.strip()
    if not value or value.startswith('#'):
        return False
    return any(token in value for token in ('main', '__name__', 'exec(', 'execfile(', 'start_new_thread'))

def focused_lines(lines):
    # Always inspect the complete source before choosing output. Factory test
    # helpers earlier in the file must not consume the entrypoint budget.
    selected = set(range(max(0, len(lines) - 80), len(lines)))
    references = [i for i, line in enumerate(lines) if entry_reference(line)]
    for index in references:
        selected.update(range(max(0, index - 2), min(len(lines), index + 4)))
    return sorted(selected), len(references)

def read_startup(path):
    try:
        with open(path, 'rb') as stream:
            raw = stream.read(32769)
        if len(raw) > 32768:
            print('SOURCE_TOO_LARGE', path)
            return
        print('STARTUP_SOURCE_BEGIN', path)
        lines = raw.decode('utf-8').splitlines()
        indices, references = focused_lines(lines)
        print('SOURCE_LINE_COUNT', len(lines), 'ENTRY_REFERENCE_COUNT', references)
        for index in indices:
            line = lines[index]
            if line.strip() and not line.lstrip().startswith('#'):
                print('SOURCE', index + 1, redact_source(line))
        print('STARTUP_SOURCE_END', path)
    except Exception as error:
        print('SOURCE_READ_ERROR', path, type(error).__name__)

def main():
    print('HH_ED1_V2_VENDOR_BOOT_READ_ONLY_V2_FOCUSED')
    read_startup('/boot.py')
    read_startup('/factory.py')
    print('DONE_NO_IMPORT_MAIN_NO_NETWORK_NO_WRITES')

if __name__ == '__main__':
    main()

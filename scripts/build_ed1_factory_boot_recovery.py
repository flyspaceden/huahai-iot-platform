"""Generate the target-pinned switch/restore scripts for field recovery."""
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'output/factory-boot-recovery-20261004'

def main():
    raw = (ROOT / 'scripts/ed1_v2_factory_boot_switch.py').read_text()
    if raw.count("ACTION = 'switch'") != 1:
        raise SystemExit('ACTION_TEMPLATE_INVALID')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    files = {
        'ED1-V2-切换平台启动.py': raw,
        'ED1-V2-恢复厂家测试.py': raw.replace("ACTION = 'switch'", "ACTION = 'restore'", 1),
        '操作说明.txt': '仅用于已核验的华海/永兴ED1-V2-0001。\n\n'
        '1. 在连接盒子的电脑上用Thonny打开“ED1-V2-切换平台启动.py”，运行编辑器内容，不保存到盒子。\n'
        '2. 看到FACTORY_ENTRY_BACKED_UP或ALREADY_SWITCHED，以及MAIN_PRIVATE_CONFIG_AND_STATE_UNCHANGED后，关闭Thonny并断开USB调试连接。\n'
        '3. 使用盒子正常独立电源断电重上电一次，不点击运行；核对后台出现新运行回报、目标/实际1/1与新溶氧读数。\n\n'
        '脚本只把已核验的factory.py移到/ed1/vendor-factory-backup-20261004/factory.py.original，保留原内容。不会改main.py、boot.py、私有身份、应用槽、配置、队列或探头地址。\n'
        '若输出FACTORY_STARTUP_SWITCH_STOPPED，先把完整输出发给维护者，不删除任何文件。\n'
        '恢复厂家测试仅在需要回退时运行“ED1-V2-恢复厂家测试.py”，再独立重上电；备份仍保留。正常切换时不要运行恢复脚本。\n',
    }
    manifest = {}
    for name, text in files.items():
        data = text.encode('utf-8')
        if name.endswith('.py'):
            compile(data, name, 'exec')
        (OUTPUT / name).write_bytes(data)
        manifest[name] = {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}
    (OUTPUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    archive = OUTPUT / 'ED1-V2-平台自启切换与恢复.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for name in files:
            bundle.write(OUTPUT / name, name)
        bundle.write(OUTPUT / 'manifest.json', 'manifest.json')
    print('RECOVERY_ARCHIVE', archive)
    print('RECOVERY_SHA256', hashlib.sha256(archive.read_bytes()).hexdigest())
    print('SWITCH_SHA256', manifest['ED1-V2-切换平台启动.py']['sha256'])

if __name__ == '__main__':
    main()

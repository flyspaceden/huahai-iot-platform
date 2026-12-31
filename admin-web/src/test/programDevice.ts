// 装过程序的假 ED2 盒子：根目录放仓库真的 app_slots.py、config_store.py；用真的启动器看它通电会起哪一版。
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { Buffer } from 'node:buffer'
import { readFileSync } from 'node:fs'
import { writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import type { AppRelease } from '../boxProgram'
import { fakeBox, renderedConfig } from './gatewayDevice'

export const sha = (text: string) => createHash('sha256').update(text).digest('hex')

export function release(version: string, files: Record<string, string>): AppRelease {
  const entries = Object.entries(files).map(([path, body]) => ({ path, size: Buffer.from(body).length, sha256: sha(body) }))
  // 登记原文带中文以外的空格和换行：重新排版指纹就变了
  const manifest_raw = JSON.stringify({ schema: 'HH-APP-PACKAGE-v1', version, target_hardware: 'ED2-V1', vendor_firmware_min: '0.1.1', vendor_firmware_max: '0.1.1', config_schema_min: 'HH-CONFIG-v1', config_schema_max: 'HH-CONFIG-v1', min_launcher_version: '1.0.0', files: entries, total_size: entries.reduce((sum, file) => sum + file.size, 0) }, null, 1) + '\n'
  return { version, target_hardware: 'ED2-V1', manifest_raw, package_sha256: sha(manifest_raw), files: entries.map(file => ({ ...file, content_b64: Buffer.from(files[file.path]).toString('base64') })) }
}
export const OLD = release('2.3.0-ed2', { 'application.py': 'VERSION = "old"\n' })
export const NEW = release('2.5.0-ed2', { 'application.py': 'VERSION = "new"\n' + '# 填充\n'.repeat(60), 'net_switch.py': 'pass\n', 'lib/more.py': 'pass\n' })
export const OTHER = release('2.4.0-ed2', { 'application.py': 'VERSION = "other"\n' })

/** 在电脑上用真的 main.py / app_slots.py 对着盒子的文件跑一句。 */
export const firmware = (root: string, code: string, ...args: string[]) => execFileSync('python3', ['-c', `
import sys, json, os
sys.dont_write_bytecode = True
sys.path.insert(0, '../firmware/ed1_v2')
import main
root = os.path.realpath(sys.argv[1]) + '/ed1'
m = main._manager(root, 'ED2-V1', '0.1.1')
${code}
`, root, ...args], { input: '' }).toString().trim()
/** 现在通电会起哪一版：照启动器选位置，并把整份程序的指纹核一遍。 */
export const boots = (root: string) => firmware(root, `
s = main.select_slot(root, 'ED2-V1', '0.1.1')
st = s['state']
m.verify_slot(s['slot'], st['pending_version'] or st['active_version'], st['pending_package_sha256'] or st['active_package_sha256'])
print((st['pending_version'] or st['active_version']) + ' ' + st['status'])`)
export const stage = (root: string, item: AppRelease, run: string) => firmware(root, `
raw = sys.argv[2].encode(); files = json.loads(sys.argv[3])
class Local:
    def fetch(self, path, grant=None): return files[path].encode()
m.transport = Local()
import os
src = root + '/apps/candidate'
for path, body in files.items():
    os.makedirs(os.path.dirname(src + '/' + path), exist_ok=True); open(src + '/' + path, 'w').write(body)
${run}`, item.manifest_raw, JSON.stringify(Object.fromEntries(item.files.map(file => [file.path, Buffer.from(file.content_b64, 'base64').toString()]))))

/** 正在用 2.3.0-ed2 的盒子。 */
export async function installedBox(extraConfig = '') {
  const box = await fakeBox('ED2')
  await writeFile(join(box.root, 'device_config.py'), renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8')) + extraConfig)
  for (const name of ['app_slots.py', 'config_store.py', 'main.py']) await writeFile(join(box.root, name), readFileSync('../firmware/ed1_v2/' + name, 'utf8'))
  stage(box.root, OLD, `m.bootstrap(src, json.loads(raw), raw); m.trial_boot(); m.mark_healthy(); import shutil; shutil.rmtree(src)`)
  return box
}

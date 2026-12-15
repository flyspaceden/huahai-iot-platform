import { usableConfiguration, type InstallationCheckpoint } from './SensorConfigurationWorkspace'
import type { DocumentCheckpoint } from './SensorDocumentUploader'

/** busCount：这台盒子有几路 485，只用于显示名称 */
export type Connection = { gatewayId: string; busId: string; address: number; busCount?: number }
export type OnboardingTask = Connection & {
  step: number; draftId: string; modelKey: string; pointId: string; newPoint: string
  pointRequestKey: string; assetId: string; installation?: InstallationCheckpoint; document?: DocumentCheckpoint
}
export const emptyTask = (gatewayId = ''): OnboardingTask => ({ step: 0, gatewayId, busId: '', address: 0,
  pointId: '', newPoint: '', draftId: '', modelKey: '', assetId: '', pointRequestKey: crypto.randomUUID() })
const bounded = (value: unknown, max = 200): value is string => typeof value === 'string' && value.length <= max

// A same-tab checkpoint, never a source of authority. No passwords, documents,
// cookies or raw frames are stored. All IDs/config revisions are re-read from
// authorized APIs; no write is replayed on restore. Unknown saves retain the
// exact prepared payload and idempotency key for an explicit identical retry.
export function restoreTask(key: string | undefined): OnboardingTask | undefined {
  if (!key) return
  try {
    const raw = sessionStorage.getItem(key)
    if (!raw || raw.length > 200000) return
    const { task, at } = JSON.parse(raw)
    if (!Number.isFinite(at) || Date.now() - at > 7 * 86400000 || at > Date.now() + 30000 || !task || ![0, 1, 2, 3].includes(task.step)) return
    if (!['gatewayId', 'busId', 'draftId', 'modelKey', 'pointId', 'newPoint', 'assetId', 'pointRequestKey'].every(k => bounded(task[k])) || !Number.isInteger(task.address) || task.address < (task.step < 2 ? 0 : 1) || task.address > 247) return
    const doc = task.document
    if (doc && (!bounded(doc.organizationId) || !Array.isArray(doc.ids) || doc.ids.length > 9 || !doc.ids.every((v: unknown) => bounded(v)) || !['parseKeys', 'extractionKeys'].every(k => Array.isArray(doc[k]) && doc[k].length <= 32 && doc[k].every((pair: unknown) => Array.isArray(pair) && pair.length === 2 && pair.every(v => bounded(v)))))) return
    const install = task.installation
    if (install && (!bounded(install.assetId) || !bounded(install.requestKey) || !Number.isInteger(install.revision)
      || !bounded(install.pointId) || !bounded(install.newPoint) || !bounded(install.busId) || !Number.isInteger(install.address)
      || !Number.isInteger(install.interval) || typeof install.enabled !== 'boolean' || !Array.isArray(install.selected) || install.selected.length > 64 || !install.selected.every((v: unknown) => bounded(v))
      || (install.preview && (!usableConfiguration(install.preview.target) || !['added', 'changed', 'removed'].every(k => Array.isArray(install.preview[k]) && install.preview[k].every((v: unknown) => bounded(v))))))) return
    if (install && (install.pointId !== task.pointId || install.address !== task.address || install.busId !== task.busId)) return
    if (install?.preview) {
      const device = install.preview.target.devices.find((d: { asset_id: string }) => d.asset_id === install.assetId)
      if (!device || device.point_id !== task.pointId || device.bus_id !== task.busId || device.modbus_address !== task.address || `${device.template.template_id}:${device.template.version}` !== task.modelKey) return
    }
    return task as OnboardingTask
  } catch { return }
}
export function storeTask(key: string | undefined, task: OnboardingTask) {
  if (!key) return false
  try { sessionStorage.setItem(key, JSON.stringify({ task, at: Date.now() })); return true } catch { return false }
}
/**
 * 本次接入进度的存放键（按账号 + 公司 + 基地 + 塘口，同一标签页内有效）。
 * 加探头引导只给一台盒子加探头：再按盒子分开（gatewayId），同一口塘的两台盒子互不接续、互不清理。
 * 引导清理进度时用同一个键。
 */
export function sensorTaskKey(accountId: string, organizationId: string, stationId: string, unitId?: string, gatewayId?: string) {
  return `hh-sensor-task:v1:${accountId}:${organizationId}:${stationId}${unitId ? ':' + unitId : ''}${gatewayId ? ':box:' + gatewayId : ''}`
}
/** 记录是不是“上次保存结果还没确认”（原流程靠它用同一请求核对，避免重复保存）。 */
export const pendingSave = (task: OnboardingTask | undefined) => task?.step === 2 && !!task.installation?.preview
export function clearTask(key: string | undefined) {
  if (!key) return
  try { sessionStorage.removeItem(key) } catch { /* 存储不可用时本来也记不住 */ }
}

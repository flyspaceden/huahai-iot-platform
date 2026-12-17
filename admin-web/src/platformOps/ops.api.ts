// 平台运维三页共用：跨公司打开盒子、地址栏、型号资料的读法和叫法。请求都在 devices.api 里。
import { adminApi } from '../api'
import { readAuthorizedCollection } from '../api/http'
import type { ModelExtras, PlatformModel, UseKind, AddressProfile } from '../devices/devices.api'
import { probeReferenceName } from '../probeReference'
import { usableTemplate, type Catalog, type Published } from '../SensorTemplateWorkspace'
import type { ProtocolMetric } from '../types'

export const param = (key: string) => new URLSearchParams(window.location.search).get(key) ?? ''
export function writeParam(key: string, value: string) {
  const query = new URLSearchParams(window.location.search)
  if (value) query.set(key, value); else query.delete(key)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + query + window.location.hash)
}
/** 打开别家公司的盒子：公司和盒子一起写进地址栏，外壳按 popstate 换公司、换页；后退回到这一页。 */
export function openCompanyBox(organizationId: string, gatewayId: string) {
  window.history.pushState(null, '', '/?' + new URLSearchParams({ workspace: 'device', company_id: organizationId, device_id: gatewayId }) + window.location.hash)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

/* —— 探头型号 —— */
export const USE_KINDS: Record<UseKind, string> = { WATER: '水质', SOIL: '土壤', WEATHER: '气象' }
/** 能在平台上改地址的只有这四种，写错会往探头里写错地方，所以由人对着型号选。 */
export const ADDRESS_PROFILES: Record<AddressProfile, string> = {
  LD758C_ID_0064_V1: 'LD758C pH 电极', LD764C_ID_0064_V2: 'LD764C 电导率', SOIL5_ID_07D0_V1: '五插针土壤探头', HK_TH_ID_000A_V1: '汇控温湿度探头',
}
export type CompanyModel = Published & Partial<ModelExtras>
export type CompanyCatalog = { published: CompanyModel[]; drafts: Catalog['drafts'] }
/** 这家公司的已发布型号（含平台名单里的）和草稿。 */
export const readCatalog = (org: string) => adminApi.read<CompanyCatalog>(`/sensor-model-templates?organization_id=${encodeURIComponent(org)}&summary=true`)
export async function readMetrics(): Promise<ProtocolMetric[]> {
  const rows = await readAuthorizedCollection<Record<string, unknown>>('/metrics'), text = (value: unknown) => typeof value === 'string' || typeof value === 'number' ? String(value) : ''
  return rows.map(row => ({ code: text(row.code), name: text(row.name), unit: text(row.unit), version: text(row.protocol_version), status: row.registry_status === 'ACTIVE' ? '生效' : '待变更', source: 'UNKNOWN' }))
}
/** 能测的项目。 */
export const measures = (template: unknown, metrics: ProtocolMetric[]) =>
  [...new Set(usableTemplate(template)?.outputs.map(item => probeReferenceName(item.metric_code, 'DEVICE') ?? metrics.find(metric => Number(metric.code) === item.metric_code)?.name ?? `指标 ${item.metric_code}`))].join('、')
export const modelKey = (item: Pick<PlatformModel, 'template_id' | 'version'>) => `${item.template_id}@${item.version}`
/** 型号写法；改过版的带上第几版，免得两行一样。 */
export const modelText = (item: { model_name: string; version: number }) => item.model_name + (item.version > 1 ? `（第 ${item.version} 版）` : '')
/** 型号名不分空格和大小写。 */
export const draftName = (item: { model_name: string }) => item.model_name.replace(/\s/g, '').toLowerCase()
/** 没核对完的草稿：同名的放一组，新的在前。 */
export function draftGroups(drafts: CompanyCatalog['drafts']): Array<CompanyCatalog['drafts']> {
  const groups = new Map<string, CompanyCatalog['drafts']>()
  for (const item of [...drafts].sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? ''))) {
    const name = draftName(item)
    groups.set(name, [...groups.get(name) ?? [], item])
  }
  return [...groups.values()]
}

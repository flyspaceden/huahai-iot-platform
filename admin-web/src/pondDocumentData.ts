import { requestScreenDocumentBlob } from './api/http'
import { screenPondFrame, type ScreenPondFrame } from './screenPondData'
import { screenPondUuid } from './screenPondSelection'
import { isLabCategory, isLabScope, type LabCategory, type LabScope } from './labDocumentCategory'

export type PondDocument = { document_id: string; title: string; version: number; current_version: number; asset_id: string; filename: string | null; content_type: 'application/pdf' | 'image/jpeg' | 'image/png'; byte_size: number; sha256: string; created_at: string; download_path: string; category: LabCategory; scope_level: LabScope; valid_until: string | null }
export type PondDocuments = ScreenPondFrame & { unit_id: string; read_only: true; items: PondDocument[]; has_more: boolean; next_cursor: string | null }
const integer = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const row = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)
export function documentPath(frame: ScreenPondFrame, unit: string) { if (!screenPondUuid(frame.station_id) || !screenPondUuid(unit)) throw invalid(); return `/screens/${frame.station_id}/ponds/${unit}/documents` }
const originalPath = (frame: ScreenPondFrame, unit: string, item: Pick<PondDocument, 'document_id' | 'version'>) => `${documentPath(frame, unit)}/${item.document_id}/versions/${item.version}/original`
// 有效期：null 或真实存在的 YYYY-MM-DD 日期
const isoDate = (value: unknown) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && new Date(value + 'T00:00:00Z').toISOString().slice(0, 10) === value
const invalid = () => new Error('本塘资料返回不完整，请重新读取。')

export function parsePondDocuments(value: unknown, expected: ScreenPondFrame, unit: string): PondDocuments {
  screenPondFrame(value, expected.station_id, expected)
  if (!row(value) || value.unit_id !== unit || value.read_only !== true || typeof value.has_more !== 'boolean' || !Array.isArray(value.items) || value.items.length > 100 || (value.has_more ? typeof value.next_cursor !== 'string' || !value.next_cursor || value.next_cursor.length > 4096 : value.next_cursor !== null)) throw invalid()
  for (const item of value.items) {
    if (!row(item) || !screenPondUuid(item.document_id) || !screenPondUuid(item.asset_id) || typeof item.title !== 'string' || !item.title.trim() || item.title.length > 300 || !integer(item.version) || item.current_version !== item.version || (item.filename !== null && (typeof item.filename !== 'string' || item.filename.length > 300)) || !['application/pdf','image/jpeg','image/png'].includes(String(item.content_type)) || !integer(item.byte_size) || item.byte_size > 20_000_000 || typeof item.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(item.sha256) || typeof item.created_at !== 'string' || !item.created_at.includes('T') || !Number.isFinite(Date.parse(item.created_at)) || item.download_path !== originalPath(expected, unit, item as PondDocument)) throw invalid()
  }
  if (new Set(value.items.map(item => item.document_id)).size !== value.items.length) throw invalid()
  // 旧后端不返回分类/归属/有效期：按检测报告、本塘、无有效期处理；返回了就必须合法。
  const items = value.items.map(item => {
    const category = item.category === undefined ? 'LAB_REPORT' : item.category
    const scope = item.scope_level === undefined ? 'UNIT' : item.scope_level
    const validUntil = item.valid_until === undefined ? null : item.valid_until
    if (!isLabCategory(category) || !isLabScope(scope) || (validUntil !== null && !isoDate(validUntil))) throw invalid()
    return { ...item, category, scope_level: scope, valid_until: validUntil } as PondDocument
  })
  return { ...value, items } as PondDocuments
}

export async function loadPondOriginal(frame: ScreenPondFrame, unit: string, item: PondDocument, signal: AbortSignal) {
  if (item.download_path !== originalPath(frame, unit, item)) throw invalid()
  const { blob, headers } = await requestScreenDocumentBlob(item.download_path, signal)
  const scopeHeaders = { 'X-Screen-Scope-Fingerprint': frame.scope_fingerprint, 'X-Screen-Organization-Id': frame.organization_id, 'X-Screen-Station-Id': frame.station_id, 'X-Screen-Unit-Id': unit }
  if (Object.entries(scopeHeaders).some(([name, expected]) => headers.get(name) !== expected)) throw new Error('SCREEN_POND_SCOPE_CHANGED')
  if (headers.get('X-Document-Id') !== item.document_id || headers.get('X-Document-Version') !== String(item.version) || headers.get('X-Asset-Id') !== item.asset_id || headers.get('X-Content-SHA256') !== item.sha256 || headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== item.content_type || blob.size !== item.byte_size) throw new Error('原件身份或大小未匹配，已停止打开，请重新读取。')
  const currentVersion = Number(headers.get('X-Document-Current-Version'))
  if (!integer(currentVersion) || currentVersion < item.version) throw new Error('资料版本未匹配，请重新读取。')
  if (!crypto.subtle) throw new Error('当前浏览器无法校验原件，请更换浏览器。')
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())), byte => byte.toString(16).padStart(2,'0')).join('')
  signal.throwIfAborted()
  if (digest !== item.sha256) throw new Error('原件校验未通过，请重新读取资料。')
  return { blob, currentVersion }
}

export function documentFilename(item: PondDocument) {
  const original = item.filename?.split(/[\\/]/).pop()?.replace(/[\u0000-\u001f\u007f]/g,'').trim()
  return original || item.title.replace(/[\\/\u0000-\u001f\u007f]/g,'').trim() + ({ 'application/pdf': '.pdf', 'image/jpeg': '.jpg', 'image/png': '.png' }[item.content_type])
}

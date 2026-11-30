import { FarmRequestError, type FarmClient } from './api/farm'
import { assertQualityActor, missingQualityReceipt, type QualityRecoveryGuard } from './qualityCommandRecovery'
import type { LabDetail, LabResult, LabSample, QualityOptions, QualityPendingCommand } from './qualityReportTypes'
import { isLabCategory, isLabScope, labCategoryOf, labScopeOf, type LabCategory, type LabScope } from './labDocumentCategory'
export const sampleFields = ['institution', 'report_number', 'sample_number', 'sample_matrix', 'species_name', 'sampled_at', 'sample_date', 'report_date', 'sampling_location'] as const
export const emptyLabSample = (): LabSample => Object.fromEntries(sampleFields.map(key => [key, null])) as unknown as LabSample
export const emptyLabResult = (): LabResult => ({ name: '', raw_result: '', qualifier: 'MISSING', value: null, unit: null, method: null, lod: null, loq: null, page: null, analyte_form: null })
export interface LabV2Sample { sample_id: string; unit_id: string | null; batch_id: string | null; sample: LabSample; results: LabResult[]; dirty_paths: string[]; candidate_id?: string; can_edit?: boolean; protected_paths?: string[]; sample_version?: number }
export interface LabCandidate { candidate_id: string; fields: Record<string, unknown>; evidence: Record<string, Array<{ page_no: number; quote: string }>> }
export interface LabExtractionJob { job_id: string; document_id: string; source_asset_id: string; source_generation: string; status: 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'STALE'; phase: string; model_state?: string; error_code?: string | null; is_current_source: boolean; error: string | null; candidates: LabCandidate[]; issues: Array<{ code?: string; message?: string } | string> }
export interface LabDocumentMeta { category?: LabCategory; scope_level?: LabScope; station_ids?: string[]; unit_ids?: string[]; valid_until?: string | null }
export interface LabV2Version extends LabDocumentMeta { schema_version: 2; document_id: string; version: number; title: string; filename: string | null; asset_id: string; status: 'ACTIVE' | 'INACTIVE'; source: { generation: string }; samples: LabV2Sample[]; asset: { asset_id: string; content_type: string; filename: string | null; byte_size: number; sha256: string } }
export interface LabV2Detail { document: { document_id: string; current_version: number } & LabDocumentMeta; version: LabV2Version; is_historical: boolean; can_open_original: boolean; extraction_job: LabExtractionJob | null; permissions: { can_read_lab: boolean; can_edit_lab: boolean; can_edit_document: boolean; can_edit_any_sample: boolean } }
export type LabAnyDetail = LabDetail & { legacy_sample_id?: string } | LabV2Detail
const uuid = (v: unknown) => typeof v === 'string' && /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(v)
const object = (v: unknown): v is Record<string, unknown> => Boolean(v && typeof v === 'object' && !Array.isArray(v))
/** 资料的分类与归属：取版本自身；仅在没有版本时看资料行；旧资料按检测报告、本塘。 */
export function labMeta(detail: { document?: LabDocumentMeta; version?: LabDocumentMeta } | null | undefined) {
  // 有版本时只看版本自身（历史版本不能借用资料行的当前分类）；缺字段按检测报告、本塘、空。
  const source = detail?.version ?? detail?.document, pick = <K extends keyof LabDocumentMeta>(key: K) => source?.[key]
  const ids = (value: unknown) => Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
  return { category: labCategoryOf({ category: pick('category') }), scope_level: labScopeOf({ scope_level: pick('scope_level') }), station_ids: ids(pick('station_ids')), unit_ids: ids(pick('unit_ids')), valid_until: typeof pick('valid_until') === 'string' ? pick('valid_until') as string : null }
}
export function isLabV2(value: unknown): value is LabV2Detail { return Boolean(object(value) && object(value.version) && value.version.schema_version === 2) }
export function validLabV2(value: unknown): value is LabV2Detail {
  if (!isLabV2(value)) return false
  const v = value.version
  return Boolean(value.document?.document_id === v.document_id && Number.isSafeInteger(value.document.current_version) && Number.isSafeInteger(v.version) && v.version > 0 && (value.extraction_job === null || validExtractionJob(value.extraction_job)) && typeof value.can_open_original === 'boolean' && typeof value.is_historical === 'boolean' && v.asset && v.asset.asset_id === v.asset_id && typeof v.title === 'string' && ['ACTIVE', 'INACTIVE'].includes(v.status) && value.permissions && ['can_read_lab', 'can_edit_lab', 'can_edit_document', 'can_edit_any_sample'].every(key => typeof value.permissions[key as keyof typeof value.permissions] === 'boolean') && (v.category === undefined || isLabCategory(v.category)) && (v.scope_level === undefined || isLabScope(v.scope_level)) && Array.isArray(v.samples) && (v.samples.length > 0 || labMeta(value).category !== 'LAB_REPORT') && v.samples.every(row => uuid(row.sample_id) && Boolean(row.unit_id) !== Boolean(row.batch_id) && object(row.sample) && sampleFields.every(key => Object.hasOwn(row.sample, key) && (row.sample[key] === null || typeof row.sample[key] === 'string')) && Array.isArray(row.results) && typeof row.can_edit === 'boolean') && new Set(v.samples.map(row => row.sample_id)).size === v.samples.length)
}
export function validExtractionJob(v: unknown): v is LabExtractionJob { return Boolean(object(v) && uuid(v.job_id) && uuid(v.document_id) && typeof v.is_current_source === 'boolean' && ['PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'STALE'].includes(String(v.status)) && Array.isArray(v.candidates) && v.candidates.every(row => object(row) && typeof row.candidate_id === 'string' && object(row.fields) && object(row.evidence)) && Array.isArray(v.issues)) }
export function editableSample(row: LabV2Sample): LabV2Sample { return { sample_id: row.sample_id, unit_id: row.unit_id, batch_id: row.batch_id, sample: structuredClone(row.sample), results: structuredClone(row.results), dirty_paths: [], can_edit: row.can_edit } }
export function inputSample(row: LabV2Sample) { return { sample_id: row.sample_id, unit_id: row.unit_id || null, batch_id: row.batch_id || null, sample: Object.fromEntries(sampleFields.map(key => [key, row.sample[key]])), results: structuredClone(row.results), dirty_paths: [...new Set(row.dirty_paths)], ...(row.candidate_id ? { candidate_id: row.candidate_id } : {}) } }
export function markSample(row: LabV2Sample, key: keyof LabSample, value: string | null) { return { ...row, sample: { ...row.sample, [key]: value }, dirty_paths: [...new Set([...row.dirty_paths, 'sample.' + key])] } }
export function addCandidate(candidate: LabCandidate, sampleId: string): LabV2Sample {
  const row: LabV2Sample = { sample_id: sampleId, unit_id: null, batch_id: null, sample: emptyLabSample(), results: [], dirty_paths: [], candidate_id: candidate.candidate_id, can_edit: true }
  for (const [path, value] of Object.entries(candidate.fields)) {
    if (path === 'results') { if (!Array.isArray(value)) throw Error('检测项目条目未完整读取'); row.results = structuredClone(value) }
    else if (path.startsWith('sample.') && sampleFields.includes(path.slice(7) as keyof LabSample) && (value === null || typeof value === 'string')) row.sample[path.slice(7) as keyof LabSample] = value
    else throw Error('原文条目包含不支持字段，请重新读取')
  }
  return row
}
export function upgradeLegacy(value: LabDetail & { legacy_sample_id?: string }): LabV2Detail {
  if (!uuid(value.legacy_sample_id) || !value.permissions.can_edit_lab) throw Error('旧样本标识或更正权限未完整读取，不能升级')
  const v = value.version
  return { ...value, is_historical: Boolean(value.is_historical), extraction_job: null, version: { schema_version: 2, document_id: v.document_id, version: v.version, title: v.title, filename: v.asset?.filename || null, asset_id: v.asset_id, status: v.status, asset: v.asset!, source: { generation: '' }, samples: [{ sample_id: value.legacy_sample_id!, unit_id: v.unit_id, batch_id: v.batch_id, sample: structuredClone(v.sample), results: structuredClone(v.results), dirty_paths: [], can_edit: true }] }, permissions: { can_read_lab: true, can_edit_lab: true, can_edit_document: true, can_edit_any_sample: true } }
}
function comparable(row: LabV2Sample) { return JSON.stringify({ unit: row.unit_id, batch: row.batch_id, sample: sampleFields.map(key => row.sample[key]), results: row.results }) }
export async function assertLabV2CommandAccess(client: FarmClient, company: string, original: QualityPendingCommand, guard: QualityRecoveryGuard, actorChecked = false) {
  const command = structuredClone(original), epoch = client.contextVersion?.(), active = () => guard.active() && client.contextVersion?.() === epoch && !guard.signal?.aborted
  const check = () => { if (!active()) throw new DOMException('账号或公司已变化，原请求保留', 'AbortError') }
  const base = client.organizationPath(company, '/lab-documents'), suffix = command.path.slice(base.length)
  const id = suffix === '' ? '' : /^\/([A-Za-z0-9_-]+)\/versions$/.exec(suffix)?.[1]
  if (command.kind !== 'LAB' || !command.path.startsWith(base) || id === undefined || command.body.schema_version !== 2) throw Error('原多样本请求地址不属于当前公司')
  check(); if (!actorChecked) { await assertQualityActor(client, company, { ...guard, active }); check() }
  const options = await client.request<QualityOptions>(client.organizationPath(company, '/quality-report-options'), 'GET', undefined, guard.signal); check()
  if (!options?.permissions?.can_edit_lab || !Array.isArray(options.unit_options) || !Array.isArray(options.batch_options)) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前没有资料编辑权限，原请求已保留', 403)
  const rows = command.body.samples as LabV2Sample[], category = labCategoryOf(command.body)
  if (!Array.isArray(rows) || (category === 'LAB_REPORT' ? !rows.length : rows.length > 0) || rows.some(row => !uuid(row.sample_id) || !Array.isArray(row.dirty_paths))) throw Error('原样本快照不完整，不能继续')
  let latest: LabV2Detail | null = null
  if (id) { const detail = await client.request<LabAnyDetail>(client.organizationPath(company, '/lab-documents/' + encodeURIComponent(id)), 'GET', undefined, guard.signal); check(); latest = isLabV2(detail) ? detail : upgradeLegacy(detail); if (!validLabV2(latest) || latest.document.document_id !== id) throw Error('当前资料未完整读取，原请求保留') }
  // 旧完整快照不能按最新未改样本反推写意图；版本已前进时只由服务端幂等/CAS确定原结果。
  if (latest && latest.document.current_version > Number(command.body.expected_version)) return { method: 'POST', savedId: id, options, latest: latest.version, detail: latest }
  if (category !== 'LAB_REPORT') {
    // 资质/其他资料只有归属，没有样本：按归属层级核对当前可写范围（最终以服务端为准）。
    const scope = labScopeOf(command.body), ids = (value: unknown) => Array.isArray(value) ? value.map(String) : []
    const writable = scope === 'COMPANY' ? options.permissions.can_edit_company_lab === true
      : scope === 'STATION' ? ids(command.body.station_ids).length > 0 && ids(command.body.station_ids).every(station => (options.station_options ?? []).some(item => item.station_id === station && item.can_edit_lab === true))
        : ids(command.body.unit_ids).length > 0 && ids(command.body.unit_ids).every(unit => options.unit_options.some(item => item.unit_id === unit && item.can_edit_lab))
    if (!writable) throw new FarmRequestError('SCOPE_FORBIDDEN', '资料归属不在当前可写范围，原请求保留', 403)
  }
  if (latest && (['title', 'asset_id', 'status'].some(key => command.body[key] !== latest!.version[key as 'title']) || command.body.filename !== latest.version.filename) && !latest.permissions.can_edit_document) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前不能更改整份资料，原请求保留', 403)
  for (const row of rows) {
    const old = latest?.version.samples.find(item => item.sample_id === row.sample_id), changed = !old || comparable(old) !== comparable(row) || row.dirty_paths.length > 0 || row.candidate_id
    if (!changed) continue
    if (old && !old.can_edit) throw new FarmRequestError('SCOPE_FORBIDDEN', '原样本当前不可更正，原请求保留', 403)
    const same = old && old.unit_id === row.unit_id && old.batch_id === row.batch_id
    if (!same && !(row.unit_id ? options.unit_options.some(item => item.unit_id === row.unit_id && item.can_edit_lab) : options.batch_options.some(item => item.batch_id === row.batch_id && item.can_edit_lab))) throw new FarmRequestError('SCOPE_FORBIDDEN', '样本目标不在当前可写范围，原请求保留', 403)
  }
  if (latest?.version.samples.some(old => !rows.some(row => row.sample_id === old.sample_id) && !old.can_edit)) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前不能移除此样本，原请求保留', 403)
  check(); return { method: 'POST', savedId: id, options, latest: latest?.version || null, detail: latest }
}
export async function continueLabV2(client: FarmClient, company: string, original: QualityPendingCommand, id: string, guard: QualityRecoveryGuard) {
  const command = structuredClone(original), epoch = client.contextVersion?.(), active = () => guard.active() && client.contextVersion?.() === epoch && !guard.signal?.aborted
  const check = () => { if (!active()) throw new DOMException('账号或公司已变化，原请求保留', 'AbortError') }
  const path = client.organizationPath(company, '/lab-documents' + (id ? '/' + encodeURIComponent(id) + '/versions' : ''))
  if (command.kind !== 'LAB' || command.path !== path || command.body.schema_version !== 2) throw Error('原多样本请求地址不属于当前公司')
  check(); let result: unknown
  try { result = await client.request(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(String(command.body.client_command_id))), 'GET', undefined, guard.signal) } catch (e) { check(); if (!missingQualityReceipt(e)) throw e }
  check(); await assertQualityActor(client, company, { ...guard, active }); check()
  if (result) return result
  await assertLabV2CommandAccess(client, company, command, { ...guard, active }, true); check()
  guard.onWrite?.(); return client.request(path, 'POST', command.body, guard.signal)
}
export function mergeLatestSamples(draft: LabV2Sample[], previous: LabV2Sample[], latest: LabV2Sample[]) {
  const changed = (row: LabV2Sample, old: LabV2Sample) => comparable(row) !== comparable(old) || row.dirty_paths.length > 0 || Boolean(row.candidate_id)
  const result: LabV2Sample[] = []
  for (const row of draft) {
    const old = previous.find(item => item.sample_id === row.sample_id), now = latest.find(item => item.sample_id === row.sample_id)
    if (!old || changed(row, old)) { if (now && !now.can_edit) throw Error('所改样本已无更正权限，原稿保留'); result.push(row) }
    else if (now) result.push(editableSample(now))
  }
  for (const now of latest) {
    if (!draft.some(item => item.sample_id === now.sample_id)) {
      if (!previous.some(item => item.sample_id === now.sample_id)) result.push(editableSample(now))
      else if (!now.can_edit) throw Error('当前不能移除该样本，原稿保留')
    }
  }
  if (!result.length) throw Error('当前至少需要保留一个样本')
  return result
}
export function matchingCandidateSample(rows: LabV2Sample[], candidate: LabCandidate) {
  const number = candidate.fields['sample.sample_number']
  if (typeof number !== 'string' || !number.trim()) return -1
  const matches = rows.flatMap((row, index) => row.sample.sample_number === number ? [index] : [])
  return matches.length === 1 ? matches[0] : -1
}
export function emptyCandidateTarget(row: LabV2Sample, saved?: LabV2Sample) {
  return fieldsAreEmpty(row) && (!saved || Array.isArray(saved.protected_paths) && saved.protected_paths.length === 0)
}
function fieldsAreEmpty(row: LabV2Sample) { return sampleFields.every(key => row.sample[key] === null || row.sample[key] === '') && row.results.length === 0 && row.dirty_paths.length === 0 && !row.candidate_id }
export function useCandidateForSample(row: LabV2Sample, candidate: LabCandidate, saved?: LabV2Sample) {
  if (!emptyCandidateTarget(row, saved)) throw Error('当前样本已有填写或人工保护，不覆盖原内容')
  return { ...addCandidate(candidate, row.sample_id), unit_id: row.unit_id, batch_id: row.batch_id }
}

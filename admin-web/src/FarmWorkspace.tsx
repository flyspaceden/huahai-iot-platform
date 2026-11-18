import {isOpaqueIdentifier} from './identifierText'
import JoinApprovalEditor from './JoinApprovalEditor'
import CompanyMemberDirectory from './CompanyMemberDirectory'
import CompanyOwnerIdentity from './CompanyOwnerIdentity'
import Identifier from './Identifier'
import { joinApplicantName, joinRequestTime } from './joinRequestDisplay'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, FarmRequestError, farmError, releaseFarmMediaUrl } from './api/farm'
import { AdminRequestError } from './api/http'
import type { FarmBootstrap, FarmOrganization, FarmPage, FarmReceipt, FarmResource } from './farmTypes'
import ActionPermissions, { samePermissionGrants, type PermissionState } from './ActionPermissions'
import FarmFiles, { type FarmUploadedFile } from './FarmFiles'
import FarmScopeEditor from './FarmScopeEditor'
import FormulaWorkspace, { formulaTemplateVersions } from './FormulaWorkspace'
import FarmTemplateEditor from './FarmTemplateEditor'
import FarmPhotoRegistration from './FarmPhotoRegistration'
import FarmPhotoCorrectionRecovery from './FarmPhotoCorrectionRecovery'
import { photoCorrectionScope, readPhotoCorrection, hasPhotoCorrection, rememberPhotoCorrection, rejectPhotoCorrection, clearPhotoCorrection, restorePhotoCorrectionValues, validatePhotoCorrectionReceipt, resumePhotoCorrection, type PhotoCorrectionDraft } from './photoCorrectionDraft'
import FarmRecordReview from './FarmRecordReview'
import { FarmOperationRecovery, clearFarmOperation, isRecoverableFarmOperation, markFarmOperationRejected, rememberFarmOperation, validateFarmOperationReceipt, type FarmOperationScope, type FarmPendingOperation } from './FarmOperationRecovery'
import { knownContinuationRejection, missingQualityReceipt } from './qualityCommandRecovery'
import FarmSupplementFields from './FarmSupplementFields'
import FarmWaterMonitor from './FarmWaterMonitor'
import FarmResponsibilities from './FarmResponsibilities'
import FarmOverviewSettings from './FarmOverviewSettings'
import FarmSharedTemplates from './FarmSharedTemplates'
import FarmUnitGroupMove from './FarmUnitGroupMove'
import FarmPondMaps from './FarmPondMaps'
import FarmUnitRegistry from './FarmUnitRegistry'
import BatchTraceDetail from './BatchTraceDetail'
import FarmCompanySettings from './FarmCompanySettings'
import StructurePreview from './StructurePreview'
import FarmMaterialSource, { emptyMaterialSource, materialOptions, materialReferenceKeys, materialSelectionKey, type MaterialMode } from './FarmMaterialSource'
import FarmCollectionEquipment, { collectionInstant, collectionTime } from './FarmCollectionEquipment'
import AlertRuleWorkspace from './AlertRuleWorkspace'
import { validSpeciesCatalog, type SpeciesAlertStandard } from './speciesAlertTypes'
import FormulaPreview, { CalculationResults, type CalculationCorrection, type FormulaCalculation } from './FormulaPreview'
import { companyUsers } from './api/functionUsers'
import { inventoryOperationOptions, type InventoryOperation, type InventoryOptionKind } from './inventoryOperationOptions'
import { timeZoneLabel } from './timeZoneLabel'
import QualityReportWorkspace, { qualityViewAllowed } from './QualityReportWorkspace'
import { qualityPermissions, type QualityView } from './qualityReportTypes'
import './farm-workspace.css'
import FarmDailyTotals from './FarmDailyTotals'

type Row = FarmResource
type DailyTotalsAccess = { company: string; actor: string; client: string }
type Tab = 'overview' | 'members' | 'structure' | 'production' | 'inventory' | 'photos' | 'reviews' | 'templates' | 'formulas' | 'iot' | 'tasks' | 'pondMaps' | 'alerts' | QualityView
type Option = { value: string; label: string }
type Field = { key: string; label: string; options?: Option[]; type?: string; required?: boolean; hint?: string; initial?: string }
export type Action = { registryGroup?: { company: string; actorId: string; stationId: string; onDenied: () => void; onReauthorized: (value: FarmBootstrap) => void }; validateReceipt?: (result: Row, body: Row) => void; summary?: ReactNode; inventoryOperation?: InventoryOperation; title: string; path: string; method?: string; fields: Field[]; payload?: (values: Record<string, string>) => Record<string, unknown>; hint?: string; initial?: Record<string, string>; job?: boolean; production?: boolean; units?: Row[]; businessTimezones?: Record<string, string>; templates?: Row[]; eventType?: string; calculationCorrections?: CalculationCorrection[]; sourceReadAllowed?: boolean; supplementAllowed?: boolean; groups?: Row[]; materialCorrections?: Array<{ index: number; mode: MaterialMode; original: Record<string, string> }>; allocationCorrection?: { original: Record<string, string>; unit_id: string; quantity_kg: string; record_id: string; revision: number }; transferCorrection?: { original: Row; targets: Array<{ unit_id: string; original: Row }> } }
type TransferTarget = { key: string; unit_id: string; count: string; weight_kg?: string; measurement_basis?: string; originalUnitId?: string; original?: Row; needsUnitSelection?: boolean }
const tabs: Array<[Tab, string]> = [['overview', '生产概览'], ['reports', '报告中心'], ['labDocuments', '检测资料'], ['reportStandards', '标准依据'], ['alerts', '预警'], ['members', '公司与成员'], ['structure', '基地与生产单元'], ['pondMaps', '基地分布图'], ['production', '批次与作业'], ['inventory', '饲料与仓库'], ['photos', '照片管理'], ['reviews', '复核与差异'], ['templates', '物种与模板'], ['formulas', '公司公式设置'], ['iot', '物联网与预警'], ['tasks', '资料与点数']]
const onlyPhotoPermissions = (permissions: string[]) => permissions.length > 0 && permissions.every(code => code.startsWith('photos.'))
const alertConfigurationPermissions = ['iot.alert_points.read', 'iot.alert_points.configure', 'iot.alert_imports.read', 'iot.alert_imports.edit', 'iot.alert_rules.edit', 'iot.alert_rules.activate', 'iot.alert_baselines.edit', 'iot.alert_baselines.confirm', 'iot.weather.configure', 'iot.alerts.standard_configure']
const terms: Record<string, string> = { POSTED: '已生效', VOIDED: '已撤销', PENDING: '待复核', EXEMPT: '免复核', VERIFIED: '复核无误', NEEDS_CORRECTION: '需更正', ACTIVE: '进行中', CLOSED: '已结束', COMPLETED: '已结束', CLOSURE_CONFLICT: '关闭依据冲突', UNASSIGNED: '未归档', UNIT_ONLY: '已归档到塘', UNIT_CYCLE: '已归档', RETRACTED: '已撤销', ASSIGNED: '已归档', AUTO: '自动归档', MANUAL: '人工更正', STOCK: '放养／进场', SUPPLEMENT: '补苗', TRANSFER: '分塘／转塘', WAREHOUSE_TRANSFER: '调拨', HARVEST: '捕捞／出栏／采收', MORTALITY: '死亡', FEED: '实际投喂', CLOSE_CYCLE: '结束本轮', OBSERVATION: '观察', PURCHASE: '采购入库', ISSUE: '领料', RETURN: '退料', QUEUED: '排队中', RUNNING: '处理中', SUCCEEDED: '已完成', FAILED: '失败', UNAVAILABLE: '服务不可用', REPORTED: '报数', ESTIMATED: '估数', MEASURED: '实测', ORG_ADMIN: '公司管理员', COMPANY_ADMIN: '业务管理人员', PERMISSION_OWNER: '公司最高负责人', MANAGER: '生产管理员', PHOTO_MANAGER: '照片管理人员', FARMER: '成员', MEMBER: '成员', ALL_COMPANY: '公司全部范围', ALL: '公司全部范围', SCOPED: '按授权范围', NORMAL: '普通', ABNORMAL: '异常', OTHER: '其他', CAMERA: '相机拍摄', ALBUM: '相册选择', UNKNOWN: '未获取', DEVICE: '设备时间', EXIF: '原图时间', USER_REPORTED: '人工填写' }
const labels: Record<string, string> = { is_company_permission_owner: '公司总管理员', business_timezone: '基地业务时区', job_id: '任务编号', organization_id: '公司', client_job_id: '本机任务编号', result_asset_id: '结果文件编号', batch_code: '批次号', scopes: '资源范围', unit_id: '生产单元', unit_name: '归属单元', group_id: '管理组', station_id: '基地', batch_id: '批次编号', species_id: '物种', warehouse_id: '仓库', lot_id: '饲料批号', line_id: '领料行编号', issue_line_id: '领料行编号', revision_id: '交接版本编号', current_version: '当前版本', current_revision: '当前版本资料', record: '记录资料', record_kind: '记录类型', production_lines: '生产明细', inventory_lines: '仓库明细', media: '附件', reviews: '复核历史', items: '明细', next_cursor: '后续页', has_more: '还有更多记录', to_unit_id: '接收单元', public_join_enabled: '公开可申请', public_summary: '公开简介', assignment_state: '归档状态', error_code: '失败原因', review_requirement: '复核要求', template_id: '模板', fields: '字段', required_attachments: '最少附件数量', name: '名称', status: '状态', code: '编号', record_id: '记录', revision: '内容版本', version: '档案版本', assignment_version: '归属版本', effect_status: '生效状态', review_status: '复核状态', occurred_at: '发生时间', received_at: '接收时间', created_at: '创建时间', event_type: '作业类型', document_type: '单据类型', note: '备注', reason: '原因', quantity_kg: '公斤', count: '数量', weight_kg: '人工重量（公斤）', quantity_unit: '数量单位', measurement_basis: '数量依据', supplier_name: '来源／供应商', source_reference: '来源凭据', category_code: '业务类别', capture_kind: '取图方式', capture_at: '拍摄时间', time_source: '时间依据', latitude: '纬度', longitude: '经度', accuracy_m: '精度（米）', coordinate_system: '坐标系', assignment_status: '归档状态', unassigned_reason: '未归档原因', role_code: '公司职责', scope_mode: '授权方式', is_reviewer: '公司复核负责人', display_name: '姓名', brand: '品牌', lot_number: '批号', warehouse_type: '仓库类型', balance_kg: '账面余量（公斤）', issued_kg: '已领', allocated_kg: '已分', used_kg: '已投', returned_kg: '已退', unused_kg: '尚未使用', unallocated_kg: '组未分配', discrepancies: '账实差异', payload: '业务内容', destinations: '去向', sources: '来源', lines: '明细', feeds: '投喂明细', histories: '历史', allowed_actions: '允许操作', business_payload: '业务内容', closure_basis: '结束依据', state: '状态', message: '说明', decision: '复核结论', asset_ids: '文件', model_version: '模型版本', result_count: '图像识别数量', error: '失败原因', is_public: '公开可搜索', accepts_applications: '接受加入申请', public_description: '公开简介' }
Object.assign(terms, { SOURCE_BINDING_CHANGED: '领料批号或去向已变更，需核对原记录', WAREHOUSE_BALANCE_NEGATIVE: '仓库账面不足' })
Object.assign(labels, { applicant_name: '申请人姓名', contact_phone: '联系电话', request_id: '申请编号', join_created_at: '申请时间' })
Object.assign(labels, { source_binding_changed: '领料来源已变化', reason_code: '差异原因', destination_name: '领用位置', units: '各塘明细', received_kg: '已接收（公斤）' })
Object.assign(terms, { BASE_CAPTURE_TIME: '已确认基地拍摄日', CAPTURE_TIME_UNKNOWN: '拍摄时间未知', BASE_UNKNOWN: '所属基地未确认', BASE_TIME_ZONE_UNKNOWN: '基地时区未确认', LEGACY_UNCONFIRMED: '旧记录日期尚未确认', CREATE: '首次登记', AUTO_ASSIGN: '自动归档确认', EXPLICIT_CORRECTION: '人工明确更正' })
Object.assign(terms, { EVENT_BEFORE_CYCLE_START: '开始前仍有作业', EVENT_AFTER_CYCLE_END: '结束后仍有作业', CYCLE_START_AFTER_END: '开始晚于结束', CYCLE_DATE_OVERLAP: '养殖轮次重叠', PERIOD_FROZEN: '按发生时归属冻结', PERIOD_DERIVED: '按有效归属历史确认', EXPLICIT_GROUP: '明确管理组', UNPROVEN: '历史归属依据未确认', NOT_APPLICABLE: '不适用' })
Object.assign(labels, { frozen_group_id: '发生时管理组', group_context_basis: '历史归属依据', date_issue_codes: '日期矛盾', date_issue_revision_id: '日期核对依据', previous_opened_at: '原开始时间', trigger_revision_id: '更正依据版本', from_group_name: '原管理组', to_group_name: '新管理组', effective_at: '换组生效时间' })
Object.assign(terms, { NEEDS_REVIEW: '所属轮次日期待核对', CLEAR: '暂无日期矛盾', ASSIGNMENT_TIME_OUTSIDE_CURRENT_CYCLE: '拍摄时间与本轮边界待核对', CYCLE_VOIDED: '原关联轮次已作废' })
Object.assign(labels, { cycle_date_state: '所属轮次日期', cycle_date_issue_codes: '日期核对事项', frozen_group_name: '发生时管理组名称' })
Object.assign(labels, { capture_local_date: '基地拍摄日', time_zone: '拍摄日期时区', capture_date_basis: '日期依据', date_version: '日期依据版本', capture_date_id: '日期版本编号', current_capture_date_id: '当前日期版本', capture_date_station_id: '日期依据基地', captured_at: '冻结拍摄时刻', assignment_id: '归属版本编号', assignment_reason: '归档依据', basis: '依据类型', cause: '形成原因', created_by: '登记人' })
Object.assign(terms, { INACTIVE: '已停用', SUSPENDED: '已暂停', LEFT: '已离开', APPROVED: '已批准', REJECTED: '已拒绝', AQUACULTURE: '水产', POULTRY: '禽类', LIVESTOCK: '畜牧', CROP: '种植', POND: '塘', COOP: '鸡舍', FIELD: '地块', COMPANY: '公司仓', BASE: '基地仓' })
Object.assign(labels, { category: '类别', result: '结果', unit_type: '单元类型', cycle_id: '塘期', from_warehouse_id: '发出仓库', to_warehouse_id: '接收仓库', recipient_group_id: '领用管理组', recipient_unit_id: '领用塘', return_issue_line_id: '原领料行编号', return_issue_revision_id: '原领料版本编号', return_allocation_id: '原分料编号', return_allocation_revision_id: '原分料版本编号', source_binding_revision_id: '来源交接版本编号', allocation_id: '分料编号', allocation_revision_id: '分料版本编号' })
Object.assign(labels, { opened_at: '开始时间', closed_at: '结束时间', open_record_id: '开始依据记录', close_record_id: '结束依据记录', void_record_id: '作废依据记录', lifecycle_events: '轮次变更历史' })
const photoMainKeys = ['assignment_state', 'category_code', 'unit_name', 'frozen_group_name', 'note']
const jobTechnicalKeys = ['job_id', 'organization_id', 'created_by', 'client_job_id', 'result_asset_id']
Object.assign(labels, { known_count: '已记数量小计', known_weight_kg: '已记重量小计（公斤）', count_is_complete: '数量是否记全', weight_is_complete: '重量是否记全', business_date: '日期', event_count: '作业笔数', feed_kg: '投喂公斤', direction: '方向' })
Object.assign(terms, { FEED_BEFORE_ISSUE: '投喂时间早于所引领料，请核对', FEED_BEFORE_ALLOCATION: '投喂时间早于所引分料，请核对' })
const str = (value: unknown) => value === null || value === undefined ? '' : String(value)
const memberStatusText = (value: unknown) => value === 'ACTIVE' ? '有效' : value === 'SUSPENDED' ? '已停用' : value === 'LEFT' ? '已离开' : value
const enumFields = new Set(['status', 'state', 'effect_status', 'review_status', 'review_requirement', 'assignment_state', 'assignment_status', 'event_type', 'event_types', 'document_type', 'record_kind', 'measurement_basis', 'role_code', 'scope_mode', 'category_code', 'category', 'unit_type', 'warehouse_type', 'capture_kind', 'time_source', 'unassigned_reason', 'group_context_basis', 'date_issue_codes', 'cycle_date_state', 'cycle_date_issue_codes', 'capture_date_basis', 'basis', 'cause', 'reason_code', 'decision', 'operation', 'line_role', 'allowed_actions', 'discrepancies', '作业类型', '生效状态', '复核状态', '数量依据', '行用途', '账实差异', '职责'])
Object.assign(terms, { INITIAL_STOCK_SOURCE_REMOVED: '首放已更正到其他塘，原轮作废', INITIAL_STOCK_SOURCE_RESTORED: '首放已更正回原塘，原轮恢复', INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT: '原轮恢复时已有其他轮次，请核对', INITIAL_STOCK_SOURCE_REMOVED_WITH_FACTS: '首放已移出，原轮仍有后续作业需核对' })
Object.assign(terms, { UNIT_BALANCE_NEGATIVE: '塘内账面数量不足', TRANSFER_QUANTITY_MISMATCH: '转出与接收数量不一致', CYCLE_CLOSED_WITH_RECORDED_BALANCE: '本轮已结束，仍有账面余量', REVERSED_SOURCE_BALANCE_NEGATIVE: '撤销来源后账面数量不足', MATERIAL_USE_EXCEEDS_ISSUE: '领料去向数量超过原领料量', ALLOCATION_EXCEEDS_ISSUE: '分料与组退料合计超过原领料量', MATERIAL_USE_EXCEEDS_ALLOCATION: '使用数量超过原分料量', INITIAL_SOURCE_VOIDED_WITH_DOWNSTREAM_FACTS: '首次放养已撤销，仍有后续作业需核对', DOWNSTREAM_LINEAGE_SOURCE_CHANGED: '下游来源关系已变化' })
Object.assign(labels, {"opened_at":"开始时间","closed_at":"结束时间","open_record_id":"开始依据记录","close_record_id":"结束依据记录","void_record_id":"作废依据记录","lifecycle_events":"轮次变更历史"})
const memberDisplayValue = (row: Row, field: string) => row.is_company_permission_owner === true && field === 'role_code' ? '公司总管理员' : row.is_company_permission_owner === true && field === 'scope_mode' ? '公司全部范围' : row[field]
const factText = (value: unknown, field: string, names: Map<string, string>) => {
  const text = str(value)
  if (field === 'applicant_name') return joinApplicantName(value)
  if (field === 'join_created_at') return joinRequestTime(value)
  if (field === 'state' && text === 'OPEN') return '养殖中'
  if (field === 'status' && text === 'OPEN') return '待处理'
  if (field === 'status' && text === 'RESOLVED') return '已解决'
  if (field === 'direction') return text === 'IN' ? '转入' : text === 'OUT' ? '转出' : text === 'OBSERVATION' ? '观察' : '方向待核对'
  if (['time_zone', 'timezone', 'business_timezone', 'capture_timezone', 'business_timezone_snapshot', 'time_zone_snapshot'].includes(field)) return timeZoneLabel(value)
  if (field === 'document_type' && text === 'TRANSFER') return '调拨'
  if (enumFields.has(field) && Object.hasOwn(terms, text)) return terms[text]
  if (['reason_code', 'error_code'].includes(field)) return Object.hasOwn(terms, text) ? terms[text] : '原因待核对'
  if (['status', 'state'].includes(field) && (/^[A-Z][A-Z0-9_]*$/.test(text) || ['constructor', '__proto__'].includes(text))) return '状态待核对'
  return /_ids?$/.test(field) ? names.get(text) ?? text : text
}
const options = (rows: Row[], key: string): Option[] => rows.map(row => ({ value: str(row[key]), label: str(row.name ?? row.display_name ?? row.lot_number ?? row[key]) })).filter(row => row.value)
const enumOptions = (...values: string[]): Option[] => values.map(value => ({ value, label: terms[value] ?? value }))
const timeField: Field = { key: 'occurred_at', label: '发生时间', type: 'datetime-local', required: true }
const noteField: Field = { key: 'note', label: '备注', type: 'textarea' }
const reasonField: Field = { key: 'reason', label: '更正／撤销原因', required: true, type: 'textarea' }
const nowLocal = () => { const date = new Date(); return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) }
const iso = (value: string) => new Date(value).toISOString()
const localMinute = (value: string) => { const date = new Date(value); return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) }
const correctedTime = (value: string, original: unknown) => typeof original === 'string' && value === localMinute(original) ? original : iso(value)
const abortError = (reason: unknown) => reason instanceof DOMException && reason.name === 'AbortError'
async function transferCycles(client: FarmClient, path: string, unitId: string, signal: AbortSignal) {
  const cycles = new Map<string, Row>(), cursors = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page += 1) {
    const result = await client.request<FarmPage<Row>>(path + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''), 'GET', undefined, signal)
    if (signal.aborted) throw new DOMException('塘口已切换', 'AbortError')
    if (!Array.isArray(result.items) || typeof result.has_more !== 'boolean' || result.items.some(row => typeof row.cycle_id !== 'string' || !row.cycle_id || row.unit_id !== unitId || !['OPEN', 'CLOSED', 'CONFLICT', 'VOIDED'].includes(str(row.state)) || !Number.isFinite(Date.parse(str(row.opened_at))))) throw new Error('塘期资料未完整读取，请重新读取。')
    for (const row of result.items) cycles.set(str(row.cycle_id), row)
    if (cycles.size > 10_000) throw new Error('塘期过多，未能完整读取，请联系管理员。')
    if (!result.has_more) return [...cycles.values()].filter(row => row.state !== 'VOIDED')
    if (!result.next_cursor || cursors.has(result.next_cursor)) throw new Error('塘期分页未完成，请重新读取。')
    cursors.add(result.next_cursor); cursor = result.next_cursor
  }
  throw new Error('塘期分页过多，请联系管理员。')
}
async function photoAssignmentCycles(client: FarmClient, path: string, signal: AbortSignal) {
  const rows = await materialOptions(client, path, signal)
  const validTime = (value: unknown) => typeof value === 'string' && /(?:Z|[+-]\d{2}:\d{2})$/i.test(value) && Number.isFinite(Date.parse(value))
  if (rows.some(row => !row || typeof row.cycle_id !== 'string' || !row.cycle_id || !validTime(row.opened_at) || row.closed_at !== null && !validTime(row.closed_at) || !['OPEN', 'CLOSED', 'CONFLICT', 'VOIDED'].includes(str(row.state)) || Object.keys(row).some(key => !['cycle_id', 'opened_at', 'closed_at', 'state'].includes(key))) || new Set(rows.map(row => row.cycle_id)).size !== rows.length) throw new Error('养殖轮次目录未完整读取，请重试。')
  return rows.map(row => ({ cycle_id: str(row.cycle_id), opened_at: str(row.opened_at), closed_at: row.closed_at === null ? null : str(row.closed_at), state: str(row.state) })).sort((a, b) => Date.parse(b.opened_at) - Date.parse(a.opened_at) || a.cycle_id.localeCompare(b.cycle_id))
}
async function photoAssignmentUnits(client: FarmClient, path: string, signal: AbortSignal) {
  const rows = await materialOptions(client, path, signal), keys = ['unit_id', 'code', 'name', 'station_id', 'station_name', 'group_id', 'group_name', 'unit_type', 'status', 'business_timezone']
  if (rows.some(row => !row || Object.keys(row).length !== keys.length || !keys.every(key => Object.hasOwn(row, key) && (typeof row[key] === 'string' || row[key] === null && ['code', 'business_timezone'].includes(key))) || !row.unit_id || !row.station_id || !row.group_id || !['POND', 'COOP', 'FIELD', 'OTHER'].includes(str(row.unit_type)) || !['ACTIVE', 'INACTIVE'].includes(str(row.status))) || new Set(rows.map(row => row.unit_id)).size !== rows.length) throw new Error('照片归属单元目录未完整读取，请重试。')
  return rows.map(row => Object.fromEntries(keys.map(key => [key, row[key]])))
}
function transferCount(value: string, label: string) {
  if (!/^(?:0|[1-9]\d{0,11})(?:\.\d{1,3})?$/.test(value) || !/[1-9]/.test(value)) throw new Error(label + '须为大于零的数量，最多12位整数、3位小数。')
  return value
}
const photoDay = (photo: Row) => photo.capture_date_basis === 'BASE_CAPTURE_TIME' && /^\d{4}-\d{2}-\d{2}$/.test(str(photo.capture_local_date)) && str(photo.time_zone) ? str(photo.capture_local_date) : '未知拍摄日期'
const photoZone = (photo: Row) => timeZoneLabel(photo.time_zone)
const photoCycleNotice = (photo: Row) => Array.isArray(photo.cycle_date_issue_codes) && photo.cycle_date_issue_codes.includes('CYCLE_VOIDED') ? '原关联轮次已作废' : photo.cycle_date_state === 'NEEDS_REVIEW' ? '所属轮次日期待核对' : ''
async function photoDateHistory(client: FarmClient, path: string, signal: AbortSignal): Promise<FarmPage<Row>> {
  const items: Row[] = [], seen = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page += 1) {
    const result = await client.request<FarmPage<Row>>(path + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''), 'GET', undefined, signal)
    if (!Array.isArray(result.items) || items.length + result.items.length > 10_000) throw new Error('照片日期历史未完整读取，请缩小范围后重试。')
    items.push(...result.items)
    if (!result.has_more) return { items, next_cursor: null, has_more: false }
    if (!result.next_cursor || seen.has(result.next_cursor)) throw new Error('照片日期历史分页未完成，请重新读取。')
    seen.add(result.next_cursor); cursor = result.next_cursor
  }
  throw new Error('照片日期历史过多，未完整读取，请联系管理员。')
}

function Facts({ value, names, depth = 0, field = '' }: { value: unknown; names: Map<string, string>; depth?: number; field?: string }) {
  if (value === null || value === undefined) return <span>{['count', 'weight_kg'].includes(field) ? '未知' : '未提供'}</span>
  if (typeof value === 'boolean') return <span>{value ? '是' : '否'}</span>
  if (typeof value !== 'object') {
    const text = factText(value, field, names)
    const identity = (/(?:^|_)(?:ids?|uuid|sha256|hash)$/.test(field)||/(?:编号|标识|序列号|校验值|记录号)$/.test(field)||isOpaqueIdentifier(value)) && typeof value === 'string' && /^[A-Za-z0-9_.:-]+$/.test(value) && text === value
    const code = ['code', 'batch_code', 'report_number', 'sample_number', 'request_no'].includes(field)
    return identity || code ? <Identifier value={text} label={labels[field] ?? '编号'} /> : <span>{['count','weight_kg','quantity_kg','balance_kg','issued_kg','used_kg','returned_kg','unused_kg','数量','人工重量（公斤）','公斤'].includes(field) ? text.replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '') : text}</span>
  }
  if (depth > 6) return <span>内容层级较多，请展开关联记录查看</span>
  if (Array.isArray(value)) return value.length ? <ol className="farm-fact-list">{value.map((item, index) => <li key={index}><Facts value={item} names={names} depth={depth + 1} field={field} /></li>)}</ol> : <span>无</span>
  return <dl className="farm-facts">{Object.entries(value).filter(([key]) => !/token|secret|password|hash|client_command_id/.test(key)).map(([key]) => <div key={key}><dt>{labels[key] ?? (key.endsWith('_id') ? key.replace(/_id$/, '') + '关联' : key)}</dt><dd><Facts value={memberDisplayValue(value as Row, key)} names={names} depth={depth + 1} field={field === 'extra_values' ? field : key} /></dd></div>)}</dl>
}
function RecordSummary({ value, names }: { value: Row; names: Map<string, string> }) {
  const record = value.record as Row ?? {}, revision = value.current_revision as Row ?? {}, payload = value.payload as Row ?? {}
  const isFeed = (payload.event_type ?? record.record_kind) === 'FEED', isAllocation = record.record_kind === 'ALLOCATION'
  const allocation = isAllocation && value.allocation && typeof value.allocation === 'object' ? value.allocation as Row : null
  const productionLines = value.production_lines as Row[] ?? []
  const time = (input: unknown) => input ? new Date(str(input)).toLocaleString() + (Number.isFinite(new Date(str(input)).getTime()) ? `（电脑时区：${timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}）` : '') : '未提供'
  const named = (id: unknown, provided?: unknown) => provided ?? names.get(str(id)) ?? '名称未提供'
  const isTransfer = (payload.event_type ?? record.record_kind) === 'TRANSFER'
  const amount = (row: Row) => ({ ...(isTransfer ? { 尾数: row.count ?? row.count_value ?? '未知' } : Object.hasOwn(row, 'count') || Object.hasOwn(row, 'count_value') ? { 数量: row.count ?? row.count_value ?? '未报数量' } : {}), ...(row.weight_kg !== null && row.weight_kg !== undefined ? { '人工重量（公斤）': row.weight_kg } : {}), ...(row.quantity_kg !== undefined ? { '公斤': row.quantity_kg } : {}), ...(row.measurement_basis ? { 数量依据: row.measurement_basis } : {}) })
  const lines = [...(value.inventory_lines as Row[] ?? []), ...productionLines].map(row => ({ ...(row.unit_id ? { 生产单元: named(row.unit_id, row.unit_name) } : {}), ...(row.lot_id ? { 饲料批号: named(row.lot_id, row.lot_number) } : {}), ...(row.direction ? { 方向: ({ OUT: '转出', IN: '转入', OBSERVATION: '观察' } as Record<string, string>)[str(row.direction)] ?? '方向待核对' } : {}), ...amount(row), ...(row.line_role ? { 行用途: row.line_role } : {}) }))
  const feedUnit = isFeed && productionLines.length && new Set(productionLines.map(row => row.unit_id)).size === 1 ? productionLines[0] : null
  const feeds = (Array.isArray(payload.feeds) ? payload.feeds as Row[] : []).map(row => {
    const lotName = row.lot_number ?? names.get(str(row.lot_id))
    return { ...(lotName ? { 饲料批号: lotName } : {}), '实际投喂（公斤）': row.quantity_kg ?? '未报公斤' }
  })
  const allocationSummary = allocation ? { 生产单元: named(allocation.unit_id, allocation.unit_name), 原领料组: named(allocation.from_group_id, allocation.from_group_name), 饲料: [allocation.brand, allocation.feed_name].filter(Boolean).join(' / ') || '饲料名称未提供', 饲料批号: named(allocation.lot_id, allocation.lot_number), '实际分料（公斤）': allocation.quantity_kg ?? '分料公斤未提供', 说明: allocation.note === null ? '暂无已保存说明' : allocation.note ?? '说明资料未提供' } : { 分料明细: '本版本未提供分料资料' }
  const operationType = payload.event_type ?? (payload.document_type === 'TRANSFER' ? 'WAREHOUSE_TRANSFER' : payload.document_type) ?? record.record_kind
  const summary = { 作业类型: isAllocation ? '分给各塘' : operationType, 内容版本: value.revision, ...(value.is_historical ? {} : { 生效状态: revision.operation === 'VOID' ? 'VOIDED' : 'POSTED' }), 复核状态: value.review_status, 发生时间: time(revision.occurred_at ?? payload.occurred_at), 接收时间: time(revision.received_at), 原始记录人: record.original_author_name ?? '姓名未提供', 本次提交人: revision.submitted_by_name ?? '姓名未提供', ...(payload.unit_id ? { 生产单元: named(payload.unit_id, payload.unit_name ?? productionLines.find(row => row.unit_id === payload.unit_id)?.unit_name) } : feedUnit ? { 生产单元: named(feedUnit.unit_id, feedUnit.unit_name) } : {}), ...(isFeed || isAllocation ? {} : amount(payload)), ...(payload.note ? { 备注: payload.note } : {}), ...(isAllocation ? allocationSummary : isFeed ? { 投喂明细: feeds.length ? feeds : '本版本未提供投喂明细' } : lines.length ? { 数量明细: lines } : {}), ...(Array.isArray(value.discrepancies) && value.discrepancies.length ? { 账实差异: value.discrepancies } : {}) }
  return <section aria-label="作业主要信息"><Facts value={summary} names={names} /></section>
}
function destinationName(row: Row, names: Map<string, string>) {
  const kind = row.unit_id || str(row.unit_name).trim() ? 'unit' : 'group', name = row[kind + '_name'], id = str(row[kind + '_id'])
  if (typeof name === 'string' && name.trim()) return name
  return names.get(id) && names.get(id) !== id ? names.get(id)! : '领用位置未提供'
}
function Collection({ title, path, client, names, columns, refresh, onDetail, actions }: { title: string; path: string; client: FarmClient; names: Map<string, string>; columns: string[]; refresh: number; onDetail?: (row: Row) => void; actions?: ReactNode }) {
  const [page, setPage] = useState<FarmPage<Row> | null>(null), [error, setError] = useState(''), [loading, setLoading] = useState(true), [cursor, setCursor] = useState(''), [search, setSearch] = useState(''), [retry, setRetry] = useState(0)
  useEffect(() => { setCursor(''); setPage(null) }, [path, refresh])
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('')
    const query = new URLSearchParams(path.split('?')[1] ?? ''); if (cursor) query.set('cursor', cursor)
    client.request<FarmPage<Row>>(path.split('?')[0] + (query.size ? '?' + query : ''), 'GET', undefined, controller.signal).then(result => { if (!controller.signal.aborted) setPage(result) }).catch(reason => { if (!controller.signal.aborted && !abortError(reason)) { setPage(null); setError(farmError(reason)) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [path, refresh, cursor, client, retry])
  const shown = (page?.items ?? []).filter(row => Object.entries(row).some(([field, value]) => [str(value), factText(memberDisplayValue(row, field), field, names), path.split('?')[0].endsWith('/members') && field === 'status' ? str(memberStatusText(value)) : ''].some(text => text.toLowerCase().includes(search.toLowerCase()))))
  return <section className="farm-section" aria-label={title}><div className="farm-section-head"><label className="farm-search"><span className="farm-visually-hidden">搜索本页</span><input value={search} type="search" placeholder="搜索本页名称、类型或状态" onChange={event => setSearch(event.target.value)} /></label>{actions && <div className="farm-actions">{actions}</div>}</div>{error && <p className="form-error" role="alert">{error}<button className="text-button" onClick={() => setRetry(value => value + 1)}>重试</button></p>}{loading && <p role="status">正在读取{title}…</p>}{!loading && !error && <><div className="table-frame"><table><caption>{title}</caption><thead><tr>{columns.map(key => <th key={key}>{labels[key] ?? key}</th>)}{onDetail && <th>操作</th>}</tr></thead><tbody>{shown.map((row, index) => <tr key={str(row.record_id ?? row.photo_id ?? row.user_id ?? row.unit_id ?? row.batch_id ?? index) + ':' + index}>{columns.map(key => <td data-label={labels[key] ?? key} key={key}><Facts value={key === 'status' && path.split('?')[0].endsWith('/join-requests') && row.status === 'PENDING' ? '待审核' : key === 'applicant_name' ? joinApplicantName(row[key]) : key === 'join_created_at' ? row.created_at : key === 'status' && path.split('?')[0].endsWith('/members') ? memberStatusText(row[key]) : key === 'destination_name' ? destinationName(row, names) : key === 'capture_local_date' ? photoDay(row) : key === 'time_zone' ? str(row.time_zone) : key === 'cycle_date_state' ? photoCycleNotice(row) || (row.assignment_state === 'UNIT_ONLY' ? '不关联养殖轮次' : row[key]) : key === 'unit_id' && typeof row.unit_name === 'string' && row.unit_name ? row.unit_name : memberDisplayValue(row, key)} names={names} field={key} /></td>)}{onDetail && <td data-label="操作"><button className="secondary" onClick={() => onDetail(row)}>查看详情</button></td>}</tr>)}</tbody></table></div>{!shown.length && <p className="farm-empty-state">{search ? '本页没有匹配结果，请调整搜索条件。' : '暂无' + title + '。'}</p>}{(cursor || page?.has_more && page.next_cursor) && <div className="farm-pagination"><button className="secondary" disabled={!cursor} onClick={() => setCursor('')}>回到首页</button><span>当前页 {page?.items.length ?? 0} 条</span><button className="secondary" disabled={!page?.has_more || !page.next_cursor} onClick={() => setCursor(page?.next_cursor ?? '')}>下一页</button></div>}</>}</section>
}

export function ActionForm({ action, client, names, inventoryChoices, liveUnits, inventoryWarehouses, onClose, onSaved, onPendingChange, permissions, actorId }: { inventoryChoices: Record<string, Option[]>; liveUnits?: Row[]; inventoryWarehouses: Row[]; permissions: string[]; actorId?: string; action: Action; client: FarmClient; names: Map<string, string>; onClose: () => void; onSaved: (result: Row) => void; onPendingChange: (pending: boolean) => void }) {
  const photoScope = photoCorrectionScope(action.path, actorId, client.local)
  const [photoLoad, setPhotoLoad] = useState<{ draft: PhotoCorrectionDraft | null; error: string }>(() => {
    try { return { draft: photoScope ? readPhotoCorrection(photoScope) : null, error: '' } } catch (failure) { return { draft: null, error: farmError(failure) } }
  })
  const [photoDecision, setPhotoDecision] = useState(photoLoad.draft?.state === 'REJECTED'), [photoNeedsEdit, setPhotoNeedsEdit] = useState(false)
  const photoReplacement = useRef<string | undefined>(undefined), failedPhoto = useRef<string | undefined>(undefined)
  const currentUnits = liveUnits ?? action.units ?? []
  const [rejectedOperation, setRejectedOperation] = useState(false)
  const [values, setValues] = useState<Record<string, string>>(() => photoLoad.draft?.state === 'UNKNOWN' ? photoLoad.draft.values : ({ ...action.initial, ...Object.fromEntries(action.fields.map(field => [field.key, action.initial?.[field.key] ?? field.initial ?? (field.key === 'document_type' && field.options?.length === 1 ? field.options[0].value : field.type === 'datetime-local' ? nowLocal() : '')])) }))
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(photoLoad.draft?.state === 'UNKNOWN'), [latest, setLatest] = useState<Row | null>(null), [templateVersion, setTemplateVersion] = useState<Row | null>(null), [templateLoading, setTemplateLoading] = useState(false), [attachments, setAttachments] = useState<FarmUploadedFile[]>([]), [fileBusy, setFileBusy] = useState(false)
  const [calculationCorrections, setCalculationCorrections] = useState<CalculationCorrection[]>(action.calculationCorrections ?? []), [calculationPending, setCalculationPending] = useState(false)
  const [alertStandards, setAlertStandards] = useState<SpeciesAlertStandard[]>([]), [alertStandardsError, setAlertStandardsError] = useState(''), [alertStandardsLoading, setAlertStandardsLoading] = useState(false)
  const [feedUnits, setFeedUnits] = useState<Row[] | null>(null), [feedUnitError, setFeedUnitError] = useState(''), [feedUnitRetry, setFeedUnitRetry] = useState(0)
  const [alertSpeciesOptions, setAlertSpeciesOptions] = useState<Array<{ species_id: string; name: string }>>([])
  useEffect(() => { onPendingChange(busy || uncertain) }, [busy, uncertain, onPendingChange])
  useEffect(() => () => onPendingChange(false), [onPendingChange])
  const [supplementSpecies, setSupplementSpecies] = useState(''), [supplementReadyFor, setSupplementReadyFor] = useState('')
  const supplement = Boolean(action.production && (values.event_type ?? action.eventType) === 'SUPPLEMENT')
  const photoAssignment = /\/photos\/[^/]+\/corrections$/.test(action.path)
  const photoCaptureKnown = useMemo(() => { if (values._photo_time_unknown === 'true') return false; const original = action.fields.find(field => field.key === 'capture_at')?.initial || ''; if (!values.capture_at) return Boolean(original); if (values.capture_at === original) return true; try { collectionInstant(values.capture_at, Intl.DateTimeFormat().resolvedOptions().timeZone, ''); return true } catch { return false } }, [action.fields, values.capture_at, values._photo_time_unknown])
  const photoDirectoryContext = JSON.stringify([action.path, actorId, permissions])
  const photoContext = JSON.stringify([photoDirectoryContext, values.unit_id ?? '', photoCaptureKnown])
  const [photoUnits, setPhotoUnits] = useState<{ context: string; rows: Row[] | null; error: string } | null>(null), [photoUnitsRetry, setPhotoUnitsRetry] = useState(0)
  const [photoCycles, setPhotoCycles] = useState<{ context: string; rows: Row[] | null; error: string } | null>(null), [photoCyclesRetry, setPhotoCyclesRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController(); setPhotoUnits(null); setPhotoCycles(null)
    if (!photoAssignment || !permissions.includes('photos.rearchive')) return () => controller.abort()
    void photoAssignmentUnits(client, client.organizationPath(action.path.split('/')[2], '/photo-assignment-units'), controller.signal).then(rows => { if (!controller.signal.aborted) setPhotoUnits({ context: photoDirectoryContext, rows, error: '' }) }).catch(reason => { if (!controller.signal.aborted) setPhotoUnits({ context: photoDirectoryContext, rows: null, error: reason instanceof FarmRequestError || reason instanceof AdminRequestError ? farmError(reason) : '照片归属单元目录未完整读取，请重试。' }) })
    return () => controller.abort()
  }, [client, photoDirectoryContext, photoUnitsRetry])
  const currentPhotoUnits = photoUnits?.context === photoDirectoryContext ? photoUnits : null
  const photoUnit = currentPhotoUnits?.rows?.find(row => row.unit_id === values.unit_id)
  useEffect(() => {
    const controller = new AbortController(); setPhotoCycles(null)
    if (!photoAssignment || !photoUnit || !photoCaptureKnown || !permissions.includes('photos.rearchive')) return () => controller.abort()
    void photoAssignmentCycles(client, client.organizationPath(action.path.split('/')[2], '/photo-assignment-options?unit_id=' + encodeURIComponent(values.unit_id)), controller.signal).then(rows => { if (!controller.signal.aborted) setPhotoCycles({ context: photoContext, rows, error: '' }) }).catch(reason => { if (!controller.signal.aborted) { const message = reason instanceof FarmRequestError || reason instanceof AdminRequestError ? farmError(reason) : '养殖轮次目录未完整读取，请重试。'; setPhotoCycles({ context: photoContext, rows: null, error: message }); if ((reason instanceof FarmRequestError || reason instanceof AdminRequestError) && reason.status === 403) setPhotoUnits({ context: photoDirectoryContext, rows: null, error: message }) } })
    return () => controller.abort()
  }, [client, photoContext, photoUnit, photoCyclesRetry])
  const currentPhotoCycles = photoCycles?.context === photoContext ? photoCycles : null
  const photoCyclesReady = !photoAssignment || !values.unit_id || Boolean(permissions.includes('photos.rearchive') && photoUnit && (!photoCaptureKnown ? !values.cycle_id : currentPhotoCycles?.rows && (!values.cycle_id || currentPhotoCycles.rows.some(row => row.cycle_id === values.cycle_id && row.state !== 'VOIDED'))))
  const photoCycleTime = (value: unknown) => { const raw = str(value), zone = str(photoUnit?.business_timezone); const formatted = zone ? collectionTime(raw, zone) : '时间待核对'; return formatted === '时间待核对' ? raw + '（基地时区待核对）' : formatted }
  const transfer = action.eventType === 'TRANSFER' && (action.path.endsWith('/production/events') || Boolean(action.transferCorrection))
  const inventory = action.path.endsWith('/inventory/documents')
  const metadataPatch = action.method === 'PATCH' ? action.path.match(/^\/organizations\/([^/]+)\/(warehouses|feed-products)\/([^/]+)$/) : null
  const materialMode: MaterialMode | null = action.path.endsWith('/material-allocations') || action.allocationCorrection ? 'ALLOCATE' : action.eventType === 'FEED' && action.path.endsWith('/production/events') ? 'FEED' : inventory && values.document_type === 'RETURN' ? 'RETURN' : null
  const fullInventoryRead = permissions.includes('inventory.read')
  const catalogCreate = /\/(warehouses|feed-products|feed-lots)$/.test(action.path)
  const operation = (inventory ? values.document_type || null : materialMode === 'ALLOCATE' ? 'ALLOCATE' : action.inventoryOperation ?? (catalogCreate ? 'PURCHASE' : null)) as InventoryOperation | null
  const operationAllowed = Boolean(actorId && operation && permissions.includes(operation === 'ALLOCATE' ? 'allocations.create' : 'inventory.' + operation.toLowerCase()))
  const narrowInventory = Boolean(operation && (operation === 'ALLOCATE' || !fullInventoryRead || catalogCreate))
  const kinds: InventoryOptionKind[] = !narrowInventory ? [] : action.path.endsWith('/warehouses') ? ['stations'] : action.path.endsWith('/feed-lots') ? ['products'] : action.path.endsWith('/feed-products') ? [] : operation === 'ISSUE' ? ['warehouses', 'lots', 'groups', 'units'] : operation === 'ALLOCATE' ? ['units'] : operation === 'RETURN' ? ['warehouses'] : ['warehouses', 'lots']
  const inventoryContext = JSON.stringify([action.path, actorId, permissions, operation, kinds])
  const [inventoryOptions, setInventoryOptions] = useState<{ context: string; rows: Partial<Record<InventoryOptionKind, Row[]>> } | null>(null), [inventoryError, setInventoryError] = useState(''), [inventoryRetry, setInventoryRetry] = useState(0), [materialReady, setMaterialReady] = useState('')
  useEffect(() => {
    const controller = new AbortController(); setInventoryOptions(null); setInventoryError('')
    if (!narrowInventory || !operation || !operationAllowed) return () => controller.abort()
    void Promise.all(kinds.map(async kind => [kind, await inventoryOperationOptions(client, action.path.split('/')[2], operation, kind, controller.signal)] as const)).then(entries => { if (!controller.signal.aborted) setInventoryOptions({ context: inventoryContext, rows: Object.fromEntries(entries) }) }).catch(reason => { if (!controller.signal.aborted) setInventoryError(farmError(reason)) })
    return () => controller.abort()
  }, [client, inventoryContext, inventoryRetry])
  const currentInventory = inventoryOptions?.context === inventoryContext ? inventoryOptions.rows : null
  const inventoryReady = !narrowInventory || operationAllowed && Boolean(currentInventory)
  const formUnits = narrowInventory ? currentInventory?.units ?? [] : currentUnits
  const materialAllowed = (mode: MaterialMode) => mode === 'FEED' ? permissions.includes('production.feed') : fullInventoryRead || permissions.includes(mode === 'RETURN' ? 'inventory.return' : 'allocations.create')
  const needsFeedUnits = materialMode === 'FEED' || Boolean(action.materialCorrections?.some(item => item.mode === 'FEED'))
  useEffect(() => {
    const controller = new AbortController(); setFeedUnits(null); setFeedUnitError('')
    if (!needsFeedUnits || !action.sourceReadAllowed) return () => controller.abort()
    void materialOptions(client, client.organizationPath(action.path.split('/')[2], '/production/feed-unit-options'), controller.signal).then(rows => {
      if (controller.signal.aborted) return
      if (rows.some(row => !row || ['unit_id', 'name', 'station_id', 'station_name', 'group_id', 'group_name', 'unit_type', 'status'].some(key => typeof row[key] !== 'string'))) throw new Error('投喂塘口目录未完整读取，请重试。')
      setFeedUnits(rows)
    }).catch(reason => { if (!controller.signal.aborted) setFeedUnitError(farmError(reason)) })
    return () => controller.abort()
  }, [client, action.path, action.sourceReadAllowed, needsFeedUnits, feedUnitRetry])
  const [cycles, setCycles] = useState<Row[]>([]), [cyclesFor, setCyclesFor] = useState(''), [cyclesLoading, setCyclesLoading] = useState(false), [cyclesError, setCyclesError] = useState(''), [cyclesRetry, setCyclesRetry] = useState(0)
  const [targets, setTargets] = useState<TransferTarget[]>(() => action.transferCorrection ? action.transferCorrection.targets.map(row => ({ key: crypto.randomUUID(), unit_id: row.unit_id, originalUnitId: row.unit_id, original: row.original, count: str(row.original.count), weight_kg: str(row.original.weight_kg), measurement_basis: str(row.original.measurement_basis) || 'REPORTED' })) : action.allocationCorrection ? [{ key: crypto.randomUUID(), unit_id: action.allocationCorrection.unit_id, count: action.allocationCorrection.quantity_kg }] : [{ key: crypto.randomUUID(), unit_id: '', count: '' }])
  const command = useRef(photoLoad.draft?.state === 'UNKNOWN' ? String(photoLoad.draft.body.client_command_id) : crypto.randomUUID()), submittedBody = useRef<Record<string, unknown> | null>(photoLoad.draft?.state === 'UNKNOWN' ? photoLoad.draft.body : null), lock = useRef(false), alive = useRef(true), actionContext = useRef(client.contextVersion()), confirmedStored = useRef(false)
  const [registryDenied,setRegistryDenied]=useState(false)
  const registryLost=Boolean(action.registryGroup&&(actorId!==action.registryGroup.actorId||!permissions.includes('structure.group.create')||!submittedBody.current&&!permissions.includes('structure.unit.create')||client.contextVersion()!==actionContext.current))
  useEffect(()=>{if(registryLost){setRegistryDenied(true);setValues({});action.registryGroup?.onDenied()}},[registryLost])
  async function verifyRegistryGroup() {
    const scope=action.registryGroup;if(!scope)return undefined
    const fresh=await client.request<FarmBootstrap>(client.organizationPath(scope.company,'/bootstrap'),'GET',undefined,undefined,scope.actorId)
    if(fresh.organization?.organization_id!==scope.company||fresh.member?.user_id!==scope.actorId||!Array.isArray(fresh.member.permissions)||fresh.member.permissions.some(code=>typeof code!=='string')||!fresh.member.permissions.includes('structure.group.create')||!submittedBody.current&&!fresh.member.permissions.includes('structure.unit.create')||!['stations','groups','units','species','warehouses','feed_products','feed_lots'].every(key=>Array.isArray(fresh[key as keyof FarmBootstrap]))||!fresh.stations.some(row=>row.station_id===scope.stationId)||!fresh.capabilities||!fresh.business_timezones)throw new FarmRequestError('SCOPE_FORBIDDEN','当前没有原公司基地的新增权限；原未知操作仍保留。',403)
    if(submittedBody.current&&!fresh.member.permissions.includes('structure.unit.create'))scope.onReauthorized(fresh)
    return fresh
  }
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  function reloadPhotoDraft() {
    if (!photoScope) return
    try {
      const draft = readPhotoCorrection(photoScope)
      if (!draft) { onClose(); return }
      setPhotoLoad({ draft, error: '' }); setPhotoDecision(draft.state === 'REJECTED'); setLatest(null)
      if (draft.state === 'UNKNOWN') { setValues(draft.values); submittedBody.current = draft.body; command.current = String(draft.body.client_command_id); setUncertain(true) }
    } catch (failure) { setPhotoLoad(previous => ({ ...previous, error: farmError(failure) })) }
  }
  async function restorePhotoDraft() {
    if (!photoScope || !photoLoad.draft || busy) return
    setBusy(true); setError('')
    try {
      const current = await client.request<Row>(action.path.replace(/\/corrections$/, ''), 'GET', undefined, undefined, photoScope.actorId)
      if (!alive.current || client.contextVersion() !== actionContext.current) throw new FarmRequestError('SCOPE_FORBIDDEN', '身份或公司已变化，请重新进入原照片。', 403)
      if (Object.hasOwn(photoLoad.draft.body, 'unit_id') && !permissions.includes('photos.rearchive')) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前没有照片归档权限，原草稿已保留。请恢复权限后再试，或放弃草稿后仅更正内容。', 403)
      const next = restorePhotoCorrectionValues(values, photoLoad.draft), body = action.payload?.(next)
      if (current.photo_id !== photoScope.photoId || !Array.isArray(current.allowed_actions) || !current.allowed_actions.includes('CORRECT')) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前照片不可更正，原草稿仍保留。', 403)
      if (current.current_version !== body?.expected_version) throw new Error('照片已有新版本，请关闭并重新打开更正后恢复草稿。')
      photoReplacement.current = String(photoLoad.draft.body.client_command_id); failedPhoto.current = undefined
      setValues(next); command.current = crypto.randomUUID(); submittedBody.current = null; setPhotoDecision(false); setPhotoNeedsEdit(false); setLatest(null)
    } catch (failure) { if (alive.current) setError(farmError(failure)) } finally { if (alive.current) setBusy(false) }
  }
  function discardPhotoDraft() {
    if (!photoScope || !photoLoad.draft) return
    try { clearPhotoCorrection(photoScope, photoLoad.draft.body.client_command_id); onClose() } catch (failure) { setError(farmError(failure)) }
  }
  const productionUnit = currentUnits.find(unit => str(unit.unit_id) === values.unit_id)
  const targetUnits = currentUnits.filter(unit => Boolean(productionUnit?.station_id) && unit.station_id === productionUnit?.station_id && unit.unit_id !== productionUnit?.unit_id)
  const transferReady = !transfer || Boolean(productionUnit?.station_id && cyclesFor === values.unit_id && !cyclesLoading && !cyclesError && cycles.some(cycle => cycle.cycle_id === values.source_cycle_id) && (!action.transferCorrection || targets.length > 0 && targets.every(row => targetUnits.some(unit => unit.unit_id === row.unit_id))))
  const unitLabel = (unit: Row) => (str(unit.station_name) || names.get(str(unit.station_id)) || '基地未命名') + ' / ' + (str(unit.name) || (unit.code ? str(unit.code) + '号塘' : '塘名未填写')) + (unit.status === 'INACTIVE' ? '（已停用）' : '')
  const sourceNames = new Map(names)
  for (const [kind, rows] of Object.entries(currentInventory ?? {})) for (const row of rows ?? []) { const id = kind === 'warehouses' ? row.warehouse_id : kind === 'lots' ? row.lot_id : kind === 'products' ? row.product_id : kind === 'groups' ? row.group_id : kind === 'units' ? row.unit_id : row.station_id; sourceNames.set(str(id), str(row.name ?? row.lot_number)); if (row.station_name) sourceNames.set(str(row.station_id), str(row.station_name)) }
  for (const unit of [...currentUnits, ...(feedUnits ?? [])]) sourceNames.set(str(unit.unit_id), [str(unit.station_name) || names.get(str(unit.station_id)), str(unit.group_name) || names.get(str(unit.group_id)), str(unit.name)].filter(Boolean).join(' / '))
  for (const group of action.groups ?? []) sourceNames.set(str(group.group_id), [names.get(str(group.station_id)), str(group.name)].filter(Boolean).join(' / '))
  const cycleDate = (date: unknown) => { try { return new Date(str(date)).toLocaleString('zh-CN', { timeZone: action.businessTimezones?.[str(productionUnit?.station_id)] || undefined, hour12: false }) } catch { return '日期待核对' } }
  function change(patch: Record<string, string>) { submittedBody.current = null; command.current = crypto.randomUUID(); if (photoScope && failedPhoto.current) photoReplacement.current = failedPhoto.current; setPhotoNeedsEdit(false); setValues(previous => ({ ...previous, ...patch })) }
  function fieldChange(key: string, value: string) {
    if (photoAssignment && key === 'capture_at') { change({ capture_at: value, ...(value ? { _photo_time_unknown: '' } : {}) }); return }
    if (photoAssignment && key === 'unit_id') { change({ unit_id: value, cycle_id: '' }); return }
    if (action.production && key === 'event_type') {
      const previousType = values.event_type ?? action.eventType ?? ''
      const optionalQuantity = ['OBSERVATION', 'CLOSE_CYCLE']
      const patch: Record<string, string> = { event_type: value, alert_standard_id: '' }
      for (const field of ['count', 'weight_kg', 'measurement_basis']) {
        patch[`_event_${previousType}_${field}`] = values[field] ?? ''
        const fallback = field === 'measurement_basis' ? 'REPORTED' : ''
        patch[field] = values[`_event_${value}_${field}`] ??
          (!optionalQuantity.includes(previousType) && !optionalQuantity.includes(value) ? values[field] ?? fallback : fallback)
      }
      change(patch); return
    }
    if (transfer && key === 'unit_id') {
      setCycles([]); setCyclesFor(''); setCyclesError('')
      const source = currentUnits.find(unit => unit.unit_id === value)
      setTargets(previous => action.transferCorrection ? previous.map(row => {
        const target = currentUnits.find(unit => unit.unit_id === row.unit_id)
        return source?.station_id && target && target.station_id === source.station_id && target.unit_id !== source.unit_id ? row : { ...row, unit_id: '', originalUnitId: undefined, original: row.original ? { ...row.original, unit_id: null, cycle_id: null } : undefined, needsUnitSelection: true }
      }) : [{ key: crypto.randomUUID(), unit_id: '', count: '' }])
      change({ unit_id: value, source_cycle_id: '' }); return
    }
    if (materialMode === 'FEED' && key === 'unit_id') { change({ ...emptyMaterialSource(), unit_id: value }); return }
    if (inventory && key === 'document_type') { change({ ...emptyMaterialSource(), document_type: value, from_warehouse_id: '', to_warehouse_id: '', recipient_group_id: '', recipient_unit_id: '' }); return }
    if ((values.event_type ?? action.eventType) === 'OBSERVATION' && ['unit_id', 'occurred_at'].includes(key) && values[key] !== value) { change({ [key]: value, cycle_id: '' }); return }
    if (inventory && key === 'from_warehouse_id') { change({ from_warehouse_id: value, recipient_group_id: '', recipient_unit_id: '', ...(values.document_type === 'TRANSFER' ? { to_warehouse_id: '' } : {}) }); return }
    if (inventory && ['recipient_group_id', 'recipient_unit_id'].includes(key)) { change({ [key]: value, [key === 'recipient_group_id' ? 'recipient_unit_id' : 'recipient_group_id']: '' }); return }
    change({ [key]: value, ...(['species_id', 'batch_id', 'event_type'].includes(key) ? { alert_standard_id: '' } : {}) })
  }
  // 目录刷新只更新选项；轮次重读仍由改选源塘或主动重试触发，保留原命令和已填内容。
  useEffect(() => {
    if (!transfer || !values.unit_id) { setCyclesLoading(false); return }
    const controller = new AbortController(), unitId = values.unit_id
    if (!currentUnits.some(unit => unit.unit_id === unitId)) { setCyclesError('源塘不在当前授权范围内。'); setCyclesLoading(false); return }
    setCycles([]); setCyclesFor(''); setCyclesError(''); setCyclesLoading(true)
    if (!action.transferCorrection) change({ source_cycle_id: '' })
    void transferCycles(client, client.organizationPath(action.path.split('/')[2], '/units/' + encodeURIComponent(unitId) + '/cycles'), unitId, controller.signal).then(rows => {
      if (controller.signal.aborted) return
      setCycles(rows); setCyclesFor(unitId)
      const open = rows.filter(row => row.state === 'OPEN')
      if (!action.transferCorrection) change({ source_cycle_id: open.length === 1 ? str(open[0].cycle_id) : '' })
    }).catch(reason => { if (!controller.signal.aborted) { setCycles([]); setCyclesFor(''); if (!action.transferCorrection) change({ source_cycle_id: '' }); setCyclesError(farmError(reason)) } }).finally(() => { if (!controller.signal.aborted) setCyclesLoading(false) })
    return () => controller.abort()
  }, [action.path, client, transfer, values.unit_id, cyclesRetry])
  const showAlertStage = Boolean(action.production && ['STOCK', 'SUPPLEMENT'].includes(values.event_type ?? action.eventType ?? '') && (!productionUnit?.unit_type || productionUnit.unit_type === 'POND'))
  useEffect(() => {
    setAlertStandards([]); setAlertSpeciesOptions([]); setAlertStandardsError(''); setAlertStandardsLoading(showAlertStage)
    if (!showAlertStage) return
    const controller = new AbortController(), companyId = action.path.split('/')[2]
    void client.request<unknown>(client.organizationPath(companyId, '/species-alert-standards'), 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return
      if (!validSpeciesCatalog(result)) throw new Error('鱼种阶段目录未完整读取。')
      setAlertStandards(result.standards); setAlertSpeciesOptions(result.species_options)
    }).catch(() => { if (!controller.signal.aborted) setAlertStandardsError('阶段标准暂未读取，可先记录作业，之后补齐。') }).finally(() => { if (!controller.signal.aborted) setAlertStandardsLoading(false) })
    return () => controller.abort()
  }, [action.path, client, showAlertStage])
  useEffect(() => {
    if (!action.production || !values._template_id) { setTemplateVersion(null); return }
    const controller = new AbortController(); setTemplateVersion(null); setTemplateLoading(true)
    const companyId = action.path.split('/')[2]
    const expected = values._template_id === action.initial?._template_id && action.initial?._template_version ? Number(action.initial._template_version) : Number(action.templates?.find(template => str(template.template_id) === values._template_id)?.current_version)
    formulaTemplateVersions(client, companyId, values._template_id, controller.signal).then(versions => {
      if (controller.signal.aborted) return
      const selected = versions.find(item => item.version === expected)
      if (!selected) throw new Error('原绑定版本或当前发布版本尚未完整读取，不能自动改用其他模板版本；请刷新模板资料后核对。')
      setTemplateVersion({ ...selected })
    }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setTemplateLoading(false) })
    return () => controller.abort()
  }, [action.path, action.production, client, values._template_id])
  const extraFields = (templateVersion?.fields as Row[] ?? []).filter(field => !field.compute).filter(field => !(field.event_types as string[] | undefined)?.length || (field.event_types as string[]).includes(values.event_type ?? action.eventType ?? ''))
  const stageSpecies = supplement ? supplementSpecies || values.species_id : values.species_id
  const stageOptions = alertStandards.filter(standard => !supplement && !stageSpecies || standard.species_id === stageSpecies).map(standard => ({ value: standard.standard_id, label: standard.species_name + ' / ' + standard.stage_name }))
  if (values.alert_standard_id && !stageOptions.some(option => option.value === values.alert_standard_id)) stageOptions.unshift({ value: values.alert_standard_id, label: '原阶段（标准待核对）' })
  const stageField: Field = { key: 'alert_standard_id', label: '鱼种生长阶段', options: stageOptions }
  const liveProductionUnits = action.production && !needsFeedUnits && !supplement && liveUnits !== undefined
  const productionFields = action.fields.map(field => materialMode === 'FEED' && field.key === 'unit_id' ? { ...field, options: (feedUnits ?? []).map(unit => ({ value: str(unit.unit_id), label: [str(unit.station_name), str(unit.group_name), str(unit.name)].filter(Boolean).join(' / ') })) } : liveProductionUnits && field.key === 'unit_id' ? { ...field, options: inventoryChoices.recipient_unit_id } : showAlertStage && field.key === 'species_id' ? { ...field, options: [...new Map([...(field.options ?? []), ...alertSpeciesOptions.map(option => ({ value: option.species_id, label: option.name }))].map(option => [option.value, option])).values()] } : field)
  const cycleField: Field = { key: 'source_cycle_id', label: '来源塘期', required: true, options: [...(values.source_cycle_id && !cycles.some(cycle => cycle.cycle_id === values.source_cycle_id) ? [{ value: values.source_cycle_id, label: '原来源轮次（资料待核对）' }] : []), ...cycles.map(cycle => ({ value: str(cycle.cycle_id), label: (cycle.state === 'OPEN' ? '养殖中' : cycle.state === 'CLOSED' ? '已结束' : '日期待核对') + '：' + cycleDate(cycle.opened_at) + (cycle.closed_at ? ' 至 ' + cycleDate(cycle.closed_at) : '') }))] }
  const formFields: Field[] = [...productionFields.flatMap(field => transfer && field.key === 'unit_id' ? [field, cycleField] : showAlertStage && field.key === 'species_id' ? [field, stageField] : [field]), ...(action.production && action.templates?.length ? [{ key: '_template_id', label: '公司字段模板（选填）', options: options(action.templates, 'template_id') }] : []), ...extraFields.map(field => ({ key: '_extra_' + field.key, label: str(field.label) + (field.unit ? `（${field.unit}）` : ''), required: Boolean(field.required), type: field.value_type === 'DATE' ? 'date' : 'text', options: field.value_type === 'BOOLEAN' ? [{ value: 'true', label: '是' }, { value: 'false', label: '否' }] : undefined }))]
  const requiresEventChoice = Boolean(action.production && action.fields.some(field => field.key === 'event_type') && !values.event_type && !action.eventType)
  const displayFields = formFields.filter(field => {
    if (/\/join-requests\/[^/]+\/decision$/.test(action.path) && field.key === 'role_code' && values.decision === 'REJECTED') return false
    if (requiresEventChoice) return ['event_type', 'unit_id', 'occurred_at'].includes(field.key)
    if (supplement && ['unit_id', 'batch_id', 'species_id'].includes(field.key)) return false
    if (field.key === 'batch_id' && action.production && !supplement) return false
    if (action.production) {
      const eventType = values.event_type ?? action.eventType
      if (field.key === 'species_id' && eventType !== 'STOCK') return false
      if (['supplier_name', 'source_reference'].includes(field.key) && !['STOCK', 'SUPPLEMENT'].includes(eventType ?? '')) return false
    }
    if (materialMode && [...materialReferenceKeys, 'allocations'].includes(field.key)) return false
    if (materialMode && field.key === 'lot_id') return false
    if (inventory) {
      if (field.key === 'from_warehouse_id') return ['TRANSFER', 'ISSUE'].includes(values.document_type)
      if (field.key === 'to_warehouse_id') return ['PURCHASE', 'TRANSFER', 'RETURN'].includes(values.document_type)
      if (field.key.startsWith('recipient_')) return values.document_type === 'ISSUE'
      if (field.key.startsWith('return_')) return false
      if (!values.document_type) return ['document_type', 'occurred_at', 'note'].includes(field.key)
    }
    return true
  })
  const optionalFields = action.production ? displayFields.filter(field => ['supplier_name', 'source_reference'].includes(field.key) || ['OBSERVATION', 'CLOSE_CYCLE'].includes(values.event_type ?? action.eventType ?? '') && ['count', 'weight_kg', 'measurement_basis'].includes(field.key)) : []
  const mainFields = displayFields.filter(field => !optionalFields.includes(field))
  const allocationUnits = formUnits.filter(unit => values._source_station && unit.station_id === values._source_station)
  async function submit(event: React.FormEvent) {
    event.preventDefault(); if (action.registryGroup&&(registryDenied||registryLost))return; if (lock.current || fileBusy || calculationPending || rejectedOperation || photoDecision || photoLoad.error || photoNeedsEdit) return
    let requestSent = false, posted = false, photoRemembered = false
    let pending: { scope: FarmOperationScope; operation: FarmPendingOperation } | undefined
    lock.current = true; setBusy(true); setError('')
    try {
      if(action.registryGroup)await verifyRegistryGroup()
      const body: Record<string, unknown> = submittedBody.current ?? (action.payload ? action.payload(values) : Object.fromEntries(Object.entries(values).filter(([, value]) => value !== '')))
      if(action.registryGroup&&body.station_id!==action.registryGroup.stationId)throw new FarmRequestError('VALIDATION_FAILED','请选择原基地后再新增管理组。',422)
      if (!submittedBody.current && liveProductionUnits && values.unit_id && !productionUnit) throw new Error('所选塘已不在当前授权范围，请重新选择。')
      if (!submittedBody.current && photoAssignment && values.unit_id && values.cycle_id && !photoCaptureKnown) throw new Error('请先填写拍摄时间，再选择养殖轮次。')
      if (!submittedBody.current && !photoCyclesReady) throw new Error(currentPhotoCycles?.error || '请完整读取所选塘的养殖轮次后再提交。')
      if (!submittedBody.current && narrowInventory && !inventoryReady) throw new Error(inventoryError || '请完整读取本次库存操作选项。')
      if (!submittedBody.current && narrowInventory) {
        const has = (kind: InventoryOptionKind, id: string | undefined, key: string) => Boolean(id && currentInventory?.[kind]?.some(row => row[key] === id))
        if (inventory && operation !== 'RETURN' && !has('lots', values.lot_id, 'lot_id')) throw new Error('请选择本次有权使用的饲料批号。')
        if (inventory && ['TRANSFER', 'ISSUE'].includes(operation ?? '') && !has('warehouses', values.from_warehouse_id, 'warehouse_id')) throw new Error('请选择本次有权操作的发出仓库。')
        if (inventory && ['PURCHASE', 'TRANSFER', 'RETURN'].includes(operation ?? '') && !has('warehouses', values.to_warehouse_id, 'warehouse_id')) throw new Error('请选择本次有权操作的接收仓库。')
        if (inventory && operation === 'ISSUE' && (Boolean(values.recipient_group_id) === Boolean(values.recipient_unit_id) || values.recipient_group_id && !has('groups', values.recipient_group_id, 'group_id') || values.recipient_unit_id && !has('units', values.recipient_unit_id, 'unit_id'))) throw new Error('请选择本次有权领料的组或塘。')
        if (action.path.endsWith('/feed-lots') && !has('products', values.product_id, 'product_id')) throw new Error('请选择本次有权使用的饲料产品。')
        if (action.path.endsWith('/warehouses') && values.warehouse_type === 'BASE' && !has('stations', values.station_id, 'station_id')) throw new Error('请选择本次有权建仓的基地。')
      }
      if (supplement && !submittedBody.current && supplementReadyFor !== JSON.stringify([values.unit_id ?? '', values.cycle_id ?? '', values.batch_id ?? ''])) throw new Error('请完整读取补苗资料并选择原批次。')
      if (materialMode && !submittedBody.current) {
        if (!values._material_source) throw new Error('请选择本次使用的领料或分料来源。')
        if (!materialAllowed(materialMode) || materialReady !== materialSelectionKey(materialMode, values.unit_id ?? '', values, JSON.stringify([actorId, permissions]))) throw new Error('来源资料已变化或尚未完整读取，请重新选择来源。')
        if (materialMode === 'FEED' && !feedUnits?.some(unit => unit.unit_id === values.unit_id)) throw new Error('请选择当前有权记录投喂的塘口。')
        if (materialMode === 'ALLOCATE') {
          if (!targets.length || targets.length > 50 || new Set(targets.map(row => row.unit_id)).size !== targets.length || targets.some(row => !allocationUnits.some(unit => unit.unit_id === row.unit_id))) throw new Error('请选择不同的本基地授权塘口。')
          if (action.allocationCorrection && targets.length !== 1) throw new Error('单笔分料更正只能选择一口塘。')
          const rows = targets.map((row, index) => ({ unit_id: row.unit_id, quantity_kg: transferCount(row.count, '第' + (index + 1) + '口塘的分料公斤') }))
          if (action.allocationCorrection) (body.allocation as Row).allocations = rows
          else body.allocations = rows
        }
      }
      if (transfer && !submittedBody.current) {
        if (!transferReady) throw new Error('请先选择源塘并完整读取、选择来源塘期。')
        if (!targets.length || targets.length > 20 || new Set(targets.map(row => row.unit_id)).size !== targets.length || targets.some(row => !targetUnits.some(unit => unit.unit_id === row.unit_id))) throw new Error('请选择不同的同基地目标塘。')
        const production = action.transferCorrection ? body.production as Row : body
        const amounts = (count: string, weight: string, label: string) => {
          if (!count && !weight) throw new Error(label + '的尾数与重量至少填写一项。')
          return { count: count ? transferCount(count, label + '尾数') : null, weight_kg: weight ? transferCount(weight, label + '重量') : null }
        }
        if (action.transferCorrection) {
          const originalSource = action.transferCorrection.original.source as Row
          production.source = { ...originalSource, ...(originalSource.unit_id ? { unit_id: values.unit_id } : {}), cycle_id: values.source_cycle_id, ...amounts(values.source_count, values.source_weight_kg, '实际转出'), measurement_basis: values.measurement_basis }
          production.destinations = targets.map((row, index) => ({ ...row.original, ...(row.original && row.unit_id === row.originalUnitId ? {} : { unit_id: row.unit_id, cycle_id: null }), ...amounts(row.count, row.weight_kg ?? '', '目标塘' + (index + 1) + '实际转入'), measurement_basis: row.measurement_basis || 'REPORTED' }))
        } else {
          production.source = { cycle_id: values.source_cycle_id, ...amounts(values.source_count, values.source_weight_kg, '实际转出'), measurement_basis: values.measurement_basis }
          production.destinations = targets.map((row, index) => ({ unit_id: row.unit_id, ...amounts(row.count, row.weight_kg ?? '', '目标塘' + (index + 1) + '实际转入'), measurement_basis: values.measurement_basis }))
        }
      }
      if (!submittedBody.current) {
        if (body.occurred_at && typeof body.occurred_at === 'string' && !/Z$|[+-]\d\d:\d\d$/.test(body.occurred_at)) body.occurred_at = iso(body.occurred_at)
        if (action.production) {
          if (values._template_id && !templateVersion) throw new Error('模板字段尚未读取成功，请重新选择并等待加载。')
          const production = body.production && typeof body.production === 'object' ? body.production as Row : body
          if (showAlertStage) production.alert_standard_id = values.alert_standard_id || null
          else delete production.alert_standard_id
          if (templateVersion && values._template_id) { production.template_ref = { template_id: values._template_id, version: Number(templateVersion.version) }; production.extra_values = { ...production.extra_values as Row, ...Object.fromEntries(extraFields.filter(field => values['_extra_' + field.key] !== undefined && values['_extra_' + field.key] !== '').map(field => [str(field.key), field.value_type === 'BOOLEAN' ? values['_extra_' + field.key] === 'true' : values['_extra_' + field.key] ?? null])) } }
          if (calculationCorrections.length || (templateVersion?.fields as Row[] ?? []).some(field => field.compute) || 'calculation_corrections' in production) production.calculation_corrections = calculationCorrections
          production.attachments = Array.from(new Set([...(production.attachments as string[] ?? []), ...attachments.map(file => file.asset_id)]))
          if ((production.attachments as string[]).length < Number(templateVersion?.required_attachments ?? 0)) throw new Error(`此模板至少需要${templateVersion!.required_attachments}个已校验附件，请先完成附件上传。`)
        }
        const actual = (body.production ?? body.inventory ?? body.allocation ??
          (action.production || inventory || materialMode === 'ALLOCATE' ? body : null)) as Row | null
        if (actual && typeof actual.occurred_at === 'string' && Date.parse(actual.occurred_at) > Date.now()) throw new Error('实际发生时间不能晚于当前时间，请核对后再提交')
        if (action.job) body.client_job_id = command.current
        else body.client_command_id = command.current
        for (const kind of ['production', 'inventory', 'allocation']) if (body[kind] && typeof body[kind] === 'object') (body[kind] as Record<string, unknown>).client_command_id = command.current
      }
      if (action.validateReceipt && (!actorId || client.contextVersion() !== actionContext.current)) throw new FarmRequestError('SCOPE_FORBIDDEN', '身份已变化，请重新打开成员后操作。', 403)
      const joinDecision = action.path.match(/^\/organizations\/[^/]+\/join-requests\/([^/]+)\/decision$/)
      if (joinDecision && client.contextVersion() !== actionContext.current) throw new FarmRequestError('SCOPE_FORBIDDEN', '身份已变化，请重新打开申请后处理。', 403)
      const company = decodeURIComponent(action.path.split('/')[2] ?? '')
      if (metadataPatch && (!actorId || client.contextVersion() !== actionContext.current)) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前账号或公司已变化，请重新读取档案后保存。', 403)
      if (isRecoverableFarmOperation(company, action.path, action.method ?? 'POST') && (!action.path.endsWith('/groups') || Boolean(action.registryGroup))) {
        if (!actorId || client.contextVersion() !== actionContext.current) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前账号或公司未确认，请重新读取后保存。', 403)
        pending = { scope: { company, actorId, local: client.local }, operation: { path: action.path, body } }
        rememberFarmOperation(pending.scope, pending.operation)
      }
      if (photoScope) {
        if (client.contextVersion() !== actionContext.current) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前账号或公司已变化，原照片更正仍保留。', 403)
        setPhotoLoad({ draft: rememberPhotoCorrection(photoScope, body, values, photoReplacement.current), error: '' }); photoRemembered = true
      }
      submittedBody.current = body
      requestSent = true
      const send = () => {
        posted = true
        return client.request<Row>(action.path, action.method ?? 'POST', body, undefined, pending?.scope.actorId ?? photoScope?.actorId ?? (metadataPatch ? actorId : action.registryGroup?.actorId))
      }
      const correction = action.path.match(/^\/organizations\/([^/]+)\/records\/([^/]+)\/corrections$/)
      let result: Row
      if (photoScope && uncertain) {
        result = await resumePhotoCorrection(client, photoScope, body, () => { posted = true })
      } else if (confirmedStored.current && pending) {
        result = await client.request<Row>(client.organizationPath(pending.scope.company, '/sync/receipts/' + encodeURIComponent(String(body.client_command_id))), 'GET', undefined, undefined, pending.scope.actorId)
      } else if (uncertain && (pending || correction)) {
        const current = () => { if (!alive.current || client.contextVersion() !== actionContext.current) throw new FarmRequestError('RESPONSE_INVALID', '身份或公司已变化，原操作仍待核对。') }
        current()
        try { result = await client.request<Row>(`/organizations/${correction?.[1] ?? encodeURIComponent(company)}/sync/receipts/${encodeURIComponent(String(body.client_command_id))}`, 'GET', undefined, undefined, pending?.scope.actorId); current() }
        catch (failure) {
          current()
          if (!missingQualityReceipt(failure)) throw failure
          if (correction) {
            const bootstrap = await client.request<Row>(`/organizations/${correction[1]}/bootstrap`); current()
            const member = bootstrap.member as Row | undefined, organization = bootstrap.organization as Row | undefined
            if (!actorId || member?.user_id !== actorId || organization?.organization_id !== company || !Array.isArray(member.permissions) || !member.permissions.includes('records.correct')) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前身份或更正权限已变化，原操作仍待核对。', 403)
            const currentRecord = await client.request<Row>(action.path.replace(/\/corrections$/, ''), 'GET', undefined, undefined, pending?.scope.actorId); current()
            const record = currentRecord?.record as Row | undefined
            if (!record || typeof record !== 'object' || Array.isArray(record) || record.record_id !== decodeURIComponent(correction[2]) || [record.organization_id, currentRecord.organization_id].some(value => value != null && value !== '' && value !== company) || !Array.isArray(currentRecord.allowed_actions) || !currentRecord.allowed_actions.includes('CORRECT')) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前记录不可更正，原操作仍待核对。', 403)
          }
          result = await send(); current()
        }
      } else result = await send()
      if (!result || typeof result !== 'object' || Array.isArray(result) || !Object.keys(result).length || correction && (result.record_id !== decodeURIComponent(correction[2]) || !Number.isSafeInteger(body.expected_version) || Number(body.expected_version) < 1 || !Number.isSafeInteger(result.revision) || result.revision !== Number(body.expected_version) + 1 || typeof result.revision_id !== 'string' || !result.revision_id.trim() || 'records' in result)) throw new FarmRequestError('RESPONSE_INVALID', '保存回执尚未确认，请用原操作重试。')
      if (action.validateReceipt) { if (client.contextVersion() !== actionContext.current) throw new FarmRequestError('RESPONSE_INVALID', '身份已变化，原操作结果尚未确认。'); action.validateReceipt(result, body) }
      if (joinDecision && (result.request_id !== decodeURIComponent(joinDecision[1]) || result.status !== body.decision || !Number.isSafeInteger(body.expected_version) || Number(body.expected_version) < 1 || result.version !== Number(body.expected_version) + 1)) throw new FarmRequestError('RESPONSE_INVALID', '审批回执尚未确认，请用原操作重试。')
      if (metadataPatch && (result[metadataPatch[2] === 'warehouses' ? 'warehouse_id' : 'product_id'] !== decodeURIComponent(metadataPatch[3]) || result.organization_id !== company || !Number.isSafeInteger(body.expected_version) || Number(body.expected_version) < 1 || result.version !== Number(body.expected_version) + 1 || body.name !== undefined && result.name !== body.name || body.status !== undefined && result.status !== body.status)) throw new FarmRequestError('RESPONSE_INVALID', '档案回执尚未确认，请用原操作重试。')
      if (action.production || inventory || materialMode === 'ALLOCATE') {
        const receipts = materialMode === 'ALLOCATE' && !action.allocationCorrection ? result.records : [result]
        if (!Array.isArray(receipts) || !receipts.length || receipts.some(row => !row || typeof row.record_id !== 'string' || !row.record_id || !Number.isSafeInteger(row.revision) || row.revision < 1)) throw new FarmRequestError('RESPONSE_INVALID', '保存回执尚未确认，请用原操作重试。')
      }
      if (alive.current) {
        if (pending) {
          if (client.contextVersion() !== actionContext.current) throw new FarmRequestError('RESPONSE_INVALID', '身份或公司已变化，原操作仍待核对。')
          validateFarmOperationReceipt(pending.scope, pending.operation, result)
          confirmedStored.current = true
          try { clearFarmOperation(pending.scope, pending.operation) }
          catch { throw new FarmRequestError('RESPONSE_INVALID', '服务器已确认保存，本机原操作尚未清理；请重试核对回执。') }
        }
        if (photoScope) { validatePhotoCorrectionReceipt(photoScope, body, result); clearPhotoCorrection(photoScope, body.client_command_id) }
        onSaved(result)
      }
    } catch (reason) {
      if (alive.current) {
        setError(farmError(reason))
        const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? str(reason.reasonCode) : ''
        const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
        const sameContext = client.contextVersion() === actionContext.current
        const unknown = uncertain || requestSent && (!sameContext || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_[25]|RETRYABLE|RESPONSE_INVALID/.test(code))
        setUncertain(unknown)
        if(action.registryGroup&&([401,403].includes(status)||/AUTH_REQUIRED|FORBIDDEN/.test(code))){setRegistryDenied(true);setValues({});action.registryGroup.onDenied();if(!unknown){submittedBody.current=null;command.current=crypto.randomUUID()}}
        const photoRejected = Boolean(photoScope && photoRemembered && sameContext && posted && (!unknown || knownContinuationRejection(reason)))
        if (photoRejected && photoScope && submittedBody.current) {
          try {
            const draft = rejectPhotoCorrection(photoScope, submittedBody.current.client_command_id)
            setPhotoLoad({ draft, error: '' }); failedPhoto.current = String(draft.body.client_command_id); setPhotoNeedsEdit(true); setUncertain(false)
          } catch (failure) { setUncertain(true); setPhotoLoad(previous => ({ ...previous, error: farmError(failure) })) }
        }
        if (pending && sameContext && uncertain && posted && knownContinuationRejection(reason)) {
          try {
            markFarmOperationRejected(pending.scope, pending.operation, code === 'VERSION_CONFLICT' ? 'VERSION_CONFLICT' : 'VALIDATION_FAILED')
            setRejectedOperation(true)
          } catch { setError('本次保存未成功，本机原操作仍待核对。') }
        }
        if (pending && requestSent && sameContext && !unknown) {
          try { clearFarmOperation(pending.scope, pending.operation) }
          catch { setError('本次保存未成功，原输入仍在；本机待核对操作暂未清理。') }
        }
        if ((!unknown || photoRejected) && code === 'VERSION_CONFLICT') {
          const base = action.path.replace(/\/(corrections|voids|reviews)$/, '')
          client.request<Row>(base).then(result => { if (alive.current) setLatest(result) }).catch(() => {})
        }
      }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  function inventoryField(field: Field): Field {
    if (field.key === 'document_type') return { ...field, options: field.options?.filter(item => permissions.includes('inventory.' + item.value.toLowerCase())).map(item => item.value === 'TRANSFER' ? { ...item, label: '调拨' } : item) }
    if (!narrowInventory) {
      if (!inventory || !fullInventoryRead || !Object.hasOwn(inventoryChoices, field.key)) return field
      const choices = inventoryChoices[field.key]
      return { ...field, options: operation === 'ISSUE' && field.key === 'from_warehouse_id'
        ? choices.filter(option => inventoryWarehouses.some(row => row.warehouse_id === option.value && row.warehouse_type === 'BASE')) : choices }
    }
    const key = field.key.replace(/^\d+_/, '')
    const kind: InventoryOptionKind | null = key.endsWith('warehouse_id') ? 'warehouses' : key === 'lot_id' ? 'lots' : key === 'product_id' ? 'products' : key === 'station_id' ? 'stations' : key === 'recipient_group_id' ? 'groups' : key === 'recipient_unit_id' ? 'units' : null
    if (!kind || !kinds.includes(kind)) return field
    let rows = currentInventory?.[kind] ?? []
    const sourceWarehouse = currentInventory?.warehouses?.find(row => row.warehouse_id === values.from_warehouse_id)
    if (operation === 'ISSUE') {
      if (kind === 'warehouses') rows = rows.filter(row => row.warehouse_type === 'BASE')
      if (kind === 'groups' || kind === 'units') rows = rows.filter(row => sourceWarehouse && row.station_id === sourceWarehouse.station_id)
    }
    if (operation === 'TRANSFER' && key === 'to_warehouse_id' && sourceWarehouse) rows = rows.filter(row => row.warehouse_id !== sourceWarehouse.warehouse_id && row.warehouse_type !== sourceWarehouse.warehouse_type)
    return { ...field, options: rows.map(row => ({ value: str(row[kind === 'warehouses' ? 'warehouse_id' : kind === 'lots' ? 'lot_id' : kind === 'products' ? 'product_id' : kind === 'groups' ? 'group_id' : kind === 'units' ? 'unit_id' : 'station_id']), label: kind === 'lots' ? [row.brand, row.feed_name, row.lot_number].filter(Boolean).join(' / ') : kind === 'products' ? [row.brand, row.name].filter(Boolean).join(' / ') : [row.station_name, kind === 'units' ? row.group_name : '', row.name].filter(Boolean).join(' / ') })) }
  }
  const renderField = (field: Field) => {
    field = inventoryField(field)
    if (photoAssignment && field.key === 'capture_at') return <label key={field.key}><span>{field.label}</span><input aria-label={field.label} type="datetime-local" disabled={busy || uncertain} value={values.capture_at ?? ''} onChange={event => { if (!busy && !uncertain) fieldChange(field.key, event.target.value) }} /><button type="button" className="text-button" disabled={busy || uncertain || values._photo_time_unknown === 'true'} onClick={() => { if (!busy && !uncertain) change({ capture_at: '', _photo_time_unknown: 'true' }) }}>{values._photo_time_unknown === 'true' ? '已标为未知' : '标为未知'}</button></label>
    if (photoAssignment && field.key === 'unit_id') return <label key={field.key}><span>{field.label}</span><select aria-label={field.label} value={values.unit_id ?? ''} onChange={event => fieldChange(field.key, event.target.value)}><option value="">保留当前归属</option>{currentPhotoUnits?.rows?.map(row => <option key={str(row.unit_id)} value={str(row.unit_id)}>{[row.station_name, row.group_name, row.name, row.code ? '编号 ' + row.code : ''].filter(Boolean).join(' / ')}{row.status === 'INACTIVE' ? '（已停用）' : ''}</option>)}{values.unit_id && !currentPhotoUnits?.rows?.some(row => row.unit_id === values.unit_id) && <option value={values.unit_id} disabled>原选择单元（待核对）</option>}</select>{!currentPhotoUnits?.rows && !currentPhotoUnits?.error && <span role="status">正在读取照片归属单元…</span>}{currentPhotoUnits?.rows?.length === 0 && <span role="status">授权范围内暂无可选单元</span>}{currentPhotoUnits?.error && <span role="alert" className="form-error">{currentPhotoUnits.error}<button type="button" className="text-button" onClick={() => setPhotoUnitsRetry(value => value + 1)}>重新读取照片归属单元</button></span>}</label>
    if (photoAssignment && field.key === 'cycle_id' && !photoCaptureKnown && !values.cycle_id) return null
    if (photoAssignment && field.key === 'cycle_id') return <label key={field.key}><span>{field.label}</span><select aria-label={field.label} title={values.cycle_id || undefined} value={values.cycle_id ?? ''} disabled={!values.unit_id || !currentPhotoCycles?.rows} onChange={event => fieldChange(field.key, event.target.value)}><option value="">未选轮次</option>{currentPhotoCycles?.rows?.map(row => <option key={str(row.cycle_id)} value={str(row.cycle_id)} title={'轮次编号：' + str(row.cycle_id) + '；开始：' + str(row.opened_at) + (row.closed_at ? '；结束：' + str(row.closed_at) : '')} disabled={row.state === 'VOIDED'}>{({ OPEN: '养殖中', CLOSED: '已结束', CONFLICT: '日期冲突', VOIDED: '已作废' } as Record<string, string>)[str(row.state)]} / {photoCycleTime(row.opened_at)}{row.closed_at ? ' 至 ' + photoCycleTime(row.closed_at) : ''}</option>)}{values.cycle_id && !currentPhotoCycles?.rows?.some(row => row.cycle_id === values.cycle_id) && <option value={values.cycle_id}>原选择轮次（当前目录未列出）</option>}</select>{photoUnit && !currentPhotoCycles?.rows && !currentPhotoCycles?.error && <span role="status">正在读取养殖轮次…</span>}{!photoCaptureKnown && values.cycle_id && <button type="button" className="text-button" disabled={busy || uncertain} onClick={() => { if (!busy && !uncertain) fieldChange('cycle_id', '') }}>取消本次轮次选择</button>}{values.unit_id && currentPhotoCycles?.error && <span role="alert" className="form-error">{currentPhotoCycles.error}<button type="button" className="text-button" onClick={() => setPhotoCyclesRetry(value => value + 1)}>重新读取养殖轮次</button></span>}</label>
    if (field.key === 'document_type' && field.options?.length === 1 && values.document_type === field.options[0].value) return <label key={field.key}><span>{field.label}</span><input aria-label={field.label} readOnly value={field.options[0].label} /></label>
    if (field.key === 'to_warehouse_id' && materialMode === 'RETURN' && values._material_source && values.to_warehouse_id) return <label key={field.key}><span>{field.label}</span><input aria-label={field.label} readOnly value={sourceNames.get(values.to_warehouse_id) || '原领料仓库'} /></label>
    const source = action.materialCorrections?.find(item => field.key === item.index + '_' + (item.mode === 'RETURN' ? 'return_issue_line_id' : 'issue_line_id'))
    if (source) {
      const prefix = source.index + '_'
      const selected = { ...Object.fromEntries([...materialReferenceKeys, 'lot_id', 'to_warehouse_id'].map(key => [key, values[prefix + key] ?? ''])), _material_source: values[prefix + '_material_source'] ?? 'original' }
      return <FarmMaterialSource key={field.key} client={client} company={action.path.split('/')[2]} mode={source.mode} unitId={values.unit_id ?? ''} timeZone={str(feedUnits?.find(unit => unit.unit_id === values.unit_id)?.business_timezone) || action.businessTimezones?.[str(productionUnit?.station_id)]} names={sourceNames} values={selected} original={source.original} allowed={materialAllowed(source.mode)} fullReadAllowed={fullInventoryRead} authorityKey={JSON.stringify([actorId, permissions])} disabled={busy || uncertain} onChange={patch => change(Object.fromEntries(Object.entries(patch).map(([key, value]) => [prefix + key, value])))} />
    }
    if (action.materialCorrections?.some(item => [ ...materialReferenceKeys, 'lot_id' ].some(key => field.key === item.index + '_' + key))) return null
    return <label key={field.key}><span>{field.label}{field.required && ' *'}{field.key === 'occurred_at' && <span className="farm-timezone">（电脑时区：{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}）</span>}</span>{field.options ? <select aria-label={field.label} required={field.required} value={values[field.key] ?? ''} onChange={event => fieldChange(field.key, event.target.value)}><option value="">请选择</option>{field.options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select> : field.type === 'textarea' ? <textarea aria-label={field.label} required={field.required} rows={3} value={values[field.key] ?? ''} onChange={event => fieldChange(field.key, event.target.value)} /> : <input aria-label={field.label} required={field.required} type={field.type ?? 'text'} inputMode={field.type === 'decimal' ? 'decimal' : undefined} value={values[field.key] ?? ''} onChange={event => fieldChange(field.key, event.target.value)} />}{field.hint && <small>{field.hint}</small>}</label>
  }
  if(action.registryGroup&&(registryDenied||registryLost))return <AssetDialog title={action.title} closeDisabled={busy||uncertain} onClose={()=>{if(!busy&&!uncertain)onClose()}}><p role="alert">当前新增权限已变化，原草稿资料已清除。{uncertain?'原操作仍待核对，请由原操作者恢复权限后继续。':''}</p>{error&&<p role="alert">{error}</p>}<button disabled={busy} onClick={()=>{setBusy(true);void verifyRegistryGroup().then(fresh=>{if(!fresh||!action.registryGroup)return;action.registryGroup.onReauthorized(fresh);actionContext.current=client.contextVersion();setValues(submittedBody.current?Object.fromEntries(Object.entries(submittedBody.current).filter(([,v])=>typeof v==='string')) as Record<string,string>:action.initial??{});setRegistryDenied(false);setError('')}).catch(reason=>setError(farmError(reason))).finally(()=>setBusy(false))}}>重新核验新增管理组权限</button></AssetDialog>
  return <AssetDialog title={action.title} closeDisabled={busy || uncertain && !rejectedOperation} onClose={() => { if (!busy && (!uncertain || rejectedOperation)) onClose() }}>{action.summary}{action.hint && <p className="farm-operation-hint">{action.hint}</p>}{photoScope && <FarmPhotoCorrectionRecovery draft={photoLoad.draft} error={photoLoad.error} decision={photoDecision} busy={busy} onRestore={() => { void restorePhotoDraft() }} onDiscard={discardPhotoDraft} onReload={reloadPhotoDraft} />}{uncertain && <p role="status">{rejectedOperation ? '本次未保存。关闭后可在工作台查看并保留原内容。' : '上次结果尚未确认，内容已锁定。请用原操作重试，核对回执后再继续。'}</p>}<form className="farm-operation-form" onSubmit={event => { void submit(event) }}><fieldset disabled={busy || uncertain || photoDecision || Boolean(photoLoad.error)} className="farm-form-grid">{supplement && <FarmSupplementFields client={client} company={action.path.split('/')[2]} allowed={Boolean(action.supplementAllowed)} disabled={busy || uncertain} onSpeciesReady={setSupplementSpecies} onReadyChange={setSupplementReadyFor} unitId={values.unit_id ?? ''} cycleId={values.cycle_id ?? ''} batchId={values.batch_id ?? ''} original={action.initial ? { unitId: action.initial.unit_id ?? '', cycleId: action.initial.cycle_id ?? '', batchId: action.initial.batch_id ?? '' } : undefined} onChange={change} />}{(materialMode ? mainFields.filter(field => ['unit_id', 'occurred_at'].includes(field.key)) : mainFields).map(renderField)}{optionalFields.length > 0 && <details className="farm-optional"><summary>{['OBSERVATION', 'CLOSE_CYCLE'].includes(values.event_type ?? action.eventType ?? '') ? '更多信息（选填）' : '来源信息（选填）'}</summary>{optionalFields.map(renderField)}</details>}{needsFeedUnits && feedUnitError && <p role="alert" className="form-error">{feedUnitError}<button type="button" className="text-button" disabled={busy || uncertain} onClick={() => setFeedUnitRetry(value => value + 1)}>重新读取投喂塘口</button></p>}{needsFeedUnits && action.sourceReadAllowed && !feedUnits && !feedUnitError && <p role="status">正在读取投喂塘口…</p>}{materialMode && <FarmMaterialSource key={materialMode} client={client} company={action.path.split('/')[2]} mode={materialMode} original={action.allocationCorrection?.original} unitId={values.unit_id ?? ''} timeZone={str(feedUnits?.find(unit => unit.unit_id === values.unit_id)?.business_timezone) || action.businessTimezones?.[str(productionUnit?.station_id)]} names={sourceNames} values={values} allowed={materialAllowed(materialMode)} fullReadAllowed={fullInventoryRead} authorityKey={JSON.stringify([actorId, permissions])} onReadyChange={setMaterialReady} disabled={busy || uncertain} onChange={patch => { if (materialMode === 'ALLOCATE' && patch.issue_line_id !== values.issue_line_id) setTargets([{ key: crypto.randomUUID(), unit_id: '', count: '' }]); change(patch) }} />}{materialMode && displayFields.filter(field => !['unit_id', 'occurred_at'].includes(field.key)).map(renderField)}</fieldset>{narrowInventory && !operationAllowed && <p role="status">当前没有本次库存操作权限。</p>}{narrowInventory && operationAllowed && !currentInventory && !inventoryError && <p role="status">正在读取本次操作选项…</p>}{narrowInventory && inventoryError && <p role="alert" className="form-error">{inventoryError}<button type="button" className="text-button" disabled={busy || uncertain} onClick={() => setInventoryRetry(value => value + 1)}>重新读取操作选项</button></p>}{materialMode === 'ALLOCATE' && <fieldset className="farm-allocation-rows" disabled={busy || uncertain}><legend className="farm-visually-hidden">分给各塘的数量</legend>{targets.map((row, index) => <div className="farm-allocation-row" key={row.key}><label>分料塘口<select aria-label={'分料塘口' + (index + 1)} required value={row.unit_id} onChange={event => { change({}); setTargets(previous => previous.map(item => item.key === row.key ? { ...item, unit_id: event.target.value } : item)) }}><option value="">请选择管理组内的塘</option>{allocationUnits.filter(unit => unit.unit_id === row.unit_id || !targets.some(item => item.unit_id === unit.unit_id)).map(unit => <option key={str(unit.unit_id)} value={str(unit.unit_id)}>{unitLabel(unit)}</option>)}</select></label><label>分料公斤<input aria-label={'分料公斤' + (index + 1)} required inputMode="decimal" value={row.count} onChange={event => { change({}); setTargets(previous => previous.map(item => item.key === row.key ? { ...item, count: event.target.value } : item)) }} /></label>{!action.allocationCorrection && <button type="button" className="secondary" aria-label={'移除分料塘口' + (index + 1)} disabled={targets.length === 1} onClick={() => { change({}); setTargets(previous => previous.filter(item => item.key !== row.key)) }}>移除</button>}</div>)}{!action.allocationCorrection && <button type="button" className="secondary" disabled={targets.length >= Math.min(50, allocationUnits.length)} onClick={() => { change({}); setTargets(previous => [...previous, { key: crypto.randomUUID(), unit_id: '', count: '' }]) }}>增加分料塘口</button>}{values._source_group && !allocationUnits.length && <p role="status">当前授权范围内没有该管理组的塘。</p>}</fieldset>}{transfer && <section aria-label="转入塘设置">{targets.map((row, index) => <div className="farm-formula-input farm-transfer-target-row" key={row.key}><strong>目标塘 {index + 1}</strong><label>目标塘<select aria-label={'目标塘' + (index + 1)} required disabled={busy || uncertain || !productionUnit} value={row.unit_id} onChange={event => { change({}); setTargets(previous => previous.map(item => item.key === row.key ? { ...item, unit_id: event.target.value, needsUnitSelection: false } : item)) }}><option value="">请选择同基地塘</option>{targetUnits.filter(unit => unit.unit_id === row.unit_id || !targets.some(item => item.unit_id === unit.unit_id)).map(unit => <option key={str(unit.unit_id)} value={str(unit.unit_id)}>{unitLabel(unit)}</option>)}</select></label>{row.needsUnitSelection && <p role="status" className="form-error">请选择新的目标塘</p>}<label>实际转入数量<input aria-label={'目标塘' + (index + 1) + '实际转入数量'} inputMode="decimal" disabled={busy || uncertain} value={row.count} onChange={event => { change({}); setTargets(previous => previous.map(item => item.key === row.key ? { ...item, count: event.target.value } : item)) }} /></label><label>实际转入重量（公斤）<input aria-label={'目标塘' + (index + 1) + '实际转入重量（公斤）'} inputMode="decimal" disabled={busy || uncertain} value={row.weight_kg ?? ''} onChange={event => { change({}); setTargets(previous => previous.map(item => item.key === row.key ? { ...item, weight_kg: event.target.value } : item)) }} /></label>{action.transferCorrection && <label>数量依据<select aria-label={'目标塘' + (index + 1) + '数量依据'} disabled={busy || uncertain} value={row.measurement_basis ?? 'REPORTED'} onChange={event => { change({}); setTargets(previous => previous.map(item => item.key === row.key ? { ...item, measurement_basis: event.target.value } : item)) }}>{enumOptions('REPORTED', 'ESTIMATED', 'MEASURED').map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select></label>}<button type="button" className="secondary" aria-label={'移除目标塘' + (index + 1)} disabled={busy || uncertain || targets.length === 1} onClick={() => { change({}); setTargets(previous => previous.filter(item => item.key !== row.key)) }}>移除</button></div>)}<button type="button" className="secondary" disabled={busy || uncertain || targets.length >= Math.min(20, targetUnits.length)} onClick={() => { change({}); setTargets(previous => [...previous, { key: crypto.randomUUID(), unit_id: '', count: '' }]) }}>增加目标塘</button>{!targetUnits.length && productionUnit && <p role="status">当前授权范围没有其他同基地塘。</p>}<p className="boundary-note">转出与转入数量不一致时仍记录，系统会标记差异。</p>{cyclesLoading && <p role="status">正在读取来源塘期…</p>}{cyclesError && <p role="alert" className="form-error">{cyclesError}</p>}{values.unit_id && !cyclesLoading && !cycles.length && !cyclesError && <p role="status">源塘尚无可用塘期，请先登记放养。</p>}{values.unit_id && <button type="button" className="secondary" disabled={busy || uncertain || cyclesLoading} onClick={() => setCyclesRetry(value => value + 1)}>重新读取塘期</button>}</section>}{action.production && <details className="farm-optional" open={Number(templateVersion?.required_attachments ?? 0) > 0}><summary>{Number(templateVersion?.required_attachments ?? 0) > 0 ? `添加附件（至少${templateVersion!.required_attachments}个）` : '添加照片或附件（选填）'}</summary><FarmFiles client={client} company={action.path.split('/')[2]} purpose="ATTACHMENT" disabled={busy || uncertain} onBusyChange={setFileBusy} onUploaded={file => { submittedBody.current = null; setError(previous => previous.startsWith('此模板至少需要') ? '' : previous); setAttachments(previous => previous.some(item => item.asset_id === file.asset_id) ? previous : [...previous, file]) }} /></details>}{action.production && templateVersion && (templateVersion.fields as Row[] ?? []).some(field => field.compute) && values.occurred_at && <FormulaPreview client={client} company={action.path.split('/')[2]} templateId={values._template_id} version={Number(templateVersion.version)} fields={(templateVersion.fields as Row[]).map(field => ({ key: str(field.key), label: str(field.label), unit: field.unit ? str(field.unit) : null }))} context={{ event_type: values.event_type ?? action.eventType ?? '', occurred_at: iso(values.occurred_at), ...(values.unit_id ? { unit_id: values.unit_id } : {}), ...(values.cycle_id || values.source_cycle_id ? { cycle_id: values.cycle_id || values.source_cycle_id } : {}), ...(action.path.match(/\/records\/([^/]+)\/corrections/) ? { record_id: action.path.match(/\/records\/([^/]+)\/corrections/)![1] } : {}), ...Object.fromEntries(['batch_id', 'count', 'weight_kg'].filter(key => values[key]).map(key => [key, values[key]])), extra_values: Object.fromEntries(extraFields.filter(field => values['_extra_' + field.key] !== undefined && values['_extra_' + field.key] !== '').map(field => [str(field.key), field.value_type === 'BOOLEAN' ? values['_extra_' + field.key] === 'true' : values['_extra_' + field.key]])) }} disabled={busy || uncertain} corrections={calculationCorrections} onPendingChange={setCalculationPending} onCorrectionsChange={items => { submittedBody.current = null; command.current = crypto.randomUUID(); setCalculationCorrections(items) }} />}{calculationPending && <p role="status">人工校正尚未校验，请先校验后再提交作业。</p>}{showAlertStage && alertStandardsLoading && <p role="status">正在读取鱼种阶段…</p>}{showAlertStage && alertStandardsError && <p role="status">{alertStandardsError}</p>}{showAlertStage && !alertStandardsLoading && !alertStandardsError && !values.alert_standard_id && <p role="status">未选阶段，作业仍可保存；本塘保护标准将标记未齐。</p>}{templateLoading && <p role="status">正在读取模板字段…</p>}{error && <p role="alert" className="form-error">{error}</p>}{latest && <section><p role="status">服务器当前版本；上方输入已保留。</p><Facts value={latest} names={names} /></section>}<div className="drawer-actions">{requiresEventChoice && <span className="farm-submit-guide" role="status">先选择作业类型</span>}<button type="button" disabled={busy || uncertain && !rejectedOperation} className="secondary" onClick={onClose}>关闭</button><button type="submit" className="primary" disabled={busy || requiresEventChoice || rejectedOperation || photoDecision || Boolean(photoLoad.error) || photoNeedsEdit || !uncertain && narrowInventory && (!inventoryReady || Boolean(materialMode && materialReady !== materialSelectionKey(materialMode, values.unit_id ?? '', values, JSON.stringify([actorId, permissions])))) || fileBusy || calculationPending || templateLoading || Boolean(values._template_id && !templateVersion) || Boolean(latest) || transfer && !uncertain && !transferReady || !uncertain && !photoCyclesReady}>{busy ? '正在保存…' : uncertain ? '用原操作重试' : action.title}</button></div></form></AssetDialog>
}

export default function FarmWorkspace({ local = false, permissionMode = false, externalRefresh = 0, onPendingChange, onManageAccount, initialMemberId }: { initialMemberId?:string;local?: boolean; permissionMode?: boolean; externalRefresh?: number; onPendingChange?: (pending: boolean) => void; onManageAccount?:(id:string)=>void }) {
  const [client] = useState(() => new FarmClient(local)), [profile, setProfile] = useState<'admin' | 'reviewer' | 'farmer'>('admin')
  const [memberConfiguration,setMemberConfiguration]=useState<Row|null>(null),[joinConfiguration,setJoinConfiguration]=useState<Row|null>(null)
  const [organizations, setOrganizations] = useState<FarmOrganization[]>([]), [company, setCompany] = useState(''), [bootstrap, setBootstrap] = useState<FarmBootstrap | null>(null), [sessionName, setSessionName] = useState('')
  const [pendingCompany, setPendingCompany] = useState('')
  const [inventoryView, setInventoryView] = useState<'balances' | 'documents' | 'issues' | 'allocations' | 'destinations'>('balances')
  const [uploadedFiles, setUploadedFiles] = useState<FarmUploadedFile[]>([]), [photoFilter, setPhotoFilter] = useState(''), [photoDate, setPhotoDate] = useState(''), [tab, setTab] = useState<Tab>(permissionMode ? 'members' : tabs.find(([key]) => ['production', 'structure', 'reports', 'labDocuments', 'reportStandards'].includes(key) && key === new URLSearchParams(window.location.search).get('farm-section'))?.[0] ?? 'overview'), [refresh, setRefresh] = useState(0), [error, setError] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false)
  useEffect(() => { setRefresh(value => value + 1) }, [externalRefresh])
  const [action, setAction] = useState<Action | null>(null), [detail, setDetail] = useState<{ title: string; value: unknown; history?: unknown; record?: Row; photo?: Row; member?: Row; template?: Row; mediaUrl?: string; mediaType?: string; job?: Row; permissions?: PermissionState; permissionMember?: Row; stationSettings?: Row; recordVersion?: boolean; batchTrace?: boolean; preview?: Row; groupMove?: Row; dailyTotalsPath?: string; dailyTotalsAccess?: DailyTotalsAccess } | null>(null)
  const [scopeMember, setScopeMember] = useState<Row | null>(null)
  const memberContext = useRef<string | null>(null)
  const [scopePending, setScopePending] = useState(false), [memberPending, setMemberPending] = useState(false), [permissionPending, setPermissionPending] = useState(false)
  const [companySettingsPending, setCompanySettingsPending] = useState(false), [alertPending, setAlertPending] = useState(false), [actionPending, setActionPending] = useState(false)
  const [unitRegistryPending, setUnitRegistryPending] = useState(false)
  const [registryEpoch,setRegistryEpoch]=useState(0),[registryCreatedGroup,setRegistryCreatedGroup]=useState<{group_id:string;station_id:string}|null>(null)
  const registryScope=useRef({company,actorId:bootstrap?.member.user_id});registryScope.current={company,actorId:bootstrap?.member.user_id}
  const [groupMovePending, setGroupMovePending] = useState(false)
  const onUnitRegistryPending = useCallback((pending: boolean) => { setUnitRegistryPending(pending); if (pending) setNotice('') }, [])
  const [templateEditor, setTemplateEditor] = useState<{ template_id: string; name: string; organization_id?: string | null } | null>(null)
  const [templatePending, setTemplatePending] = useState(false), [photoPending, setPhotoPending] = useState(false), [reviewPending, setReviewPending] = useState(false), [mapPending, setMapPending] = useState(false)
  const [qualityPending, setQualityPending] = useState(false)
  const [operationRecoveryBusy, setOperationRecoveryBusy] = useState(false)
  const otherWorkspaceLocked = operationRecoveryBusy || groupMovePending || qualityPending || companySettingsPending || alertPending || actionPending || templatePending || photoPending || reviewPending || mapPending || scopePending || memberPending || permissionPending
  const workspaceLocked=unitRegistryPending||otherWorkspaceLocked
  const pendingCallback = useRef(onPendingChange); pendingCallback.current = onPendingChange
  useEffect(() => { pendingCallback.current?.(workspaceLocked) }, [workspaceLocked])
  useEffect(() => () => { pendingCallback.current?.(false) }, [])
  useEffect(() => {
    if (!workspaceLocked) return
    const preventLoss = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', preventLoss)
    return () => window.removeEventListener('beforeunload', preventLoss)
  }, [workspaceLocked])
  const sequence = useRef(0), detailSequence = useRef(0), detailAbort = useRef<AbortController | null>(null), mediaSequence = useRef(0), ownedMedia = useRef<string | undefined>(undefined)
  const dailyAccess = useRef<{ company: string; bootstrap: FarmBootstrap | null }>({ company, bootstrap })
  dailyAccess.current.company = company
  const dailyRequest = useRef<{ path: string; access: DailyTotalsAccess; controller: AbortController } | null>(null)
  function canReadDaily(path: string, access: DailyTotalsAccess, authority = dailyAccess.current.bootstrap) {
    return Boolean(authority && access.company === dailyAccess.current.company &&
      access.company === authority.organization.organization_id && access.actor && access.actor === authority.member.user_id &&
      access.client === client.contextVersion() && authority.member.permissions?.includes('production.read') &&
      Array.isArray(authority.units) && authority.units.some(unit => str(unit.unit_id) === path.split('/')[2]))
  }
  const replaceOwnedMedia = (url?: string) => { if (ownedMedia.current !== url) releaseFarmMediaUrl(ownedMedia.current); ownedMedia.current = url }
  useEffect(() => { if (detail?.mediaUrl !== ownedMedia.current) replaceOwnedMedia() }, [detail?.mediaUrl, detail?.value])
  useEffect(() => () => replaceOwnedMedia(), [company])
  useEffect(() => { const clear = () => { mediaSequence.current += 1; detailAbort.current?.abort(); replaceOwnedMedia(); setDetail(previous => previous && !previous.recordVersion && !previous.dailyTotalsPath ? { ...previous, mediaUrl: undefined, mediaType: undefined } : null) }; const events = ['huahai-permissions-changed', 'huahai-admin-session-ended']; for (const event of events) window.addEventListener(event, clear); return () => { for (const event of events) window.removeEventListener(event, clear) } }, [])
  const names = new Map<string, string>()
  if (bootstrap) {
    names.set(bootstrap.organization.organization_id, bootstrap.organization.name)
    const catalogs: Array<[Row[], string]> = [[bootstrap.stations, 'station_id'], [bootstrap.groups, 'group_id'], [bootstrap.units, 'unit_id'], [bootstrap.species, 'species_id'], [bootstrap.warehouses, 'warehouse_id'], [bootstrap.feed_products, 'product_id'], [bootstrap.feed_lots, 'lot_id']]
    for (const [rows, key] of catalogs) for (const row of rows) names.set(str(row[key]), str(row.name ?? row.lot_number ?? row[key]))
  }
  const orgPath = useCallback((path: string) => client.organizationPath(company, path), [client, company])
  const can = (permission: string) => Boolean(bootstrap?.member.permissions?.includes(permission))
  const canViewAlertWorkspace = ['iot.alert_points.read', 'iot.alert_points.configure', 'iot.alert_imports.read', 'iot.alert_imports.edit', 'iot.alerts.read', 'iot.alerts.configure', 'iot.alerts.standard_configure', 'iot.alerts.species_configure', 'iot.alert_rules.read', 'iot.alert_rules.edit', 'iot.alert_rules.activate', 'iot.alert_simulations.read', 'iot.alert_simulations.run', 'iot.alert_baselines.read', 'iot.alert_baselines.edit', 'iot.alert_baselines.confirm', 'iot.weather.read', 'iot.weather.configure'].some(can)
  const isCompanyAdmin = Boolean(bootstrap?.member.is_company_permission_owner && can('members.permission_manage'))
  const isManager = ['structure.group.create', 'structure.group.update', 'structure.unit.create', 'structure.unit.update', 'structure.unit.geometry', 'structure.unit.point_binding', 'species.create', 'templates.create', 'templates.publish'].some(can)
  const canReview = Boolean((bootstrap?.member.is_reviewer || bootstrap?.member.is_company_permission_owner) && can('records.review'))
  const contextOptions = (rows: Row[], key: string) => rows.map(row => ({ value: str(row[key]), label: [names.get(str(row.station_id)), key === 'unit_id' ? names.get(str(row.group_id)) : '', str(row.name)].filter(Boolean).join(' / ') }));
  const unitOptions = contextOptions(bootstrap?.units ?? [], 'unit_id'), groupOptions = contextOptions(bootstrap?.groups ?? [], 'group_id'), stationOptions = options(bootstrap?.stations ?? [], 'station_id'), warehouseOptions = options(bootstrap?.warehouses ?? [], 'warehouse_id'), lotOptions = options(bootstrap?.feed_lots ?? [], 'lot_id')
  const showAction = (next: Action) => { if (workspaceLocked) return; detailAbort.current?.abort(); detailSequence.current += 1; setDetail(null); setAction(next) }
  const loadCompanies = useCallback(async (selectedProfile?: 'admin' | 'reviewer' | 'farmer') => {
    const ticket = ++sequence.current; detailAbort.current?.abort(); setBusy(true); setError(''); setBootstrap(null); setTemplateEditor(null); setCompany(''); setPendingCompany(''); setPhotoDate(''); setAction(null); setDetail(null); setScopeMember(null); setOrganizations([])
    try {
      if (local && selectedProfile) { const session = await client.localSession(selectedProfile); setSessionName(session.user.display_name) }
      const companies = new Map<string, FarmOrganization>(), cursors = new Set<string>(); let cursor = ''
      for (let page = 0; page < 100; page += 1) {
        const query = new URLSearchParams({ limit: '200' }); if (cursor) query.set('cursor', cursor)
        const result = await client.request<FarmPage<FarmOrganization>>('/me/companies?' + query)
        if (ticket !== sequence.current) return
        if (!Array.isArray(result?.items) || typeof result.has_more !== 'boolean' || result.items.some(item => !item || typeof item.organization_id !== 'string' || !item.organization_id || typeof item.name !== 'string')) throw new Error('公司目录响应不完整，请刷新页面重试。')
        for (const item of result.items) companies.set(item.organization_id, item)
        if (companies.size > 10000) throw new Error('公司目录过多，无法完整载入，请联系平台管理员。')
        if (!result.has_more) { setOrganizations([...companies.values()]); return }
        if (typeof result.next_cursor !== 'string' || !result.next_cursor || cursors.has(result.next_cursor)) throw new Error('公司目录分页未完成，请刷新页面重试。')
        cursors.add(result.next_cursor); cursor = result.next_cursor
      }
      throw new Error('公司目录分页过多，无法完整载入，请联系平台管理员。')
    } catch (reason) { if (ticket === sequence.current) setError((reason instanceof FarmRequestError || reason instanceof AdminRequestError) && reason.status === 403 ? '当前身份暂不能读取公司目录，请联系公司负责人或平台管理员核对。' : farmError(reason)) }
    finally { if (ticket === sequence.current) setBusy(false) }
  }, [client, local])
  useEffect(() => { if (!local) void loadCompanies(); return () => { detailAbort.current?.abort(); sequence.current += 1 } }, [loadCompanies, local])
  async function switchCompany(id: string) {
    if (workspaceLocked) return
    if (permissionMode) { const url = new URL(window.location.href); if(id) url.searchParams.set('company_id',id); else url.searchParams.delete('company_id'); window.history.replaceState(window.history.state,'',url.pathname+url.search) }
    setPendingCompany(id)
    if (company && company !== id) { const url = new URL(window.location.href); url.searchParams.delete('quality-report');url.searchParams.delete('people_member_id'); window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash) }
    memberContext.current = null
    const ticket = ++sequence.current; detailAbort.current?.abort(); setCompany(''); setPhotoDate(''); setBootstrap(null); setTemplateEditor(null); setUploadedFiles([]); setDetail(null); setScopeMember(null); setAction(null); setNotice(''); setError(''); setBusy(true)
    try { if (id) { await client.companyContext(id); if (ticket === sequence.current) setCompany(id) } }
    catch (reason) { if (ticket === sequence.current) setError(farmError(reason)) }
    finally { if (ticket === sequence.current) { setPendingCompany(''); setBusy(false) } }
  }
  useEffect(() => { const requested = new URLSearchParams(window.location.search).get('company_id'); if ((permissionMode || new URLSearchParams(window.location.search).get('farm-section')==='structure') && requested && !company && !busy && !pendingCompany && organizations.some(item => item.organization_id === requested)) void switchCompany(requested) }, [organizations, permissionMode])
  useEffect(() => {
    if (!company) return
    const controller = new AbortController()
    client.request<FarmBootstrap>(orgPath('/bootstrap'), 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return
      dailyAccess.current.bootstrap = result
      const pending = dailyRequest.current
      if (pending && !canReadDaily(pending.path, pending.access, result)) pending.controller.abort()
      setDetail(previous => previous?.dailyTotalsPath && (!previous.dailyTotalsAccess || !canReadDaily(previous.dailyTotalsPath, previous.dailyTotalsAccess, result)) ? null : previous)
      const permissions = result.member.permissions ?? []
      if (!permissionMode && !permissions.includes('production.read') && alertConfigurationPermissions.some(permission => permissions.includes(permission))) setTab(current => current === 'overview' ? 'alerts' : current)
      else if (!permissionMode && !permissions.includes('production.read') && ['production.feed', 'production.supplement'].some(permission => permissions.includes(permission))) setTab(current => current === 'overview' ? 'production' : current)
      else if (!permissionMode && !permissions.includes('production.read') && ['inventory.purchase', 'inventory.transfer', 'inventory.issue', 'inventory.return', 'allocations.create'].some(permission => permissions.includes(permission))) setTab(current => current === 'overview' ? 'inventory' : current)
      else if (!permissionMode && !permissions.includes('production.read') && (permissions.includes('photos.submit') || onlyPhotoPermissions(permissions))) setTab(current => current === 'overview' ? 'photos' : current)
      if (!permissionMode && !permissions.includes('production.read') && qualityPermissions.some(code => permissions.includes(code))) setTab(current => current === 'overview' ? (['reports', 'labDocuments', 'reportStandards'] as const).find(view => qualityViewAllowed(view, permissions)) ?? current : current)
      setTab(current => ['reports', 'labDocuments', 'reportStandards'].includes(current) && !qualityViewAllowed(current as QualityView, permissions) ? permissions.includes('production.read') ? 'overview' : (['reports', 'labDocuments', 'reportStandards'] as const).find(view => qualityViewAllowed(view, permissions)) ?? (permissions.includes('photos.read') || permissions.includes('photos.submit') ? 'photos' : 'overview') : current)
      setBootstrap(result)
    }).catch(reason => {
      if (controller.signal.aborted) return
      if ((reason instanceof FarmRequestError || reason instanceof AdminRequestError) && [401, 403, 404].includes(reason.status)) {
        dailyAccess.current.bootstrap = null
        dailyRequest.current?.controller.abort()
        setDetail(previous => previous?.dailyTotalsPath ? null : previous)
      }
      setError(farmError(reason))
    })
    return () => controller.abort()
  }, [company, refresh, client, orgPath, permissionMode])
  function saved(result: Row, recovered?: FarmPendingOperation, currentPermissions?:string[]) {
    if (/^\/organizations\/[^/]+\/join-requests\/[^/]+\/decision$/.test(action?.path ?? '')) window.dispatchEvent(new Event('huahai-join-requests-changed'))
    if (result.preview_id && action?.path.endsWith('/structure/preview')) { setAction(null); setDetail({ title: '结构新增预览', value: result, preview: result }); return }
    const recoveredGroup=recovered?.path===orgPath('/groups')?{company,actorId:bootstrap?.member.user_id,stationId:str(recovered.body.station_id)}:undefined
    if(action?.registryGroup||recoveredGroup){
      const scope=action?.registryGroup??recoveredGroup!
      if(registryScope.current.company!==scope.company||registryScope.current.actorId!==scope.actorId)return
      setBootstrap(previous=>previous?{...previous,member:currentPermissions&&JSON.stringify([...currentPermissions].sort())!==JSON.stringify([...(previous.member.permissions??[])].sort())?{...previous.member,permissions:currentPermissions}:previous.member,groups:previous.groups.some(row=>row.group_id===result.group_id)?previous.groups:[...previous.groups,result]}:previous)
      setRegistryCreatedGroup({group_id:str(result.group_id),station_id:scope.stationId});setAction(null);setNotice('管理组已创建，正在读取选项。');return
    }
    const receipt = result as FarmReceipt
    const rows = receipt.records ?? [receipt]
    const difference = rows.some(row => row.discrepancies?.length)
    setNotice(receipt.effect_status || receipt.records ? `${difference ? '已记录，有账实差异' : '已记录，正式生效'}；${rows.every(row => row.review_status === 'EXEMPT') ? '负责人本人提交，免复核' : rows.every(row => row.review_status === 'PENDING') ? '待事后复核' : '复核状态以记录详情为准'}。` : '已保存。')
    const resumeMember = memberContext.current && action?.path.includes('/members/' + memberContext.current) ? memberContext.current : result.status === 'APPROVED' && typeof result.membership_id === 'string' && can('members.read') ? result.membership_id : null
    const directoryChanged = action && /^\/organizations\/[^/]+\/(?:groups(?:\/[^/]+(?:\/corrections)?)?|units(?:\/[^/]+(?:\/corrections)?)?|species|structure\/apply|stations\/[^/]+\/settings)$/.test(action.path)
    const catalogChanged = action?.method === 'PATCH' && action.path.match(/^\/organizations\/([^/]+)\/(warehouses|feed-products)\/([^/]+)$/)
    if (catalogChanged && decodeURIComponent(catalogChanged[1]) === company && result.organization_id === company) {
      const key = catalogChanged[2] === 'warehouses' ? 'warehouses' : 'feed_products', idKey = key === 'warehouses' ? 'warehouse_id' : 'product_id', id = decodeURIComponent(catalogChanged[3])
      setBootstrap(previous => previous && previous.organization.organization_id === company ? { ...previous, [key]: previous[key].map(row => row[idKey] === id && Number(row.version) <= Number(result.version) ? { ...row, name: result.name, status: result.status, version: result.version } : row) } : previous)
    }
    setAction(null); setDetail(null)
    if (directoryChanged) setBootstrap(null)
    setRefresh(previous => previous + 1)
    if (resumeMember) void openMember(resumeMember)
  }
  async function openMember(id: string) {
    detailAbort.current?.abort(); const controller = new AbortController(); detailAbort.current = controller
    const ticket = sequence.current, detailTicket = ++detailSequence.current; setError(''); memberContext.current = id
    try {
      const [member, scopes] = await Promise.all([
        client.request<Row>(orgPath(`/members/${encodeURIComponent(id)}`), 'GET', undefined, controller.signal),
        client.request<FarmPage<Row>>(orgPath(`/members/${encodeURIComponent(id)}/scopes`), 'GET', undefined, controller.signal),
      ])
      if (controller.signal.aborted || ticket !== sequence.current || detailTicket !== detailSequence.current) return
      if (member.membership_id !== id || member.organization_id !== company || typeof member.display_name !== 'string' || !Number.isSafeInteger(member.version) || !Array.isArray(scopes.items) || scopes.has_more !== false) throw new Error('成员资料未完整读取，请重新打开。')
      setDetail({ title: '成员设置：' + member.display_name, value: { display_name: member.display_name, role_code: memberDisplayValue(member, 'role_code'), status: member.status, scope_mode: memberDisplayValue(member, 'scope_mode') }, member: { ...member, scopes: scopes.items } })
    } catch (failure) { if (!controller.signal.aborted && ticket === sequence.current && detailTicket === detailSequence.current) setError(farmError(failure)) }
  }
  const initiallyOpenedMember=useRef(''),initialMemberCompany=useRef(new URLSearchParams(window.location.search).get('company_id'))
  useEffect(()=>{const expectedCompany=initialMemberCompany.current,key=company+':'+initialMemberId;if(initialMemberId&&bootstrap?.organization.organization_id===company&&company===expectedCompany&&can('members.read')&&initiallyOpenedMember.current!==key){initiallyOpenedMember.current=key;void openMember(initialMemberId)}},[company,bootstrap,initialMemberId])
  async function readDetail(title: string, path: string, historyPath?: string, kind?: 'record' | 'recordVersion' | 'photo' | 'job' | 'stationSettings' | 'batchTrace', previousDailyAccess?: DailyTotalsAccess) {
    const access = path.split('?')[0].endsWith('/daily-totals') ? previousDailyAccess ?? { company, actor: bootstrap?.member.user_id ?? '', client: client.contextVersion() } : undefined
    if (access && !canReadDaily(path, access)) { setDetail(previous => previous?.dailyTotalsPath ? null : previous); setError('当前日汇总访问范围已变化，请重新选择授权塘。'); return }
    memberContext.current = null
    detailAbort.current?.abort(); const controller = new AbortController(); detailAbort.current = controller
    dailyRequest.current = access ? { path, access, controller } : null
    const ticket = sequence.current, detailTicket = ++detailSequence.current; setError('')
    try {
      const result = await client.request<Row>(orgPath(path), 'GET', undefined, controller.signal)
      if (kind === 'recordVersion') {
        const [target, search] = path.split('?'), expected = new URLSearchParams(search).get('revision_id'), selected = result.current_revision as Row | undefined
        if (result.is_historical !== true || (result.record as Row | undefined)?.record_id !== target.split('/').at(-1) || selected?.revision_id !== expected || !Number.isSafeInteger(result.revision) || result.revision !== selected?.revision_no || !Array.isArray(result.allowed_actions) || result.allowed_actions.length !== 0 || !result.payload) throw new Error('未能核对报告引用的作业版本，请重新读取。')
      }
      const assignmentHistory = historyPath ? await client.request<unknown>(orgPath(historyPath), 'GET', undefined, controller.signal) : undefined
      const history = kind === 'photo' ? { 归属历史: assignmentHistory, 内容历史: await client.request<unknown>(orgPath(path + '/content-history'), 'GET', undefined, controller.signal), 拍摄日期依据历史: await photoDateHistory(client, orgPath(path + '/capture-date-history'), controller.signal) } : assignmentHistory
      if (!controller.signal.aborted && ticket === sequence.current && detailTicket === detailSequence.current) {
        if (access && !canReadDaily(path, access)) { setDetail(previous => previous?.dailyTotalsPath ? null : previous); return }
        setDetail({ title, value: result, history, ...(access ? { dailyTotalsPath: path, dailyTotalsAccess: access } : {}), ...(kind === 'recordVersion' ? { recordVersion: true } : {}), ...(kind === 'batchTrace' ? { batchTrace: true } : {}), ...(kind === 'record' ? { record: { ...result, record_id: (result.record as Row).record_id, record_kind: (result.record as Row).record_kind } } : kind === 'photo' ? { photo: result } : kind === 'job' ? { job: result } : kind === 'stationSettings' ? { stationSettings: result } : {}) })
      }
    } catch (reason) {
      if (ticket === sequence.current && !controller.signal.aborted) {
        if (access && (!canReadDaily(path, access) || (reason instanceof FarmRequestError || reason instanceof AdminRequestError) && [401, 403, 404].includes(reason.status))) setDetail(previous => previous?.dailyTotalsPath ? null : previous)
        setError(farmError(reason))
      }
    } finally { if (dailyRequest.current?.controller === controller) dailyRequest.current = null }
  }
  async function openMedia(assetId: string, contentType = 'image/jpeg') {
    const ticket = sequence.current, detailTicket = detailSequence.current, mediaTicket = ++mediaSequence.current
    detailAbort.current?.abort(); const controller = new AbortController(); detailAbort.current = controller
    setError(''); replaceOwnedMedia(); setDetail(previous => previous ? { ...previous, mediaUrl: undefined, mediaType: undefined } : previous)
    const active = () => !controller.signal.aborted && ticket === sequence.current && detailTicket === detailSequence.current && mediaTicket === mediaSequence.current
    try {
      const url = await client.mediaUrl(company, assetId, contentType === 'application/pdf' ? 'DOWNLOAD' : 'VIEW', controller.signal)
      if (active()) { replaceOwnedMedia(url); setDetail(previous => previous ? { ...previous, mediaUrl: url, mediaType: contentType } : previous) }
      else releaseFarmMediaUrl(url)
    } catch (reason) { if (active()) setError(farmError(reason)) }
  }
  function actionPermission(path: string, title: string, method = 'POST'): string {
    if (path === '/production/events') return title.includes('投喂') ? 'production.feed' : title.includes('转塘') ? 'production.transfer' : ''
    if (path === '/inventory/documents') return ''
    if (path.startsWith('/members/')) return path.endsWith('/scopes') ? 'members.scope_manage' : 'members.update'
    if (path.startsWith('/join-requests/')) return 'members.join_review'
    if (path.startsWith('/stations/') && path.endsWith('/settings')) return 'structure.station.configure'
    if (path === '/reviewers') return 'members.reviewer_manage'
    if (path === '/directory-settings') return 'company.directory.update'
    if (path.startsWith('/groups')) return 'structure.group.' + (method === 'PATCH' ? 'update' : 'create')
    if (path.startsWith('/units')) return path.endsWith('/geometry-versions') ? 'structure.unit.geometry' : path.endsWith('/point-bindings') ? 'structure.unit.point_binding' : 'structure.unit.' + (method === 'PATCH' ? 'update' : 'create')
    if (path === '/species') return 'species.create'
    if (path.startsWith('/templates')) return path.endsWith('/versions') ? 'templates.publish' : 'templates.create'
    if (path.startsWith('/photos')) return path.endsWith('/voids') ? 'photos.void' : path.endsWith('/corrections') ? 'photos.correct' : 'photos.submit'
    if (path.startsWith('/records')) return path.endsWith('/reviews') ? 'records.review' : path.endsWith('/voids') ? 'records.void' : 'records.correct'
    if (path === '/material-allocations') return 'allocations.create'
    if (['/warehouses', '/feed-products', '/feed-lots'].some(prefix => path === prefix || path.startsWith(prefix + '/'))) return 'inventory.purchase'
    return ''
  }
  const purePhotos = onlyPhotoPermissions(bootstrap?.member.permissions ?? [])
  const photoCaptureAt = typeof detail?.photo?.capture_at === 'string' && Number.isFinite(Date.parse(detail.photo.capture_at)) ? detail.photo.capture_at : undefined
  const photoQuery = new URLSearchParams(); if (photoFilter) photoQuery.set('assignment_state', photoFilter); if (photoDate) photoQuery.set('capture_date', photoDate)
  const collection = (title: string, path: string, columns: string[], onDetail?: (row: Row) => void, actions?: ReactNode) => <Collection key={company + path} title={title} path={orgPath(path)} client={client} names={names} columns={columns} refresh={refresh} onDetail={onDetail} actions={actions} />
  const createRegistryGroup=(stationId:string)=>{
    if(otherWorkspaceLocked||action||!bootstrap?.member.user_id||!can('structure.group.create')||!can('structure.unit.create')||!bootstrap.stations.some(row=>row.station_id===stationId))return
    const originalActor=bootstrap.member.user_id
    const scope={company,actorId:originalActor,stationId,onDenied:()=>{setRegistryEpoch(value=>value+1);setRegistryCreatedGroup(null);setBootstrap(null)},onReauthorized:(fresh:FarmBootstrap)=>{if(registryScope.current.company!==company||fresh.organization.organization_id!==company||fresh.member.user_id!==originalActor)throw new FarmRequestError('SCOPE_FORBIDDEN','公司或操作者已变化，原操作仍保留。',403);setBootstrap(fresh)}}
    detailAbort.current?.abort();detailSequence.current+=1;setDetail(null)
    setAction({title:'新增管理组',path:orgPath('/groups'),fields:[{key:'station_id',label:'基地',required:true,initial:stationId,options:stationOptions.filter(row=>row.value===stationId)},{key:'name',label:'管理组名称',required:true}],registryGroup:scope,validateReceipt:(result,body)=>{if(registryScope.current.company!==scope.company||registryScope.current.actorId!==scope.actorId||result.station_id!==scope.stationId||body.station_id!==scope.stationId||typeof result.group_id!=='string'||!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(result.group_id)||result.version!==1||result.organization_id!==scope.company||result.created_by!==scope.actorId||typeof body.name!=='string'||result.name!==body.name.trim())throw new FarmRequestError('RESPONSE_INVALID','管理组回执尚未确认，请核对原操作。')}})
  }
  const button = (title: string, path: string, fields: Field[], payload?: Action['payload'], method?: string, hint?: string) => (!actionPermission(path, title, method) || can(actionPermission(path, title, method))) ? <button className="secondary" disabled={workspaceLocked} onClick={() => showAction({ title, path: orgPath(path), fields, payload, method, hint, production: path === '/production/events', units: bootstrap?.units ?? [], businessTimezones: bootstrap?.business_timezones ?? {}, templates: bootstrap?.templates ?? [], sourceReadAllowed: path === '/production/events' && title.includes('投喂') ? can('production.feed') : can('inventory.read'), groups: bootstrap?.groups ?? [], eventType: path === '/production/events' ? title.includes('投喂') ? 'FEED' : title.includes('转塘') ? 'TRANSFER' : undefined : undefined })}>{title}</button> : null
  const catalogRow = (kind: 'warehouses' | 'feed-products', row: Row) => {
    const noun = kind === 'warehouses' ? '仓库' : '饲料产品', id = str(row[kind === 'warehouses' ? 'warehouse_id' : 'product_id']), version = Number(row.version)
    const known = Number.isSafeInteger(version) && version > 0 && ['ACTIVE', 'INACTIVE'].includes(str(row.status)), inactive = row.status === 'INACTIVE'
    return <div className="farm-resource-row" key={kind + id}><strong>{[kind === 'feed-products' ? row.brand : '', row.name].filter(Boolean).join(' / ')}</strong><span>{row.status === 'ACTIVE' ? '在用' : inactive ? '已停用' : '状态待核对'} · 版本{known ? version : '未确认'}</span>{known && can('inventory.purchase') && <>{button('修改' + noun + '名称', '/' + kind + '/' + encodeURIComponent(id), [{ key: 'name', label: noun + '名称', required: true, initial: str(row.name) }], values => ({ name: values.name.trim(), expected_version: version }), 'PATCH')}{button((inactive ? '恢复' : '停用') + noun, '/' + kind + '/' + encodeURIComponent(id), [], () => ({ status: inactive ? 'ACTIVE' : 'INACTIVE', expected_version: version }), 'PATCH', str(row.name))}</>}</div>
  }
  async function addIamMember() {
    detailAbort.current?.abort(); const controller = new AbortController(); detailAbort.current = controller
    const ticket = sequence.current, detailTicket = ++detailSequence.current; setError(''); setBusy(true)
    try {
      const people = await companyUsers(company, controller.signal)
      if (ticket !== sequence.current || detailTicket !== detailSequence.current) return
      showAction({ title: '纳入现有后台员工', path: orgPath('/members/from-admin'), fields: [{ key: 'admin_user_id', label: '本公司后台员工', required: true, options: people.map(person => ({ value: person.user_id, label: person.display_name + (person.login_name ? `（${person.login_name}）` : '') })) }, { key: 'role_code', label: '农事业务职责', required: true, initial: 'FARMER', options: enumOptions('FARMER', 'MANAGER', 'PHOTO_MANAGER', 'COMPANY_ADMIN') }, { key: 'scope_mode', label: '生产资源模式', required: true, initial: 'SCOPED', options: enumOptions('SCOPED', 'ALL_COMPANY') }], hint: '后台员工将取得独立的农事成员身份，不合并其微信身份。默认按授权范围纳入，初始没有生产资源；保存后请配置资源范围和具体功能。公司业务管理员预设不会自动成为公司最高负责人。' })
    } catch (reason) { if (ticket === sequence.current && !controller.signal.aborted) setError(farmError(reason)) }
    finally { if (ticket === sequence.current) setBusy(false) }
  }
  function editTemplateVersion(template: Row) {
    detailAbort.current?.abort(); detailSequence.current += 1; setDetail(null); setAction(null)
    setTemplateEditor({ template_id: str(template.template_id), name: str(template.name), ...(template.organization_id === null ? { organization_id: null } : typeof template.organization_id === 'string' ? { organization_id: template.organization_id } : {}) })
  }
  const recordDetail = (row: Row) => { const id = str(row.record_id); void readDetail('作业详情与版本', `/records/${id}`, `/records/${id}/revisions`, 'record') }
  const eventAction = (initial?: Row, record?: Row): Action => {
    if (initial && !initial.unit_id && record && Array.isArray(record.production_lines)) {
      const units = [...new Set((record.production_lines as Row[]).map(line => str(line.unit_id)).filter(Boolean))]
      if (units.length === 1) initial = { ...initial, unit_id: units[0] }
    }
    return ({ supplementAllowed: can('production.supplement'), production: true, units: bootstrap?.units ?? [], templates: bootstrap?.templates ?? [], calculationCorrections: initial?.calculation_corrections as CalculationCorrection[] ?? [], title: record ? '提交作业更正' : '记录生产作业', path: orgPath(record ? `/records/${record.record_id}/corrections` : '/production/events'), fields: [
    { key: 'event_type', label: '作业类型', required: true, options: enumOptions('STOCK', 'SUPPLEMENT', 'MORTALITY', 'HARVEST', 'CLOSE_CYCLE', 'OBSERVATION').filter(option => can('production.' + option.value.toLowerCase())) },
    { key: 'unit_id', label: '生产单元', required: !initial?.cycle_id, options: unitOptions, hint: initial?.cycle_id ? '已关联原塘期；不更换单元时可留空。' : undefined }, timeField,
    { key: 'species_id', label: '物种（首次放养必填）', options: options(bootstrap?.species ?? [], 'species_id') },
    { key: 'batch_id', label: '对应原批次' },
    { key: 'count', label: '数量', hint: '数量与重量至少填一项，观察和结束可留空。' },
    { key: 'weight_kg', label: '人工重量（公斤）' }, { key: 'measurement_basis', label: '数量依据', required: true, initial: 'REPORTED', options: enumOptions('REPORTED', 'ESTIMATED', 'MEASURED') }, { key: 'supplier_name', label: '来源／供应商' }, { key: 'source_reference', label: '来源凭据' }, noteField, ...(record ? [reasonField] : [])
  ], initial: initial ? { _template_id: str((initial.template_ref as Row | undefined)?.template_id), _template_version: str((initial.template_ref as Row | undefined)?.version), ...Object.fromEntries(Object.entries(initial.extra_values as Row ?? {}).map(([key, value]) => ['_extra_' + key, str(value)])), ...Object.fromEntries(Object.entries(initial).filter(([, value]) => typeof value === 'string').map(([key, value]) => [key, key === 'occurred_at' ? localMinute(str(value)) : str(value)])) } : undefined,
    payload: values => {
      const production: Row = { ...initial, ...Object.fromEntries(Object.entries(values).filter(([key, value]) => value !== '' && key !== 'reason' && !key.startsWith('_'))), occurred_at: correctedTime(values.occurred_at, initial?.occurred_at), client_command_id: crypto.randomUUID() }
      for (const key of ['unit_id', 'cycle_id', 'batch_id', 'species_id', 'count', 'weight_kg', 'supplier_name', 'source_reference', 'note']) if (Object.hasOwn(values, key) && values[key] === '') production[key] = null
      const eventType = str(production.event_type)
      if (eventType !== 'STOCK') delete production.species_id
      if (eventType === 'STOCK' && !record) delete production.batch_id
      if (!['STOCK', 'SUPPLEMENT'].includes(eventType)) for (const key of ['batch_id', 'supplier_name', 'source_reference']) delete production[key]
      return record ? { expected_version: Number(record.revision), reason: values.reason, production } : production
    } })
  }

  function correctionAction(record: Row): Action {
    const original = record.payload as Row
    if (record.record_kind === 'ALLOCATION') {
      const rows = original?.allocations, allocation = record.allocation as Row
      if (!str(record.record_id) || !Number.isSafeInteger(record.revision) || Number(record.revision) < 1 || !original || !Array.isArray(rows) || rows.length !== 1 || !allocation || !str(original.issue_line_id) || !str(original.source_binding_revision_id) || !str(original.occurred_at) || !str(rows[0]?.unit_id) || !str(rows[0]?.quantity_kg) || !str(allocation.station_id) || !str(allocation.lot_id) || str(allocation.source_issue_line_id) !== str(original.issue_line_id) || str(allocation.source_binding_revision_id) !== str(original.source_binding_revision_id) || str(allocation.unit_id) !== str(rows[0].unit_id)) throw new Error('分料原记录不完整，请重新读取。')
      const source = { issue_line_id: str(original.issue_line_id), source_binding_revision_id: str(original.source_binding_revision_id), lot_id: str(allocation.lot_id), _source_station: str(allocation.station_id), _source_group: str(allocation.from_group_id), _source_label: [allocation.brand, allocation.feed_name, allocation.lot_number].filter(Boolean).join(' / ') || '原饲料批号（历史名称待核对）' }
      return { title: '提交完整记录更正', path: orgPath(`/records/${record.record_id}/corrections`), allocationCorrection: { original: source, unit_id: str(rows[0].unit_id), quantity_kg: str(rows[0].quantity_kg), record_id: str(record.record_id), revision: Number(record.revision) }, fields: [timeField, noteField, reasonField], initial: { ...source, _material_source: 'original', occurred_at: localMinute(str(original.occurred_at)), note: str(original.note) }, hint: '本次只更正一笔分料；原投喂和退料不会自动更改。', payload: values => ({ expected_version: Number(record.revision), reason: values.reason, allocation: { issue_line_id: values.issue_line_id, source_binding_revision_id: values.source_binding_revision_id, occurred_at: correctedTime(values.occurred_at, original.occurred_at), note: values.note === str(original.note) ? original.note : values.note } }) }
    }
    if (!original || (!original.event_type && !original.document_type)) throw new Error('该记录没有可更正的完整业务内容。')
    if (original.event_type && !['TRANSFER', 'FEED'].includes(str(original.event_type))) return eventAction(original, record)
    if (original.event_type === 'TRANSFER') {
      const source = original.source as Row, destinations = original.destinations as Row[], lines = Array.isArray(record.production_lines) ? record.production_lines as Row[] : []
      if (!source || !Array.isArray(destinations) || !destinations.length) throw new Error('转塘原记录不完整，请先核对原版本。')
      const sourceUnit = str(source.unit_id) || str(lines.find(line => line.direction === 'OUT' && line.cycle_id === source.cycle_id)?.unit_id)
      return {
        title: '提交完整记录更正', path: orgPath(`/records/${record.record_id}/corrections`), production: true, eventType: 'TRANSFER', units: bootstrap?.units ?? [], businessTimezones: bootstrap?.business_timezones ?? {}, templates: bootstrap?.templates ?? [], calculationCorrections: original.calculation_corrections as CalculationCorrection[] ?? [],
        transferCorrection: { original, targets: destinations.map(row => ({ original: row, unit_id: str(row.unit_id) || str(lines.find(line => line.direction === 'IN' && line.cycle_id === row.cycle_id)?.unit_id) })) },
        fields: [{ key: 'unit_id', label: '源塘', required: true, options: unitOptions }, timeField, { key: 'source_count', label: '实际转出数量', type: 'decimal' }, { key: 'source_weight_kg', label: '实际转出重量（公斤）', type: 'decimal' }, { key: 'measurement_basis', label: '数量依据', required: true, options: enumOptions('REPORTED', 'ESTIMATED', 'MEASURED') }, noteField, reasonField],
        initial: { unit_id: sourceUnit, source_cycle_id: str(source.cycle_id), source_count: str(source.count), source_weight_kg: str(source.weight_kg), measurement_basis: str(source.measurement_basis) || 'REPORTED', occurred_at: localMinute(str(original.occurred_at)), note: str(original.note), _template_id: str((original.template_ref as Row | undefined)?.template_id), _template_version: str((original.template_ref as Row | undefined)?.version), ...Object.fromEntries(Object.entries(original.extra_values as Row ?? {}).map(([key, value]) => ['_extra_' + key, str(value)])) },
        payload: values => ({ expected_version: Number(record.revision), reason: values.reason, production: { ...original, occurred_at: correctedTime(values.occurred_at, original.occurred_at), note: values.note } }),
      }
    }
    const fields: Field[] = [timeField, noteField, reasonField]
    const locationUnits = [...new Set((Array.isArray(record.production_lines) ? record.production_lines as Row[] : []).map(line => str(line.unit_id)).filter(Boolean))]
    const sourceUnit = str(original.unit_id) || (original.event_type === 'FEED' && locationUnits.length === 1 ? locationUnits[0] : '')
    const initial: Record<string, string> = { _template_id: str((original.template_ref as Row | undefined)?.template_id), _template_version: str((original.template_ref as Row | undefined)?.version), cycle_id: str(original.cycle_id), unit_id: sourceUnit, ...Object.fromEntries(Object.entries(original.extra_values as Row ?? {}).map(([key, value]) => ['_extra_' + key, str(value)])), occurred_at: localMinute(str(original.occurred_at)), note: str(original.note) }
    const rows = (original.document_type ? original.lines : original.event_type === 'FEED' ? original.feeds : original.destinations) as Row[]
    const keys = original.document_type ? ['lot_id', 'quantity_kg', 'from_warehouse_id', 'to_warehouse_id', 'recipient_group_id', 'recipient_unit_id', 'return_issue_line_id', 'return_issue_revision_id', 'return_allocation_id', 'return_allocation_revision_id'] : original.event_type === 'FEED' ? ['lot_id', 'quantity_kg', 'issue_line_id', 'source_binding_revision_id', 'allocation_id', 'allocation_revision_id'] : ['cycle_id', 'unit_id', 'count', 'weight_kg', 'measurement_basis']
    rows.forEach((row, index) => keys.forEach(key => {
      const field = `${index}_${key}`
      fields.push({ key: field, label: `第${index + 1}行 ${labels[key] ?? key}`, options: key === 'lot_id' ? lotOptions : key.endsWith('warehouse_id') ? warehouseOptions : key === 'recipient_unit_id' || key === 'unit_id' ? unitOptions : key === 'recipient_group_id' ? groupOptions : key === 'measurement_basis' ? enumOptions('REPORTED', 'ESTIMATED', 'MEASURED') : undefined })
      initial[field] = str(row[key])
    }))
    if (original.event_type === 'TRANSFER') for (const key of ['cycle_id', 'count', 'weight_kg', 'measurement_basis']) { fields.push({ key: 'source_' + key, label: '实际转出 ' + (labels[key] ?? key) }); initial['source_' + key] = str((original.source as Row)[key]) }
    return { inventoryOperation: original.document_type as InventoryOperation | undefined, sourceReadAllowed: original.event_type === 'FEED' ? can('production.feed') : can('inventory.read'), businessTimezones: bootstrap?.business_timezones ?? {}, units: bootstrap?.units ?? [], groups: bootstrap?.groups ?? [], materialCorrections: original.event_type === 'FEED' || original.document_type === 'RETURN' ? rows.map((row, index) => ({ index, mode: original.event_type === 'FEED' ? 'FEED' : 'RETURN', original: Object.fromEntries(Object.entries(row).filter(([, value]) => typeof value === 'string').map(([key, value]) => [key, str(value)])) })) : undefined, production: Boolean(original.event_type), eventType: str(original.event_type), templates: bootstrap?.templates ?? [], calculationCorrections: original.calculation_corrections as CalculationCorrection[] ?? [], title: '提交完整记录更正', path: orgPath(`/records/${record.record_id}/corrections`), fields, initial, hint: '已保留原来源绑定和完整业务内容。修改本次明细后生成新版本；原版本仍可追溯。', payload: values => {
      const content: Row = { ...original, occurred_at: correctedTime(values.occurred_at, original.occurred_at), note: values.note }
      const changed = rows.map((row, index) => ({ ...row, ...Object.fromEntries(keys.map(key => [key, values[`${index}_${key}`] || null])) }))
      if (original.document_type) content.lines = changed
      else if (original.event_type === 'FEED') content.feeds = changed
      else { content.destinations = changed; content.source = { ...(original.source as Row), ...Object.fromEntries(['cycle_id', 'count', 'weight_kg', 'measurement_basis'].map(key => [key, values['source_' + key] || null])) } }
      return { expected_version: Number(record.revision), reason: values.reason, [original.document_type ? 'inventory' : 'production']: content }
    } }
  }

  const referenceSnapshots = detail && (detail.record || detail.recordVersion) && Array.isArray((detail.value as Row).calculation_snapshots) ? (detail.value as Row).calculation_snapshots as FormulaCalculation['calculation_snapshots'] : null
  const referenceContext = detail && (detail.record || detail.recordVersion) ? (detail.value as Row).source_context as FormulaCalculation['source_context'] : undefined
  const referenceUncertain = referenceContext && referenceContext.state !== 'KNOWN'
  const referenceNeedsCheck = referenceSnapshots?.some(row => !row || !['CALCULATED', 'CORRECTED'].includes(row.state))

  const visibleTabs = bootstrap ? tabs.filter(([key]) => (!purePhotos || key === 'photos') && (key !== 'pondMaps' || bootstrap.capabilities.pond_maps === true) && (key !== 'photos' || can('photos.read') || can('photos.submit')) && (key !== 'inventory' || ['inventory.read', 'inventory.purchase', 'inventory.transfer', 'inventory.issue', 'inventory.return', 'allocations.create'].some(can)) && (key !== 'formulas' || can('templates.read')) && (key !== 'alerts' || canViewAlertWorkspace) && (key !== 'iot' || can('iot.alerts.read')) && (!['reports', 'labDocuments', 'reportStandards'].includes(key) || qualityViewAllowed(key as QualityView, bootstrap.member.permissions ?? []))) : []
  const navigate = (key: Tab) => { if (workspaceLocked) return; if (key !== tab) setNotice(''); setTab(key); const url = new URL(window.location.href); if (['structure', 'reports', 'labDocuments', 'reportStandards'].includes(key)) { url.searchParams.set('farm-section', key); window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash) } else if (['structure', 'reports', 'labDocuments', 'reportStandards'].includes(url.searchParams.get('farm-section') || '')) { url.searchParams.delete('farm-section'); window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash) } memberContext.current = null; detailAbort.current?.abort(); detailSequence.current += 1; setDetail(null); setAction(null) }
  const tabGroups: Array<[string, Tab[]]> = [['生产', ['overview','structure','production','inventory','reviews']], ['预警', ['alerts','iot']], ['资料与报告', ['reports','labDocuments','reportStandards','photos','pondMaps','tasks']], ['公司设置', ['members','templates','formulas']]]
  return <section className="farm-workspace page-section">{(permissionMode || !bootstrap || !['reports', 'labDocuments', 'reportStandards'].includes(tab)) && <header className="page-title">{!permissionMode && <div><h1>{tab === 'overview' ? '生产管理' : tabs.find(([key]) => key === tab)?.[1] ?? '生产管理'}</h1></div>}<button className="secondary" disabled={busy || workspaceLocked} onClick={() => { if (workspaceLocked) return; setError(''); if (!company) void loadCompanies(); else setRefresh(previous => previous + 1) }}>刷新工作台</button></header>}
    {local && <div className="farm-local"><div className="farm-local-copy"><strong>隔离本地演练</strong><span>仅连接本机服务</span>{sessionName && <span className="farm-local-session">当前：{sessionName}</span>}</div><div className="farm-local-actions"><label>测试身份<select value={profile} disabled={busy || workspaceLocked} onChange={event => setProfile(event.target.value as typeof profile)}><option value="admin">公司管理员</option><option value="reviewer">公司复核负责人</option><option value="farmer">普通成员</option></select></label><button className="secondary" disabled={busy || workspaceLocked} onClick={() => { if (!workspaceLocked) void loadCompanies(profile) }}>切换身份</button></div></div>}
    <div className="farm-company"><label>当前公司<select value={pendingCompany || company} disabled={busy || workspaceLocked || !organizations.length} onChange={event => { void switchCompany(event.target.value) }}><option value="">请选择公司</option>{organizations.map(organization => <option value={organization.organization_id} key={organization.organization_id}>{organization.name}</option>)}</select></label>{bootstrap && <p>{bootstrap.member.is_company_permission_owner ? '可管理本公司' : terms[bootstrap.member.role_code] ?? bootstrap.member.role_code}{bootstrap.member.is_reviewer ? ' · 复核负责人' : ''}</p>}</div>
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status" className="farm-notice">{notice}</p>}{busy && <p role="status">正在切换身份或公司…</p>}{!busy && !error && !company && <p className="farm-empty-selection">{organizations.length ? '请先选择公司。' : local ? '使用本地测试身份登录后选择公司。' : '当前没有可选公司；请由公司管理员确认成员关系和资源范围。'}</p>}
    {!local && !permissionMode && <FarmSharedTemplates client={client} />}
    {bootstrap && <>{!permissionMode && <><label className="farm-section-switch">当前功能<select aria-label="生产管理功能" value={tab} disabled={workspaceLocked} onChange={event => { const key = event.target.value as Tab; if (visibleTabs.some(([value]) => value === key)) navigate(key) }}>{tabGroups.map(([label, keys]) => { const items = visibleTabs.filter(([key]) => keys.includes(key)); return items.length ? <optgroup key={label} label={label}>{items.map(([key, name]) => <option key={key} value={key}>{name}</option>)}</optgroup> : null })}</select></label><nav className="farm-tabs" aria-label="生产管理分区">{visibleTabs.map(([key, label]) => <button key={key} disabled={workspaceLocked} aria-current={tab === key ? 'page' : undefined} className={tab === key ? 'active' : ''} onClick={() => navigate(key)}>{label}</button>)}</nav></>}
    {(['reports', 'labDocuments', 'reportStandards'] as string[]).includes(tab) && <QualityReportWorkspace key={company + ':' + bootstrap.member.user_id + ':' + refresh} client={client} company={company} userId={bootstrap.member.user_id} permissions={bootstrap.member.permissions ?? []} view={tab as QualityView} onPendingChange={setQualityPending} onSource={(path, label) => { const record = path.startsWith('/records/'), photo = path.startsWith('/photos/'); void readDetail(record ? '报告引用记录' : label, path, photo ? path + '/assignment-history' : undefined, record ? 'recordVersion' : photo ? 'photo' : undefined) }} />}
    {tab === 'alerts' && canViewAlertWorkspace && <AlertRuleWorkspace key={company + '-alerts-' + JSON.stringify([bootstrap.member.permissions, bootstrap.units.map(unit => unit.unit_id), bootstrap.stations.map(station => station.station_id)])} client={client} company={company} stations={bootstrap.stations} units={bootstrap.units} species={bootstrap.species} permissions={bootstrap.member.permissions ?? []} local={local} onDevices={() => { if (!workspaceLocked) setTab('iot') }} onPendingChange={setAlertPending} />}
    {tab === 'pondMaps' && bootstrap.capabilities.pond_maps === true && <FarmPondMaps key={company + '-pond-maps'} client={client} company={company} userId={bootstrap.member.user_id} onPendingChange={setMapPending} onSaved={() => setRefresh(value => value + 1)} onOpenUnit={id => { void readDetail('单元档案与当前生产', `/units/${encodeURIComponent(id)}/workspace`) }} />}
    {tab === 'overview' && <><div className="farm-overview"><div className="farm-overview-counts" aria-label="可查看范围"><div><span>基地</span><strong>{can('structure.station.read') || bootstrap.stations.length ? bootstrap.stations.length : '—'}</strong></div><div><span>管理组</span><strong>{can('structure.group.read') || bootstrap.groups.length ? bootstrap.groups.length : '—'}</strong></div><div><span>生产单元</span><strong>{bootstrap.units.length}</strong></div></div><details className="farm-overview-basis"><summary>统计口径</summary><p>仅统计授权范围和新系统记录；混养存量按整塘统计。</p></details><div className="farm-actions"><button className="primary" disabled={!['stock', 'supplement', 'mortality', 'harvest', 'close_cycle', 'observation'].some(action => can('production.' + action))} onClick={() => { setTab('production'); showAction(eventAction()) }}>记一笔生产作业</button><button className="secondary" onClick={() => setTab('reviews')}>查看复核与差异</button>{can('photos.read') && <button className="secondary" onClick={() => setTab('photos')}>查看未归档照片</button>}</div></div>{can('production.read') && collection('最近作业', '/production/events', ['event_type', 'occurred_at', 'unit_id', 'effect_status', 'review_status'], recordDetail)}<details className="farm-optional farm-overview-config"><summary>设置小程序首页指标</summary><FarmOverviewSettings key={company + '-overview-settings'} client={client} company={company} canConfigure={can('overview.configure')} /></details></>}
    {tab === 'members' && !isCompanyAdmin && can('members.read') && can('members.responsibility_manage') && <FarmResponsibilities key={company + '-responsibilities'} client={client} company={company} userId={bootstrap.member.user_id} allowed onPendingChange={setMemberPending} />}{tab === 'members' && !isCompanyAdmin && <p className="boundary-note">公司申请、成员范围、负责人和公开申请设置由本公司最高负责人维护。当前账号可在其他分区访问获授权的生产资料。</p>}{tab === 'members' && isCompanyAdmin && <>{!local && can('members.update') && <button className="primary" disabled={busy} onClick={() => { void addIamMember() }}>纳入现有后台员工</button>}<details className="member-request-history"><summary>本公司申请记录</summary>{collection('加入申请', '/join-requests', ['applicant_name', 'contact_phone', 'request_id', 'status', 'note', 'join_created_at'], isCompanyAdmin ? row => { if(row.status==='PENDING')setJoinConfiguration({...row,organization_id:company,organization_name:bootstrap.organization.name});else setDetail({title:'申请处理记录',value:{申请人:joinApplicantName(row.applicant_name),申请时间:joinRequestTime(str(row.created_at)),处理结果:row.status==='APPROVED'?'已通过':row.status==='REJECTED'?'未通过':'已撤回',申请说明:str(row.note)||'未填写',处理说明:str(row.decision_note)||'未填写',申请编号:str(row.request_id)}}) } : undefined)}</details><CompanyMemberDirectory key={company+':'+bootstrap.member.user_id} client={client} actorId={bootstrap.member.user_id} company={company} stations={bootstrap.stations} units={bootstrap.units} refresh={refresh} onSelect={row => { void openMember(str(row.membership_id)) }} /></>}{tab === 'members' && <details className="member-company-settings"><summary>公司申请设置与复核分工</summary><FarmCompanySettings userId={bootstrap.member.user_id} key={company + '-settings'} client={client} company={company} canManageReviewers={isCompanyAdmin && can('members.reviewer_manage')} canManageDirectory={isCompanyAdmin && can('company.directory.update')} directoryVersion={refresh} onPendingChange={setCompanySettingsPending} onSaved={() => setRefresh(value => value + 1)} /></details>}
    {tab === 'structure' && <><FarmUnitRegistry key={company+':'+bootstrap.member.user_id+':'+registryEpoch} client={client} company={company} permissions={bootstrap.member.permissions ?? []} initialStationId={str(bootstrap.stations.find(row=>row.station_id===new URLSearchParams(window.location.search).get('station_id'))?.station_id)} onCreateGroup={createRegistryGroup} createdGroup={registryCreatedGroup} onGroupReadDenied={()=>{setBootstrap(null);setRegistryCreatedGroup(null);setNotice('管理组已创建，当前选项读取权限已失效。')}} timezones={bootstrap.business_timezones} onPendingChange={onUnitRegistryPending} onSaved={() => { setNotice('塘档案已保存，正在更新资料…'); setBootstrap(null); setRefresh(value => value + 1) }} /><details><summary>管理组与采样位置</summary><div className="farm-structure"><aside>{bootstrap.stations.map(station => <section key={str(station.station_id)}><strong className="farm-base-label">{str(station.name)}</strong>{can('structure.station.configure') && <button className="secondary" onClick={() => { void readDetail('基地业务时区', `/stations/${station.station_id}/settings`, undefined, 'stationSettings') }}>业务时区设置</button>}{bootstrap.groups.filter(group => group.station_id === station.station_id).map(group => <div key={str(group.group_id)}><strong>{str(group.name)}</strong>{isManager && button('编辑管理组', `/groups/${group.group_id}`, [{ key: 'name', label: '管理组名称', required: true, initial: str(group.name) }, { key: 'status', label: '档案状态', required: true, initial: str(group.status ?? 'ACTIVE'), options: enumOptions('ACTIVE', 'INACTIVE') }], values => ({ ...values, expected_version: Number(group.version) }), 'PATCH')}<ul>{bootstrap.units.filter(unit => unit.group_id === group.group_id).map(unit => <li key={str(unit.unit_id)}><button className="text-button" onClick={() => { void readDetail('单元档案与当前生产', `/units/${unit.unit_id}/workspace`) }}>{str(unit.name)}</button>{can('structure.unit.move_group') && <button className="secondary" onClick={() => { detailAbort.current?.abort(); detailSequence.current += 1; setAction(null); setDetail({ title: '调整所属管理组', value: unit, groupMove: unit }) }}>调整管理组</button>}<button className="text-button" onClick={() => { void readDetail('所属管理组历史', `/units/${unit.unit_id}/group-moves`) }}>换组历史</button></li>)}</ul></div>)}</section>)}</aside><section><div className="farm-actions">{isManager && <>{button('新增管理组', '/groups', [{ key: 'station_id', label: '基地', required: true, options: stationOptions }, { key: 'name', label: '管理组名称', required: true }])}{button('新增生产单元', '/units', [{ key: 'group_id', label: '管理组', required: true, options: groupOptions }, { key: 'name', label: '单元名称', required: true }, { key: 'code', label: '单元编号（基地内唯一）' }, { key: 'unit_type', label: '单元类型', required: true, options: [{ value: 'COOP', label: '鸡舍' }, { value: 'FIELD', label: '地块' }, { value: 'OTHER', label: '其他' }] }, { key: 'area_value', label: '面积' }, { key: 'area_unit', label: '面积单位' }])}</>}</div><div className="farm-actions">{can('structure.group.create') && button('预览批量新增管理组', '/structure/preview', [{ key: 'station_id', label: '所属基地', required: true, options: stationOptions }, { key: 'names', label: '各管理组名称（每行一个）', required: true, type: 'textarea' }], values => ({ groups: values.names.split('\n').map(name => name.trim()).filter(Boolean).map(name => ({ group_id: crypto.randomUUID(), station_id: values.station_id, name })), units: [] }))}{can('structure.unit.create') && button('预览批量新增生产单元', '/structure/preview', [{ key: 'group_id', label: '所属管理组', required: true, options: groupOptions }, { key: 'unit_type', label: '单元类型', required: true, options: [{ value: 'COOP', label: '鸡舍' }, { value: 'FIELD', label: '地块' }] }, { key: 'names', label: '各单元名称（每行一个）', required: true, type: 'textarea' }], values => ({ groups: [], units: values.names.split('\n').map(name => name.trim()).filter(Boolean).map(name => ({ unit_id: crypto.randomUUID(), group_id: values.group_id, unit_type: values.unit_type, name })) }))}</div>{bootstrap.units.map(unit => <div className="farm-resource-row" key={str(unit.unit_id)}><strong>{[names.get(str(unit.station_id)), names.get(str(unit.group_id)), str(unit.name)].filter(Boolean).join(' / ')}</strong><button className="secondary" onClick={() => { void readDetail('单元测点绑定历史', `/units/${unit.unit_id}/point-bindings`) }}>测点绑定</button><button className="secondary" onClick={() => { void readDetail('单元地理范围版本', `/units/${unit.unit_id}/geometry-versions`) }}>地理范围</button>{isManager && <>{unit.unit_type !== 'POND' && button('编辑单元档案', `/units/${unit.unit_id}`, [{ key: 'name', label: '单元名称', required: true, initial: str(unit.name) }, { key: 'status', label: '档案状态', required: true, initial: str(unit.status ?? 'ACTIVE'), options: enumOptions('ACTIVE', 'INACTIVE') }], values => ({ ...values, expected_version: Number(unit.version) }), 'PATCH')}{button('关联测点', `/units/${unit.unit_id}/point-bindings`, [{ key: 'point_id', label: '同基地测点编号', required: true }, { key: 'valid_from', label: '生效时间', required: true, type: 'datetime-local' }], values => ({ ...values, valid_from: iso(values.valid_from) }))}{button('新增地理范围版本', `/units/${unit.unit_id}/geometry-versions`, [{ key: 'expected_version', label: '新位置版本（已有版本加1）', required: true, initial: '1' }, { key: 'coordinate_system', label: '坐标系', required: true, options: [{ value: 'WGS84', label: 'WGS84' }, { value: 'GCJ02', label: 'GCJ02' }] }, { key: 'polygon', label: '已核实的边界（每行：经度,纬度，首尾闭合）', required: true, type: 'textarea' }, { key: 'source', label: '资料来源', required: true }, { key: 'accuracy_m', label: '精度（米）' }, { key: 'valid_from', label: '生效时间', required: true, type: 'datetime-local' }], values => ({ ...Object.fromEntries(Object.entries(values).filter(([key, value]) => value && key !== 'polygon')), expected_version: Number(values.expected_version), valid_from: iso(values.valid_from), polygon: values.polygon.split('\n').filter(line => line.trim()).map(line => line.split(/[,，]/).map(value => Number(value.trim()))) }))}</>}</div>)}</section></div></details></>}
    {tab === 'production' && <><div className="farm-actions"><button className="primary" disabled={!['stock', 'supplement', 'mortality', 'harvest', 'close_cycle', 'observation'].some(action => can('production.' + action))} onClick={() => showAction(eventAction())}>记录生产作业</button>{button('记录分塘／转塘', '/production/events', [{ key: 'unit_id', label: '源塘', required: true, options: (bootstrap?.units ?? []).map(unit => ({ value: str(unit.unit_id), label: (str(unit.station_name) || names.get(str(unit.station_id)) || '基地未命名') + ' / ' + (str(unit.name) || (unit.code ? str(unit.code) + '号塘' : '塘名未填写')) })) }, timeField, { key: 'source_count', label: '实际转出数量', type: 'decimal' }, { key: 'source_weight_kg', label: '实际转出重量（公斤）', type: 'decimal' }, { key: 'measurement_basis', label: '数量依据', required: true, initial: 'REPORTED', options: enumOptions('REPORTED', 'ESTIMATED', 'MEASURED') }, noteField], values => ({ event_type: 'TRANSFER', occurred_at: iso(values.occurred_at), source: { cycle_id: values.source_cycle_id, count: values.source_count, measurement_basis: values.measurement_basis }, destinations: [], note: values.note }))}{button('记录实际投喂', '/production/events', [timeField, { key: 'unit_id', label: '生产单元', required: true, options: unitOptions }, { key: 'issue_line_id', label: '原领料行编号', required: true }, { key: 'source_binding_revision_id', label: '原领料版本编号', required: true }, { key: 'allocation_id', label: '组分料记录编号（直接领料留空）' }, { key: 'allocation_revision_id', label: '组分料版本编号' }, { key: 'lot_id', label: '饲料批号', required: true, options: lotOptions }, { key: 'quantity_kg', label: '实际投喂（公斤）', required: true }, noteField], values => ({ event_type: 'FEED', occurred_at: iso(values.occurred_at), unit_id: values.unit_id, note: values.note, feeds: [{ ...Object.fromEntries(Object.entries(values).filter(([key, value]) => ['issue_line_id', 'source_binding_revision_id', 'allocation_id', 'allocation_revision_id', 'lot_id', 'quantity_kg'].includes(key) && value)) }] }))}</div>{can('production.read') && <>{collection('批次追溯', '/batches', ['batch_code', 'status', 'species_id'], row => { void readDetail('批次来源、去向与结束依据', `/batches/${row.batch_id}`, undefined, 'batchTrace') })}{collection('逐次作业', '/production/events', ['event_type', 'occurred_at', 'unit_id', 'effect_status', 'review_status'], recordDetail)}<section className="farm-section">{bootstrap.units.map(unit => <div className="farm-resource-row" key={str(unit.unit_id)}><strong>{[names.get(str(unit.station_id)), names.get(str(unit.group_id)), str(unit.name)].filter(Boolean).join(' / ')}</strong><button className="secondary" onClick={() => { void readDetail('逐次作业日汇总', `/units/${unit.unit_id}/daily-totals`) }}>日汇总</button><button className="secondary" onClick={() => { void readDetail('历轮生产与关闭依据', `/units/${unit.unit_id}/cycles`) }}>塘期与结束状态</button></div>)}</section></>}</>}
    {tab === 'inventory' && <><div className="farm-actions">{['inventory.purchase', 'inventory.issue', 'inventory.return', 'inventory.transfer'].some(can) && button('记录仓库单据', '/inventory/documents', [{ key: 'document_type', label: '单据类型', required: true, options: enumOptions('PURCHASE', 'TRANSFER', 'ISSUE', 'RETURN').filter(option => can('inventory.' + option.value.toLowerCase())) }, timeField, { key: 'lot_id', label: '批号', required: true, options: lotOptions }, { key: 'quantity_kg', label: '公斤', required: true }, { key: 'from_warehouse_id', label: '发出仓库', options: warehouseOptions }, { key: 'to_warehouse_id', label: '接收仓库', options: warehouseOptions }, { key: 'recipient_group_id', label: '领用组（与塘二选一）', options: groupOptions }, { key: 'recipient_unit_id', label: '领用塘', options: unitOptions }, { key: 'return_issue_line_id', label: '退料原领料行编号' }, { key: 'return_issue_revision_id', label: '退料原领料版本编号' }, { key: 'return_allocation_id', label: '退料原组分料编号' }, { key: 'return_allocation_revision_id', label: '退料原组分料版本编号' }, noteField], values => ({ document_type: values.document_type, occurred_at: iso(values.occurred_at), note: values.note, lines: [Object.fromEntries(Object.entries(values).filter(([key, value]) => value && (['lot_id', 'quantity_kg'].includes(key) || key === 'from_warehouse_id' && ['TRANSFER', 'ISSUE'].includes(values.document_type) || key === 'to_warehouse_id' && ['PURCHASE', 'TRANSFER', 'RETURN'].includes(values.document_type) || key.startsWith('recipient_') && values.document_type === 'ISSUE' || key.startsWith('return_') && values.document_type === 'RETURN')))] }))}{button('记录组向各塘分料', '/material-allocations', [timeField, { key: 'issue_line_id', label: '组原领料行编号', required: true }, { key: 'source_binding_revision_id', label: '原领料交接版本编号', required: true }, { key: 'allocations', label: '实际分配（每行：单元编号,公斤）', required: true, type: 'textarea' }, noteField], values => ({ issue_line_id: values.issue_line_id, source_binding_revision_id: values.source_binding_revision_id, occurred_at: iso(values.occurred_at), note: values.note, allocations: values.allocations.split('\n').filter(line => line.trim()).map(line => { const [unit_id, quantity_kg] = line.split(/[,，]/).map(part => part.trim()); return { unit_id, quantity_kg } }) }))}<>{button('新建仓库', '/warehouses', [{ key: 'name', label: '仓库名称', required: true }, { key: 'warehouse_type', label: '仓库类型', required: true, options: [{ value: 'COMPANY', label: '公司仓' }, { value: 'BASE', label: '基地仓' }] }, { key: 'station_id', label: '所属基地（基地仓必填）', options: stationOptions }])}{button('新增饲料产品', '/feed-products', [{ key: 'brand', label: '品牌', required: true }, { key: 'name', label: '产品名称', required: true }, { key: 'specification', label: '规格' }])}{button('新增批号', '/feed-lots', [{ key: 'product_id', label: '产品', required: true, options: options(bootstrap.feed_products, 'product_id') }, { key: 'lot_number', label: '批号', required: true }, { key: 'supplier_name', label: '供应商' }, { key: 'manufactured_on', label: '生产日期', type: 'date' }, { key: 'expires_on', label: '有效期', type: 'date' }])}</></div>{can('inventory.read') && <><details className="farm-optional"><summary>仓库与饲料档案</summary><h3>仓库档案</h3>{bootstrap.warehouses.map(row => catalogRow('warehouses', row))}<h3>饲料产品档案</h3>{bootstrap.feed_products.map(row => catalogRow('feed-products', row))}</details><nav className="farm-tabs" aria-label="仓库资料分类">{([['balances', '库存余额'], ['documents', '仓库单据'], ['issues', '领料来源'], ['allocations', '组分料'], ['destinations', '领用去向']] as const).map(([key, label]) => <button key={key} type="button" id={company + '-inventory-tab-' + key} aria-controls={company + '-inventory-view-' + key} disabled={workspaceLocked} aria-current={inventoryView === key ? 'page' : undefined} className={inventoryView === key ? 'active' : ''} onClick={() => { if (!workspaceLocked) setInventoryView(key) }}>{label}</button>)}</nav><div id={company + '-inventory-view-balances'} aria-labelledby={company + '-inventory-tab-balances'} hidden={inventoryView !== 'balances'}>{collection('仓库账面余额', '/inventory/balances', ['warehouse_id', 'lot_id', 'quantity_kg'], row => setDetail({ title: '仓库余额及差异', value: row }))}</div><div id={company + '-inventory-view-documents'} aria-labelledby={company + '-inventory-tab-documents'} hidden={inventoryView !== 'documents'}>{collection('仓库单据', '/inventory/documents', ['document_type', 'occurred_at', 'effect_status', 'review_status'], recordDetail)}</div><div id={company + '-inventory-view-issues'} aria-labelledby={company + '-inventory-tab-issues'} hidden={inventoryView !== 'issues'}>{collection('领料来源', '/material-issues', ['recipient_group_id', 'recipient_unit_id', 'lot_id', 'quantity_kg'], row => setDetail({ title: '原领料与交接版本', value: row }))}</div><div id={company + '-inventory-view-allocations'} aria-labelledby={company + '-inventory-tab-allocations'} hidden={inventoryView !== 'allocations'}>{collection('组分料记录', '/material-allocations', ['to_unit_id', 'lot_id', 'quantity_kg'], row => { void readDetail('分料记录版本', `/records/${row.allocation_id}`, `/records/${row.allocation_id}/revisions`, 'record') })}</div><div id={company + '-inventory-view-destinations'} aria-labelledby={company + '-inventory-tab-destinations'} hidden={inventoryView !== 'destinations'}>{collection('领用去向', '/material-destination-summary', ['destination_name', 'issued_kg', 'used_kg', 'returned_kg', 'unused_kg', 'unallocated_kg'], row => setDetail({ title: '领用来源与投喂、退料去向', value: row }))}</div></>}</>}
    {tab === 'photos' && <><FarmPhotoRegistration key={company + ':' + bootstrap.member.user_id + '-photo-registration'} client={client} company={company} userId={bootstrap.member.user_id} allowed={can('photos.submit')} onPendingChange={setPhotoPending} onSaved={() => { setNotice('照片已登记。'); setRefresh(value => value + 1) }} />{can('photos.read') && <><label>归档状态<select aria-label="归档状态" value={photoFilter} onChange={event => setPhotoFilter(event.target.value)}><option value="">全部</option><option value="ASSIGNED">已归档</option><option value="UNASSIGNED">未归档</option><option value="RETRACTED">已撤销</option></select></label><label>基地拍摄日<input aria-label="基地拍摄日" type="date" value={photoDate === 'UNKNOWN' ? '' : photoDate} disabled={photoDate === 'UNKNOWN'} onChange={event => setPhotoDate(event.target.value)} /></label><label><input type="checkbox" checked={photoDate === 'UNKNOWN'} onChange={event => setPhotoDate(event.target.checked ? 'UNKNOWN' : '')} />仅未知拍摄日期</label>{collection('照片', '/photos' + (photoQuery.size ? '?' + photoQuery : ''), ['assignment_state', 'category_code', 'capture_local_date', 'time_zone', 'unit_name', 'cycle_date_state', 'current_version'], row => { void readDetail('照片内容与归属', `/photos/${row.photo_id}`, `/photos/${row.photo_id}/assignment-history`, 'photo') })}</>}</>}
    {tab === 'reviews' && <><p className="boundary-note">复核不再次入账。“需更正”保留已生效事实，由提交人或负责人另作更正／撤销。本人提交免复核。</p>{canReview ? collection('待事后复核', '/review-queue', ['record_kind', 'occurred_at', 'revision', 'effect_status', 'review_status'], recordDetail) : <p>当前账号未被指定为本公司复核负责人；下方可查看本人有权限的账实差异。</p>}{collection('账实差异', '/discrepancies', ['reason_code', 'record_id', 'status', 'created_at'], row => { if (row.record_id) recordDetail(row); else setDetail({ title: '账实差异', value: row }) })}</>}
    {tab === 'templates' && <>{collection('物种目录', '/species', ['name', 'category', 'quantity_unit', 'status'], row => setDetail({ title: '物种档案', value: row }), isManager && button('新增公司物种', '/species', [{ key: 'name', label: '名称', required: true }, { key: 'code', label: '编号', required: true }, { key: 'category', label: '类别', required: true, options: [{ value: 'AQUACULTURE', label: '水产' }, { value: 'POULTRY', label: '禽类' }, { value: 'LIVESTOCK', label: '畜牧' }, { value: 'CROP', label: '种植' }] }, { key: 'quantity_unit', label: '数量单位', required: true }]))}{collection('物种字段模板', '/templates', ['name', 'species_id', 'current_version', 'status'], row => { setDetail({ title: '模板档案', value: row, template: row }) }, isManager && button('新建公司模板', '/templates', [{ key: 'name', label: '模板名称', required: true }, { key: 'category', label: '生产类别', required: true, options: [{ value: 'AQUACULTURE', label: '水产' }, { value: 'POULTRY', label: '禽类' }, { value: 'LIVESTOCK', label: '畜牧' }, { value: 'CROP', label: '种植' }] }, { key: 'species_id', label: '物种', options: options(bootstrap.species, 'species_id') }]))}</>}
    {tab === 'iot' && <><FarmCollectionEquipment key={company + '-equipment'} client={client} company={company} userId={bootstrap.member.user_id} permissions={bootstrap.member.permissions ?? []} enabled={bootstrap.capabilities.collection === true} /><FarmWaterMonitor key={company + '-water-monitor'} client={client} company={company} units={bootstrap.units} stations={bootstrap.stations} allowed={can('iot.alerts.read')} /></>}
    {tab === 'formulas' && <FormulaWorkspace key={company + '-formulas'} client={client} company={company} templates={bootstrap.templates ?? []} units={bootstrap.units} permissions={bootstrap.member.permissions ?? []} onTemplates={() => setTab('templates')} onSaved={() => setRefresh(value => value + 1)} />}
    {tab === 'tasks' && <><FarmFiles key={company + '-documents'} client={client} company={company} purpose="DOCUMENT" disabled={!can('documents.create') && !can('counting.create')} onUploaded={file => setUploadedFiles(previous => previous.some(item => item.asset_id === file.asset_id) ? previous : [...previous, file])} />{uploadedFiles.length > 0 && <section className="farm-section">{uploadedFiles.map((file, index) => <div className="farm-resource-row" key={file.asset_id}><strong>{index + 1}. {file.name}</strong><button className="secondary" disabled={index === 0} onClick={() => setUploadedFiles(previous => { const next = [...previous]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; return next })}>上移</button><button className="secondary" disabled={index === uploadedFiles.length - 1} onClick={() => setUploadedFiles(previous => { const next = [...previous]; [next[index], next[index + 1]] = [next[index + 1], next[index]]; return next })}>下移</button><button className="text-button" onClick={() => setUploadedFiles(previous => previous.filter(item => item.asset_id !== file.asset_id))}>移出本次整理</button></div>)}</section>}<section className="farm-section"><div className="farm-actions"><button className="secondary" disabled={!can('documents.create')} onClick={() => showAction({ title: '创建PDF整理任务', path: orgPath('/document-jobs'), job: true, fields: [{ key: 'name', label: '结果文件名', required: true }], payload: values => ({ name: values.name, asset_ids: uploadedFiles.map(file => file.asset_id) }), hint: '按当前文件排列顺序合并。'  })}>创建PDF整理任务</button><button className="secondary" disabled={!bootstrap.capabilities.counting || !can('counting.create')} onClick={() => showAction({ title: '创建AI点数任务', path: orgPath('/counting-jobs'), job: true, fields: [{ key: 'asset_id', label: '已校验图片编号', required: true, options: uploadedFiles.filter(file => file.content_type.startsWith('image/')).map(file => ({ value: file.asset_id, label: file.name })) }] })}>创建AI点数任务</button></div>{!bootstrap.capabilities.counting && <p role="status">推理服务未接入，AI点数当前不可用。</p>}</section>{collection('PDF整理任务', '/document-jobs', ['name', 'state', 'created_at', 'error_code'], row => { void readDetail('PDF任务进度与结果', `/document-jobs/${row.job_id}`, undefined, 'job') })}{collection('点数任务', '/counting-jobs', ['state', 'created_at', 'result', 'error_code'], row => { void readDetail('点数任务结果', `/counting-jobs/${row.job_id}`, undefined, 'job') })}</>}
    </>}
    {templateEditor && bootstrap && <FarmTemplateEditor key={company + ':' + templateEditor.template_id} client={client} company={company} template={templateEditor} userId={bootstrap.member.user_id} canRead={can('templates.read')} canPublish={can('templates.publish')} canConfigureFormulas={can('formulas.configure')} onPendingChange={setTemplatePending} onClose={() => setTemplateEditor(null)} onSaved={() => { setTemplateEditor(null); setNotice('模板新版本已保存。'); setRefresh(value => value + 1) }} />}
    {scopeMember && <FarmScopeEditor key={company + ':' + scopeMember.membership_id} client={client} company={company} member={scopeMember} onPendingChange={setScopePending} onClose={() => { const id = str(scopeMember.membership_id); setScopeMember(null); void openMember(id) }} onSaved={() => { const id = str(scopeMember.membership_id); setScopeMember(null); setNotice('成员资源范围已保存。'); setRefresh(value => value + 1); void openMember(id) }} />}
    {bootstrap && !action && !permissionMode && bootstrap.organization.organization_id === company && bootstrap.member.user_id && <FarmOperationRecovery key={company + ':' + bootstrap.member.user_id} scope={{ company, actorId: bootstrap.member.user_id, local }} client={client} names={names} onSaved={saved} onBusyChange={setOperationRecoveryBusy} />}
    {action && <ActionForm key={/\/photos\/[^/]+\/corrections$/.test(action.path) ? company + ':' + bootstrap?.member.user_id + ':' + action.path : undefined} liveUnits={bootstrap?.units} inventoryWarehouses={bootstrap?.warehouses ?? []} inventoryChoices={{ lot_id: lotOptions, from_warehouse_id: warehouseOptions, to_warehouse_id: warehouseOptions, recipient_group_id: groupOptions, recipient_unit_id: unitOptions }} permissions={bootstrap?.member.permissions ?? []} actorId={bootstrap?.member.user_id} action={action} client={client} names={names} onPendingChange={setActionPending} onClose={() => setAction(null)} onSaved={saved} />}
    {joinConfiguration&&<JoinApprovalEditor client={client} request={joinConfiguration} onPendingChange={setMemberPending} onClose={()=>setJoinConfiguration(null)} onSaved={result=>{setJoinConfiguration(null);setRefresh(value=>value+1);setNotice(result?.status==='APPROVED'?'成员已开通，工作配置已保存。':'申请已处理。');window.dispatchEvent(new Event('huahai-join-requests-changed'))}}/>}{memberConfiguration && <JoinApprovalEditor client={client} existingMember={memberConfiguration} request={{...memberConfiguration,organization_id:company,organization_name:bootstrap?.organization.name}} onPendingChange={setMemberPending} onClose={()=>setMemberConfiguration(null)} onSaved={()=>{const id=String(memberConfiguration.membership_id);setMemberConfiguration(null);setRefresh(value=>value+1);setNotice('成员配置已保存。');void openMember(id)}}/>}{detail && <AssetDialog title={detail.title} closeDisabled={reviewPending || memberPending || permissionPending || groupMovePending} onClose={() => { if (reviewPending || memberPending || permissionPending || groupMovePending) return; memberContext.current = null; detailAbort.current?.abort(); detailSequence.current += 1; setDetail(null) }}>{detail.mediaUrl && (detail.mediaType === 'application/pdf' ? <a href={detail.mediaUrl} target="_blank" rel="noreferrer">下载／打开整理后的PDF</a> : <img className="farm-photo-preview" src={detail.mediaUrl} alt="当前授权照片原件" />)}<>{detail.groupMove && <p>当前管理组：{names.get(str(detail.groupMove.group_id)) || '未提供'}</p>}{detail.groupMove && <FarmUnitGroupMove key={company + ':' + str(detail.groupMove.unit_id)} client={client} company={company} unit={{ unit_id: str(detail.groupMove.unit_id), station_id: str(detail.groupMove.station_id), group_id: str(detail.groupMove.group_id), name: str(detail.groupMove.name), version: Number(detail.groupMove.version) }} groups={bootstrap?.groups.map(group => ({ group_id: str(group.group_id), station_id: str(group.station_id), name: str(group.name), status: str(group.status) })) ?? []} allowed={can('structure.unit.move_group')} onPendingChange={setGroupMovePending} onMoved={() => { setDetail(null); setRefresh(value => value + 1) }} onRefresh={() => { setDetail(null); setRefresh(value => value + 1) }} />}{detail.photo && <section aria-label="照片拍摄日期依据">{photoCycleNotice(detail.photo) && <p className="form-error" role="status">{photoCycleNotice(detail.photo)}</p>}<div className="farm-source-summary"><span>拍摄日期</span><strong>{photoDay(detail.photo)}</strong><span>时区</span><span>{photoZone(detail.photo)}</span></div></section>}{detail.batchTrace ? <BatchTraceDetail value={detail.value} names={names} timezones={bootstrap?.business_timezones} /> : detail.record || detail.recordVersion ? <><RecordSummary value={detail.value as Row} names={names} />{referenceSnapshots && <details className="farm-optional"><summary>参考计算与来源依据{referenceUncertain && <> · <span>来源未完整确认</span></>}{referenceNeedsCheck && <> · <span>含待核对参考项</span></>}</summary><CalculationResults result={{ source_intakes: ((detail.value as Row).source_intakes ?? []) as FormulaCalculation['source_intakes'], source_context: (detail.value as Row).source_context as FormulaCalculation['source_context'], calculation_snapshots: referenceSnapshots, reference_only: true }} /></details>}</> : detail.dailyTotalsPath ? <FarmDailyTotals key={detail.dailyTotalsPath.split('?')[0]} value={detail.value as FarmPage<Row>} cursor={new URLSearchParams(detail.dailyTotalsPath.split('?')[1]).get('cursor') ?? undefined} error={error} format={(value, field) => factText(value, field, names)} renderRaw={value => <Facts value={value} names={names} />} onPage={cursor => { const [path, search] = detail.dailyTotalsPath!.split('?'); const query = new URLSearchParams(search); if (cursor) query.set('cursor', cursor); else query.delete('cursor'); return readDetail(detail.title, path + (query.size ? '?' + query : ''), undefined, undefined, detail.dailyTotalsAccess) }} /> : detail.groupMove ? null : detail.preview ? <StructurePreview value={detail.preview} names={names} groups={bootstrap?.groups ?? []} renderDetails={value => <Facts value={value} names={names} />} /> : detail.job ? <section aria-label="任务主要信息"><Facts value={Object.fromEntries(Object.entries(detail.value as Row).filter(([key, value]) => !jobTechnicalKeys.includes(key) && (key !== 'error_code' || str(value).trim() !== '')))} names={names} /></section> : <Facts value={detail.photo ? Object.fromEntries(photoMainKeys.map(key => [key, (detail.value as Row)[key]])) : detail.member ? { ...(detail.value as Row), status: memberStatusText(detail.member.status) } : detail.value} names={names} />}{detail.record || detail.photo ? <details className="farm-audit"><summary>{detail.photo ? '完整照片资料与版本历史' : '完整审计信息与版本历史'}</summary><Facts value={detail.photo ? Object.fromEntries(Object.entries(detail.value as Row).filter(([key]) => !photoMainKeys.includes(key))) : detail.value} names={names} />{detail.history !== undefined && <Facts value={detail.history} names={names} />}</details> : detail.job ? <details className="farm-audit"><summary>任务编号与原始资料</summary><Facts value={Object.fromEntries(Object.entries(detail.value as Row).filter(([key]) => jobTechnicalKeys.includes(key)))} names={names} /></details> : detail.history !== undefined && <details className="farm-audit"><summary>版本与历史</summary><Facts value={detail.history} names={names} /></details>}</>{detail.preview && <div className="farm-actions">{button('应用以上新增结构', '/structure/apply', [], () => ({ preview_id: detail.preview!.preview_id, expected_version: Number(detail.preview!.version) }), 'POST', '仅应用上方已展示的新增对象；不会裁减或删除现有档案。')}</div>}{detail.stationSettings && <div className="farm-actions">{button('保存基地业务时区', `/stations/${detail.stationSettings.station_id}/settings`, [{ key: 'business_timezone', label: '基地业务时区', required: true, initial: str(detail.stationSettings.business_timezone), hint: '例如Asia/Shanghai；按基地实际业务时区填写。历史日期保持原口径，不会重算。' }], values => ({ business_timezone: values.business_timezone, expected_version: Number(detail.stationSettings!.version) }), 'PUT', '新配置用于后续新记录的业务日；不重算历史日期。')}</div>}{detail.job && detail.job.state === 'SUCCEEDED' && <div className="farm-actions">{Boolean(detail.job.result_asset_id) && <button className="primary" onClick={() => { void openMedia(str(detail.job!.result_asset_id), 'application/pdf') }}>获取整理结果</button>}{Boolean(detail.job.output_asset_id) && <button className="secondary" onClick={() => { void openMedia(str(detail.job!.output_asset_id)) }}>查看点数标注图</button>}</div>}{detail.template && <div className="farm-actions"><button className="secondary" onClick={() => { void readDetail('模板版本与字段', `/templates/${detail.template!.template_id}/versions`) }}>查看各版本</button>{can('templates.publish') && detail.template.organization_id !== null && <button className="secondary" onClick={() => { void editTemplateVersion(detail.template!) }}>保存模板新版本</button>}</div>}{detail.permissions && detail.permissionMember && (detail.permissions.is_company_permission_owner ? <p><strong>公司最高负责人</strong> · <span>本公司全部权限</span></p> : <ActionPermissions key={company + ':' + detail.permissionMember.membership_id + ':' + detail.permissions.version} onPendingChange={setPermissionPending} mutationContext={company + ':' + bootstrap!.member.user_id + ':' + detail.permissionMember.membership_id} catalog={bootstrap?.permission_catalog ?? []} current={detail.permissions} disabledCodes={['members.permission_manage']} onSave={async (grants, commandId) => { const state = detail.permissions!; const result = await client.request<PermissionState & { membership_id: string }>(orgPath(`/members/${detail.permissionMember!.membership_id}/permissions`), 'PUT', { client_command_id: commandId, expected_version: state.version, grants }); if (!result || result.membership_id !== detail.permissionMember!.membership_id || !Number.isSafeInteger(result.version) || result.version !== state.version + 1 || !samePermissionGrants(result.grants, grants) || !Array.isArray(result.effective_permissions)) throw new FarmRequestError('RESPONSE_INVALID', '权限保存回执未确认，请用原操作重试。'); setNotice('成员功能权限已保存。'); setRefresh(value => value + 1); await openMember(str(detail.permissionMember!.membership_id)); }} />)}{detail.member && isCompanyAdmin && <div className="farm-actions">{detail.member.is_company_permission_owner !== true && <button className="primary" disabled={workspaceLocked} onClick={()=>{setMemberConfiguration(detail.member!);setDetail(null)}}>设置职责与工作范围</button>}<details><summary>更多操作</summary>{detail.member && isCompanyAdmin && <CompanyOwnerIdentity key={company+':'+str(detail.member.membership_id)} client={client} company={company} member={{membership_id:str(detail.member.membership_id),display_name:str(detail.member.display_name),profile_version:Number(detail.member.profile_version)}} disabled={workspaceLocked} onAction={showAction} onManageIam={detail.member.admin_user_id&&onManageAccount?()=>{const id=String(detail.member!.admin_user_id);setDetail(null);onManageAccount(id)}:undefined}/>}{button(detail.member.status === 'ACTIVE' ? '停用成员' : '恢复成员', `/members/${detail.member.membership_id}`, [], () => ({ status: detail.member!.status === 'ACTIVE' ? 'SUSPENDED' : 'ACTIVE', expected_version: Number(detail.member!.version) }), 'PATCH', detail.member.status === 'ACTIVE' ? '停用后停止本公司三端访问，其他公司身份不受影响。' : detail.member.admin_user_id?'恢复公司成员后，后台账号的公司／基地范围及功能入口仍需重新配置或核对。':'恢复后采用停用期间已保存的新职责和权限。')}</details></div>}{detail.member && detail.member.status==='ACTIVE' && can('members.responsibility_manage') && <details open><summary>亲自负责的塘口（不改变可访问范围）</summary><FarmResponsibilities key={company + ':' + detail.member.membership_id} client={client} company={company} userId={bootstrap!.member.user_id} allowed={can('members.read') && can('members.responsibility_manage')} selectedMemberId={str(detail.member.membership_id)} onPendingChange={setMemberPending} /></details>}{detail.record && <FarmRecordReview key={company + ':' + bootstrap!.member.user_id + ':' + str(detail.record.record_id)} client={client} company={company} userId={bootstrap!.member.user_id} record={{ record_id: str(detail.record.record_id), revision: Number(detail.record.revision), review_status: str(detail.record.review_status) }} allowed={canReview} onPendingChange={setReviewPending} onSaved={() => { setNotice('事后复核已保存。'); setRefresh(value => value + 1); const id = str(detail.record!.record_id); void readDetail('作业详情与版本', `/records/${id}`, `/records/${id}/revisions`, 'record') }} onRefresh={() => { const id = str(detail.record!.record_id); void readDetail('作业详情与版本', `/records/${id}`, `/records/${id}/revisions`, 'record') }} />}{detail.record && <div className="farm-actions">{Array.isArray(detail.record.allowed_actions) && detail.record.allowed_actions.includes('CORRECT') && can('records.correct') && Boolean(detail.record.payload) && <button className="secondary" disabled={reviewPending} onClick={() => { if (reviewPending) return; try { showAction(correctionAction(detail.record!)) } catch (reason) { setError(farmError(reason)) } }}>更正作业内容</button>}{Array.isArray(detail.record.allowed_actions) && detail.record.allowed_actions.includes('VOID') && button('撤销记录', `/records/${detail.record.record_id}/voids`, [reasonField], values => ({ ...values, expected_version: Number(detail.record!.revision) }))}</div>}{detail.photo && <div className="farm-actions">{detail.photo.operation !== 'VOID' && <button className="secondary" onClick={() => { void openMedia(str(detail.photo!.asset_id), str(detail.photo!.content_type)) }}>查看照片原件</button>}{(Array.isArray(detail.photo.allowed_actions) && detail.photo.allowed_actions.includes('CORRECT') || hasPhotoCorrection(photoCorrectionScope(orgPath(`/photos/${detail.photo.photo_id}/corrections`), bootstrap!.member.user_id, client.local))) && button(Array.isArray(detail.photo.allowed_actions) && detail.photo.allowed_actions.includes('CORRECT') ? '更正照片内容与归属' : '核对原照片更正', `/photos/${detail.photo.photo_id}/corrections`, [reasonField, { key: 'category_code', label: '业务类别', options: enumOptions('NORMAL', 'ABNORMAL', 'FEED', 'MORTALITY', 'OTHER') }, { ...noteField, initial: str(detail.photo!.note) }, { key: 'capture_at', label: '拍摄时间（本机时区）', type: 'datetime-local', initial: photoCaptureAt ? localMinute(photoCaptureAt) : '' }, ...(can('photos.rearchive') ? [{ key: 'unit_id', label: '更正归属单元', options: unitOptions }, { key: 'cycle_id', label: '拍摄时的养殖轮次' }] : [])], values => { let captureAt: string | undefined; if (values._photo_time_unknown !== 'true' && values.capture_at && values.capture_at !== (photoCaptureAt ? localMinute(photoCaptureAt) : '')) { try { captureAt = collectionInstant(values.capture_at, Intl.DateTimeFormat().resolvedOptions().timeZone, '') } catch { throw new Error('拍摄时间不存在或出现两次，请核对该时刻，或在小程序填写含时区的拍摄时间。') } } return { ...Object.fromEntries(Object.entries(values).filter(([key, value]) => key !== 'capture_at' && key !== '_photo_time_unknown' && (key === 'note' ? value !== str(detail.photo!.note) : value))), ...(values._photo_time_unknown === 'true' ? { capture_at: null, time_source: 'UNKNOWN' } : captureAt ? { capture_at: captureAt, time_source: 'USER_REPORTED' } : {}), expected_version: Number(detail.photo!.current_version), ...(values.unit_id ? { expected_assignment_version: Number(detail.photo!.assignment_version) } : {}) } })}{Array.isArray(detail.photo.allowed_actions) && detail.photo.allowed_actions.includes('VOID') && button('撤销照片', `/photos/${detail.photo.photo_id}/voids`, [reasonField], values => ({ ...values, expected_version: Number(detail.photo!.current_version) }))}</div>}</AssetDialog>}
  </section>
}

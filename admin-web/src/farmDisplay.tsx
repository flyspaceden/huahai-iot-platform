// 农事资料怎么写成看得懂的文字：代码 → 中文、字段名、公斤、时间，以及按字段竖排的资料。FarmWorkspace 和各张列表共用。
import { isOpaqueIdentifier } from './identifierText'
import Identifier from './Identifier'
import { joinApplicantName, joinRequestTime } from './joinRequestDisplay'
import { collectionTime } from './collectionTime'
import { timeZoneLabel } from './timeZoneLabel'
import type { FarmResource } from './farmTypes'

type Row = FarmResource
export const terms: Record<string, string> = { POSTED: '已生效', VOIDED: '已撤销', PENDING: '待复核', EXEMPT: '免复核', VERIFIED: '复核无误', NEEDS_CORRECTION: '需更正', ACTIVE: '进行中', CLOSED: '已结束', COMPLETED: '已结束', CLOSURE_CONFLICT: '关闭依据冲突', UNASSIGNED: '未归档', UNIT_ONLY: '已归档到塘/地块', UNIT_CYCLE: '已归档', RETRACTED: '已撤销', ASSIGNED: '已归档', AUTO: '自动归档', MANUAL: '人工更正', STOCK: '放养／进场', SUPPLEMENT: '补苗', TRANSFER: '分塘／转塘', WAREHOUSE_TRANSFER: '调拨', HARVEST: '捕捞／出栏／采收', MORTALITY: '死亡', FEED: '实际投喂', CLOSE_CYCLE: '结束本轮', OBSERVATION: '观察', PURCHASE: '采购入库', ISSUE: '领料', RETURN: '退料', QUEUED: '排队中', RUNNING: '处理中', SUCCEEDED: '已完成', FAILED: '失败', UNAVAILABLE: '服务不可用', REPORTED: '报数', ESTIMATED: '估数', MEASURED: '实测', ORG_ADMIN: '公司管理员', COMPANY_ADMIN: '业务管理人员', TECHNICIAN: '技术员', WAREHOUSE: '仓管员', EQUIPMENT: '设备员', OBSERVER: '只看', PERMISSION_OWNER: '公司超级管理员', MANAGER: '生产管理员', PHOTO_MANAGER: '照片管理人员', FARMER: '成员', MEMBER: '成员', ALL_COMPANY: '公司全部范围', ALL: '公司全部范围', SCOPED: '按授权范围', NORMAL: '普通', ABNORMAL: '异常', OTHER: '其他', CAMERA: '相机拍摄', ALBUM: '相册选择', UNKNOWN: '未获取', DEVICE: '设备时间', EXIF: '原图时间', USER_REPORTED: '人工填写' }
export const labels: Record<string, string> = { is_company_permission_owner: '公司超级管理员', business_timezone: '基地业务时区', job_id: '任务编号', organization_id: '公司', client_job_id: '本机任务编号', result_asset_id: '结果文件编号', batch_code: '批次号', scopes: '资源范围', unit_id: '生产单元', unit_name: '归属单元', group_id: '管理组', station_id: '基地', batch_id: '批次编号', species_id: '物种', warehouse_id: '仓库', lot_id: '饲料批号', line_id: '领料行编号', issue_line_id: '领料行编号', revision_id: '交接版本编号', current_version: '当前版本', current_revision: '当前版本资料', record: '记录资料', record_kind: '记录类型', production_lines: '生产明细', inventory_lines: '仓库明细', media: '附件', reviews: '复核历史', items: '明细', next_cursor: '后续页', has_more: '还有更多记录', to_unit_id: '接收单元', public_join_enabled: '公开可申请', public_summary: '公开简介', assignment_state: '归档状态', error_code: '失败原因', review_requirement: '复核要求', template_id: '模板', fields: '字段', required_attachments: '最少附件数量', name: '名称', status: '状态', code: '编号', record_id: '记录', revision: '内容版本', version: '档案版本', assignment_version: '归属版本', effect_status: '生效状态', review_status: '复核状态', occurred_at: '发生时间', received_at: '接收时间', created_at: '创建时间', event_type: '作业类型', document_type: '单据类型', note: '备注', reason: '原因', quantity_kg: '公斤', count: '数量', weight_kg: '人工重量（公斤）', quantity_unit: '数量单位', measurement_basis: '数量依据', supplier_name: '来源／供应商', source_reference: '来源凭据', category_code: '业务类别', capture_kind: '取图方式', capture_at: '拍摄时间', time_source: '时间依据', latitude: '纬度', longitude: '经度', accuracy_m: '精度（米）', coordinate_system: '坐标系', assignment_status: '归档状态', unassigned_reason: '未归档原因', role_code: '公司职责', scope_mode: '授权方式', is_reviewer: '公司复核负责人', display_name: '姓名', brand: '品牌', lot_number: '批号', warehouse_type: '仓库类型', balance_kg: '账面余量（公斤）', issued_kg: '已领', allocated_kg: '已分', used_kg: '已投', returned_kg: '已退', unused_kg: '尚未使用', unallocated_kg: '组未分配', discrepancies: '账实差异', payload: '业务内容', destinations: '去向', sources: '来源', lines: '明细', feeds: '投喂明细', histories: '历史', allowed_actions: '允许操作', business_payload: '业务内容', closure_basis: '结束依据', state: '状态', message: '说明', decision: '复核结论', asset_ids: '文件', model_version: '模型版本', result_count: '图像识别数量', error: '失败原因', is_public: '公开可搜索', accepts_applications: '接受加入申请', public_description: '公开简介' }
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
Object.assign(labels, { known_count: '已记数量小计', known_weight_kg: '已记重量小计（公斤）', count_is_complete: '数量是否记全', weight_is_complete: '重量是否记全', business_date: '日期', event_count: '作业笔数', feed_kg: '投喂公斤', direction: '方向' })
Object.assign(terms, { FEED_BEFORE_ISSUE: '投喂时间早于所引领料，请核对', FEED_BEFORE_ALLOCATION: '投喂时间早于所引分料，请核对' })
export const str = (value: unknown) => value === null || value === undefined ? '' : String(value)
const enumFields = new Set(['status', 'state', 'effect_status', 'review_status', 'review_requirement', 'assignment_state', 'assignment_status', 'event_type', 'event_types', 'document_type', 'record_kind', 'measurement_basis', 'role_code', 'scope_mode', 'category_code', 'category', 'unit_type', 'warehouse_type', 'capture_kind', 'time_source', 'unassigned_reason', 'group_context_basis', 'date_issue_codes', 'cycle_date_state', 'cycle_date_issue_codes', 'capture_date_basis', 'basis', 'cause', 'reason_code', 'decision', 'operation', 'line_role', 'allowed_actions', 'discrepancies', '作业类型', '生效状态', '复核状态', '数量依据', '行用途', '账实差异', '职责'])
Object.assign(terms, { INITIAL_STOCK_SOURCE_REMOVED: '首放已更正到其他塘，原轮作废', INITIAL_STOCK_SOURCE_RESTORED: '首放已更正回原塘，原轮恢复', INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT: '原轮恢复时已有其他轮次，请核对', INITIAL_STOCK_SOURCE_REMOVED_WITH_FACTS: '首放已移出，原轮仍有后续作业需核对' })
Object.assign(terms, { UNIT_BALANCE_NEGATIVE: '塘内账面数量不足', TRANSFER_QUANTITY_MISMATCH: '转出与接收数量不一致', CYCLE_CLOSED_WITH_RECORDED_BALANCE: '本轮已结束，仍有账面余量', REVERSED_SOURCE_BALANCE_NEGATIVE: '撤销来源后账面数量不足', MATERIAL_USE_EXCEEDS_ISSUE: '领料去向数量超过原领料量', ALLOCATION_EXCEEDS_ISSUE: '分料与组退料合计超过原领料量', MATERIAL_USE_EXCEEDS_ALLOCATION: '使用数量超过原分料量', INITIAL_SOURCE_VOIDED_WITH_DOWNSTREAM_FACTS: '首次放养已撤销，仍有后续作业需核对', DOWNSTREAM_LINEAGE_SOURCE_CHANGED: '下游来源关系已变化' })
Object.assign(labels, {"opened_at":"开始时间","closed_at":"结束时间","open_record_id":"开始依据记录","close_record_id":"结束依据记录","void_record_id":"作废依据记录","lifecycle_events":"轮次变更历史"})
export const memberDisplayValue = (row: Row, field: string) => row.is_company_permission_owner === true && field === 'role_code' ? '公司超级管理员' : row.is_company_permission_owner === true && field === 'scope_mode' ? '公司全部范围' : row[field]
export const factText = (value: unknown, field: string, names: Map<string, string>) => {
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
export const photoDay = (photo: Row) => photo.capture_date_basis === 'BASE_CAPTURE_TIME' && /^\d{4}-\d{2}-\d{2}$/.test(str(photo.capture_local_date)) && str(photo.time_zone) ? str(photo.capture_local_date) : '未知拍摄日期'
export const photoZone = (photo: Row) => timeZoneLabel(photo.time_zone)
export const photoCycleNotice = (photo: Row) => Array.isArray(photo.cycle_date_issue_codes) && photo.cycle_date_issue_codes.includes('CYCLE_VOIDED') ? '原关联轮次已作废' : photo.cycle_date_state === 'NEEDS_REVIEW' ? '所属轮次日期待核对' : ''

export function Facts({ value, names, depth = 0, field = '' }: { value: unknown; names: Map<string, string>; depth?: number; field?: string }) {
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
export function destinationName(row: Row, names: Map<string, string>) {
  const kind = row.unit_id || str(row.unit_name).trim() ? 'unit' : 'group', name = row[kind + '_name'], id = str(row[kind + '_id'])
  if (typeof name === 'string' && name.trim()) return name
  return names.get(id) && names.get(id) !== id ? names.get(id)! : '领用位置未提供'
}
Object.assign(terms, { LATE_DESTINATION_REOPENED: '补记了养殖去向，批次恢复养殖', CLOSE_BASIS_REVOKED: '结束依据已撤销，需核对', INITIAL_TRANSFER_SOURCE_REMOVED_WITH_FACTS: '首次转入已移出，原轮仍有后续作业需核对', INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT: '原轮恢复时已有其他轮次，请核对' })
/** 列表里的数：去掉末尾没用的零，保留原精度；没填的回空串。 */
export const plain = (value: unknown) => str(value).replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '')
/** 列表里的时间：基地当地（北京时间）到分钟；没有时间写“—”。 */
export const listTime = (value: unknown) => str(value) ? collectionTime(str(value), 'Asia/Shanghai').replace(' 北京时间', '') : '—'

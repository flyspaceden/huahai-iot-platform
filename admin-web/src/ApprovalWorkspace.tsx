import { usePermissionCheck } from './PermissionContext'
import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react'
import Identifier from './Identifier'
import { isOpaqueIdentifier } from './identifierText'
import { adminApi } from './api'
import { baseLabel } from './baseLabels'
import type { AdminSnapshot, Approval } from './types'
import { Button, Drawer, Checkbox, ListFrame, PageHeader, Pill, Segmented, Select, Table, timeValue, useListView } from './design'
import { statusTone } from './statusTone'
import { TimeText, shortDateTime } from './timeText'
import './governance.css'

interface RequestDetail {
  request_id: string; action: string; object_id: string; object_type: string
  status: string; payload: Record<string, unknown>; payload_hash: string
  created_by: string; expires_at: string; version: number
  reviews?: Array<{ reviewer_id?: string; decision?: string; reviewed_at?: string }>
}
const actions: Record<string, string> = { 'gateway.activate': '激活网关', 'gateway.revoke': '永久撤销网关', 'inspection.finalize': '检测档案定稿', 'batch.cancel': '取消生产批次', 'sensor.calibrate': '登记传感器标定', 'iam.role.assign': '新增后台角色授权', 'iam.access.maintain': '维护已有账号访问' }
const statuses: Record<string, string> = { DRAFT: '草稿', PENDING_REVIEW: '待审批', APPROVED: '已批准', REJECTED: '已拒绝', APPLIED: '已应用', EXPIRED: '已过期', CANCELLED: '已取消', REVOKED: '已撤销', ACTIVE: '已启用', INACTIVE: '已停用', VERIFIED: '已验证', APPROVE: '批准', REJECT: '拒绝' }
const fields: Record<string, string> = { operation: '维护操作', target_status: '目标状态', reason: '变更原因', remarks: '备注', role: '角色', role_code: '角色', roles: '角色范围', organization_id: '经营主体', organization_ids: '经营主体范围', station_id: '基地', station_ids: '基地范围', calibrated_at: '标定时间', valid_until: '有效期至', calibration_version: '标定版本', operator_id: '标定执行人员', parameters: '标定参数', credential_version_no: '凭证版本', source_type: '数据来源', coefficient: '系数', offset: '偏移值', slope: '斜率', version: '版本', scope: '授权范围', intended_applier_id: '指定执行人员', user_id: '用户', metadata: '附加说明' }
const rolesText: Record<string, string> = { PLATFORM_SUPER_ADMIN: '平台超级管理员', ORG_ADMIN: '机构管理员', REVIEWER: '审核人员', STATION_OPERATOR: '基地操作员', INSPECTOR: '检测人员', VIEWER: '只读用户', AUDITOR: '审计人员', CONTROL_OPERATOR: '设备控制员', AI_ANALYST: 'AI分析人员' }
const errorCode = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : reason instanceof Error ? reason.message : ''
const errors: Record<string, string> = {
  COMPANY_OWNER_REQUIRES_HANDOFF: '该账号保留公司最高任命，请先核对最高资格，再变更该公司的账号范围。',
  CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN: '申请人与审核人不能是同一人，请由另一位有权限的人员审核。',
  CHANGE_REQUEST_MAKER_REQUIRED: '只有申请人可以提交此草稿。',
  CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED: '只有符合审批规则的批准人员可以应用此申请。',
  CHANGE_REQUEST_EXPIRED: '申请已过期，请重新发起申请。',
  CHANGE_REQUEST_STATE_CONFLICT: '申请状态已变化，请重新读取详情后核对。',
  CHANGE_REQUEST_HASH_MISMATCH: '申请内容已变化，请重新读取详情后核对。',
  CHANGE_REQUEST_OBJECT_CHANGED: '业务对象已变化，请重新发起或核对申请。',
  CHANGE_REQUEST_REVIEW_ALREADY_RECORDED: '你的审核已记录，请重新读取详情查看最新状态。',
  ROLE_FORBIDDEN: '当前账号没有执行此操作的权限。',
  SCOPE_FORBIDDEN: '该申请不在当前账号的授权范围内。',
  ADMIN_NETWORK_UNAVAILABLE: '网络连接失败；如果刚才提交过操作，请先重新读取详情确认结果。',
  VERSION_CONFLICT: '记录版本已变化，请重新读取详情后核对。',
  BATCH_FARM_WORKFLOW_REQUIRED: '该批次由生产工作台的塘期与作业管理。',
}
// 与表格时间同一格式（东八区“11-20 02:57:59”，跨年带年份）
const dateText = (value: string) => Number.isFinite(Date.parse(value)) ? shortDateTime(value) : '时间未获取'

export default function ApprovalWorkspace({ data, roles, onRefresh }: { data: AdminSnapshot; roles: string[]; onRefresh: () => void }) {
  // 默认只看待审批的申请；可切换查看全部（草稿、已批准、已驳回、已应用等）
  const [scope, setScope] = useState<'pending' | 'all'>('pending')
  const rawRequestId = new URLSearchParams(window.location.search).get('request_id') ?? ''
  const linkedRequestId = /^[A-Za-z0-9_.:-]{1,128}$/.test(rawRequestId) ? rawRequestId : ''
  const [selected, setSelected] = useState<string | null>(null)
  const [detail, setDetail] = useState<RequestDetail | null>(null)
  const [loading, setLoading] = useState(false), [busy, setBusy] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [decision, setDecision] = useState('APPROVE'), [confirmed, setConfirmed] = useState(false)
  const [needsReload, setNeedsReload] = useState(false)
  const [now, setNow] = useState(Date.now())
  const sequence = useRef(0), lock = useRef(false), mounted = useRef(true)
  const retryKey = useRef<{ signature: string; key: string } | null>(null)
  useEffect(() => { mounted.current = true; const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => { mounted.current = false; sequence.current += 1; window.clearInterval(timer) } }, [])
  useEffect(() => {
    if (selected && selected !== linkedRequestId && !data.approvals.some(item => item.id === selected)) {
      sequence.current += 1
      setSelected(null); setDetail(null); setConfirmed(false); setLoading(false); setBusy(false); setError(''); setNotice(''); setNeedsReload(false)
    }
  }, [data.approvals, selected, linkedRequestId])
  const knownNameFor = (id: string) => data.stations.find(item => item.id === id || item.code === id)?.name ?? data.organizations.find(item => item.id === id)?.name ?? data.gateways.find(item => item.id === id || item.code === id)?.name ?? data.sensors.find(item => item.id === id || item.code === id)?.name ?? data.batches.find(item => item.internalId === id || item.id === id)?.name ?? data.identityUsers.find(item => item.id === id)?.name
  const nameFor = (id: string) => knownNameFor(id) ?? id
  const displayName = (id: string): ReactNode => knownNameFor(id) ?? (isOpaqueIdentifier(id) ? <Identifier value={id} label="关联编号" /> : id)
  function renderValue(value: unknown, depth = 0): ReactNode {
    if (depth > 4) return '内容层级较深，请联系管理员核对'
    if (value === null) return '未设置'
    if (Array.isArray(value)) return value.length ? value.map((item, index) => <Fragment key={index}>{index > 0 ? '、' : ''}{renderValue(item, depth + 1)}</Fragment>) : '无'
    if (typeof value === 'object') return Object.entries(value as Record<string, unknown>).map(([key, item], index) => <Fragment key={key}>{index > 0 ? '；' : ''}{/hash|secret|token|password/i.test(key) ? `${fields[key] ?? '安全关联信息'}：由系统保管` : <>{fields[key] ?? `附加字段（${key}）`}：{renderValue(item, depth + 1)}</>}</Fragment>)
    if (typeof value === 'boolean') return value ? '是' : '否'
    const text = String(value)
    return ({ REVOKE_ROLE: '撤销选中既有角色（共用范围保留）', REPLACE_SCOPES: '替换账号共用范围（影响全部范围受限角色）' } as Record<string, string>)[text] ?? statuses[text] ?? rolesText[text] ?? displayName(text)
  }
  const sessionError = (reason: unknown) => {
    const code = errorCode(reason)
    if (/^AUTH_SESSION_/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return true }
    return false
  }
  async function load(id: string) {
    if (lock.current) return
    const ticket = ++sequence.current
    setSelected(id); setDetail(null); setError(''); setConfirmed(false); setLoading(true); setDecision('APPROVE')
    try {
      const result = await adminApi.read<RequestDetail>(`/change-requests/${encodeURIComponent(id)}`)
      if (!mounted.current || ticket !== sequence.current) return
      if (!result || result.request_id !== id || !result.payload || typeof result.payload !== 'object' || Array.isArray(result.payload) || typeof result.status !== 'string' || !Number.isInteger(result.version) || result.version < 1) throw new Error('INVALID_DETAIL')
      setDetail(result); setNeedsReload(false)
    } catch (reason) {
      if (sessionError(reason)) return
      if (mounted.current && ticket === sequence.current) setError(errors[errorCode(reason)] ?? '申请详情读取失败，请重试；无法读取详情时不能审批。')
    } finally { if (mounted.current && ticket === sequence.current) setLoading(false) }
  }
  const permission = usePermissionCheck()
  const routePrefix = detail?.action === 'sensor.calibrate' ? 'calibration-' : ''
  const canCreate = permission('/change-requests/object/' + routePrefix + 'submit', 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'INSPECTOR'].includes(role)))
  const canReview = permission('/change-requests/object/' + routePrefix + 'reviews', 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'].includes(role)))
  useEffect(() => { if (adminApi.mode === 'api' && linkedRequestId) void load(linkedRequestId) }, [linkedRequestId])
  const linkedIam = detail && selected === linkedRequestId && (detail.action === 'iam.role.assign' && detail.object_type === 'admin_user' || detail.action === 'iam.access.maintain' && detail.object_type === 'admin_user_access')
  const known = detail && Object.hasOwn(actions, detail.action)
  const operation = detail?.status === 'DRAFT' && canCreate ? 'submit' : detail?.status === 'PENDING_REVIEW' && canReview ? 'reviews' : detail?.status === 'APPROVED' && canReview ? 'apply' : null
  const validHash = detail && /^[0-9a-f]{64}$/.test(detail.payload_hash)
  const expired = !detail || !Number.isFinite(Date.parse(detail.expires_at)) || Date.parse(detail.expires_at) <= now
  const farmBatch = detail?.action === 'batch.cancel' && data.batches.some(batch => batch.farmManaged && [batch.id, batch.internalId, batch.name].includes(detail.object_id))
  const allowed = Boolean(operation && known && validHash && !expired && !needsReload && !(farmBatch && operation === 'apply') && detail && (data.approvals.some(item => item.id === detail.request_id) || linkedIam) && adminApi.mode === 'api' && data.moduleAvailability.approvals !== false)
  const label = operation === 'submit' ? '提交审批' : operation === 'reviews' ? '提交审核决定' : '应用已批准申请'
  async function mutate() {
    if (!detail || !operation || !allowed || !confirmed || lock.current) return
    if (Date.parse(detail.expires_at) <= Date.now()) { setError('申请已过期，请重新读取详情。'); return }
    const current = detail, route = operation, ticket = sequence.current
    lock.current = true; setBusy(true); setError('')
    const payload = route === 'submit' ? {} : route === 'reviews' ? { decision, payload_hash: current.payload_hash } : { payload_hash: current.payload_hash }
    const signature = JSON.stringify([current.request_id, current.version, route, payload])
    if (retryKey.current?.signature !== signature) retryKey.current = { signature, key: crypto.randomUUID() }
    let succeeded = false
    try {
      await adminApi.mutate(`/change-requests/${encodeURIComponent(current.request_id)}/${routePrefix}${route}`, 'POST', payload, { idempotencyKey: retryKey.current.key })
      if (!mounted.current || ticket !== sequence.current) return
      succeeded = true; retryKey.current = null
      setNotice(route === 'submit' ? '申请已提交审批，尚未生效。' : route === 'reviews' ? '审核决定已记录，最终状态以申请详情为准。' : detail.action === 'iam.access.maintain' ? '账号访问维护已生效，原登录会话已结束。' : detail.action === 'iam.role.assign' ? '后台角色授权已生效。' : '申请已应用。设备是否在线仍需实际通信验证。')
      setDetail(null); setConfirmed(false)
      onRefresh()
    } catch (reason) {
      if (sessionError(reason)) return
      if (mounted.current && ticket === sequence.current) {
        const code = errorCode(reason)
        // An ambiguous write may already have reached the server. Require a fresh
        // authoritative detail before allowing a different decision or retry.
        if (code === 'ADMIN_NETWORK_UNAVAILABLE' || !Object.hasOwn(errors, code)) { setNeedsReload(true); setConfirmed(false) }
        setError(errors[code] ?? '操作未确认成功，请先重新读取详情确认状态；不要重复创建申请。')
      }
    } finally {
      lock.current = false
      if (mounted.current && ticket === sequence.current) { setBusy(false); if (succeeded) void load(current.request_id) }
    }
  }
  const typeOf = (item: Approval) => actions[item.action ?? item.type] ?? '其他变更申请'
  const statusOf = (item: Approval) => statuses[item.rawStatus ?? ''] ?? '状态待核验'
  const pending = data.approvals.filter(item => item.rawStatus === 'PENDING_REVIEW')
  const list = useListView(scope === 'pending' ? pending : data.approvals, {
    id: 'approvals', scope,
    text: item => [item.id, typeOf(item), nameFor(item.objectId ?? item.target), nameFor(item.applicant)],
    filters: {
      ...(data.stations.length > 1 ? { station: { all: '全部基地', of: (item: Approval) => item.stationCode, text: (code: string) => { const station = data.stations.find(row => row.code === code); return station ? baseLabel(station, data.stations) : '基地未命名' } } } : {}),
      type: { all: '全部类型', of: typeOf },
      ...(scope === 'all' ? { status: { all: '全部状态', of: statusOf } } : {}),
    },
    sorts: { submittedAt: { label: '提交时间', of: item => timeValue(item.submittedAt) } },
    // 待审批：等得最久的先处理；看全部时多半是查最近的
    sort: { key: 'submittedAt', dir: scope === 'pending' ? 'asc' : 'desc' },
  })
  return <section className="workspace-block"><PageHeader title="待审批" />
    {notice && <p role="status">{notice}</p>}
    <div className="gov-stack">
      <div><Segmented label="申请范围" value={scope} onChange={value => setScope(value === 'all' ? 'all' : 'pending')} options={[{ value: 'pending', label: '待审批', count: pending.length }, { value: 'all', label: '全部', count: data.approvals.length }]} /></div>
      <ListFrame list={list} label="申请" search="申请类型、对象、申请人" empty={scope === 'pending' ? '当前没有待审批的申请。切换到“全部”可查看其他状态的申请。' : '还没有申请。'}>
        <Table caption="审批列表" rows={list.rows} rowKey="id" list={list} columns={[
          { key: 'type', title: '申请', minWidth: 160, render: typeOf },
          { key: 'object', title: '对象', minWidth: 200, render: item => displayName(item.objectId ?? item.target) },
          { key: 'applicant', title: '申请人', minWidth: 160, render: item => displayName(item.applicant) },
          { key: 'submittedAt', title: '提交时间', width: 170, render: item => <TimeText className="gov-time" value={item.submittedAt} /> },
          { key: 'status', title: '状态', minWidth: 120, render: item => <Pill tone={statusTone(statusOf(item))}>{statusOf(item)}</Pill> },
          { key: 'op', title: '操作', width: 120, render: item => <Button size="sm" disabled={adminApi.mode !== 'api'} onClick={() => { setNotice(''); void load(item.id) }}>查看申请</Button> },
        ]} />
      </ListFrame>
    </div>
    {adminApi.mode !== 'api' && <p>离线演示仅展示申请列表，不能执行审批。</p>}
    {selected && <Drawer open size="lg" title="申请详情与处理" closeLabel="关闭编辑" closeDisabled={busy} onClose={() => { if (!lock.current) { sequence.current += 1; setSelected(null); setDetail(null) } }}>
      {loading && <p role="status">正在读取申请详情…</p>}{error && <p role="alert" className="gov-note gov-note--error">{error}</p>}
      {needsReload && <p role="status">上次操作结果尚未确认。审核决定已锁定，请先重新读取详情核验状态，再决定下一步。</p>}
      <Button size="sm" disabled={busy || loading} onClick={() => { void load(selected) }}>重新读取详情</Button>
      {detail && <><dl className="gov-dl"><dt>变更类型</dt><dd>{actions[detail.action] ?? '未知变更类型'}</dd><dt>业务对象</dt><dd>{displayName(detail.object_id)}</dd><dt>申请人</dt><dd>{displayName(detail.created_by)}</dd><dt>当前状态</dt><dd>{statuses[detail.status] ?? '状态待核验'}</dd><dt>有效期至（浏览器本地时间）</dt><dd>{dateText(detail.expires_at)}</dd></dl>
      {detail.action === 'sensor.calibrate' && (detail.payload.parameters as { calibration_archive?: boolean } | undefined)?.calibration_archive === true &&
        <a className="ds-btn ds-btn--secondary" href={`/api/iot/admin/v1/change-requests/${encodeURIComponent(detail.request_id)}/calibration-evidence`} download><span className="ds-btn__label">下载标定原件</span></a>}
      <h3 className="gov-section-title">{detail.status === 'DRAFT' ? '待提交内容' : '冻结申请内容'}</h3><dl className="gov-dl">{Object.entries(detail.payload).map(([key, value]) => <div key={key}><dt>{/hash|secret|token|password/i.test(key) ? '安全校验关联' : fields[key] ?? `附加字段（${key}）`}</dt><dd>{/hash|secret|token|password/i.test(key) ? '由系统保管并核验，无需填写' : renderValue(value)}</dd></div>)}</dl>
      {detail.reviews && detail.reviews.length > 0 && <><h3 className="gov-section-title">已记录审核</h3><ul className="gov-reasons">{detail.reviews.map((review, index) => <li key={index}>{displayName(review.reviewer_id ?? '人员待核验')}：{statuses[review.decision ?? ''] ?? '决定待核验'}，{dateText(review.reviewed_at ?? '')}</li>)}</ul></>}
      {!validHash && <p role="alert" className="gov-note gov-note--error">申请内容校验信息缺失，不能操作，请重新读取详情。</p>}
      {expired && <p role="status">申请已过期或有效期未获取，不能操作。</p>}
      {!known && <p role="status">此变更类型暂不支持在本页面处理。</p>}
      {farmBatch && <p className="boundary-note">由生产工作台的塘期与作业管理。<a href="/?workspace=farm&amp;farm-section=production&amp;farm-view=batches">打开批次与作业</a></p>}
      {allowed ? <>{operation === 'reviews' && <Select label="审核决定" disabled={busy} value={decision} options={[{ value: 'APPROVE', label: '批准' }, { value: 'REJECT', label: '拒绝' }]} onChange={event => { setDecision(event.target.value); setConfirmed(false) }} />}<Checkbox label="我已核对本次申请内容和操作影响" checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)} /><Button variant="primary" disabled={!confirmed || busy} onClick={() => { void mutate() }}>{busy ? '正在处理…' : label}</Button></> : <p>{detail.status === 'APPLIED' ? '申请已应用。' : '当前没有可执行操作。'}</p>}
      </>}
    </Drawer>}
  </section>
}

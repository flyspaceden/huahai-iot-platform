import { useContext, useEffect, useState, type ReactNode } from 'react'
import Identifier from './Identifier'
import { abbreviateIdentifier, isOpaqueIdentifier } from './identifierText'
import { adminApi } from './api'
import { mapIngressMessage } from './api/http'
import { cellSearchText } from './formValues'
import { sourceLabel, uiText } from './uiText'
import { uiError } from './uiError'
import { statusTone } from './statusTone'
import { TimeText, shortDateTime } from './timeText'
import { AdminRoleContext, MutationPanel, canRole, sourceSummary, type Detail, type MutationField } from './governanceShared'
import { Button, PageHeader, Pill, Table, TextField, Toolbar } from './design'
import type { AdminSnapshot, Advice, IngressMessage } from './types'
import './governance.css'

const snapshotRefreshMs = 30_000

/** 来源标签：与旧 SourceTag 同样的悬停说明。 */
function SourceBadge({ source }: { source: string }) {
  const title = source === 'TEST_GENERATOR'
    ? '当前界面使用测试生成数据，并非现场设备接入'
    : source === 'ADMIN_MANAGED'
      ? '记录由管理后台建档，现场传感器数据尚未验收'
      : `数据来源：${sourceLabel(source)}`
  return <Pill tone="neutral" dot={false} title={title}>{sourceLabel(source)}</Pill>
}

function StatusPill({ children }: { children: string }) {
  const label = uiText(children)
  return <Pill tone={statusTone(label)}>{label}</Pill>
}

/** 列表里“名称 + 编号”的第一列：名称可点击打开详情，名称换行不裁切。 */
function RowLink({ onClick, ariaLabel, id, children, sub }: { onClick: () => void; ariaLabel?: string; id: string; children: ReactNode; sub?: ReactNode }) {
  return <span className="identified-row"><button type="button" aria-label={ariaLabel} className="gov-link" onClick={onClick}>{children}{sub != null && <small>{sub}</small>}</button><Identifier className="identifier-tools-only" value={id} /></span>
}

/** 带搜索与分页的只读列表（沿用旧 ListPage 的文字与行为）。 */
/** controls：放在标题下方、搜索条上方的页面操作（如接入消息的刷新与分页）。 */
function GovList({ title, source, intro, columns, rows, loading = false, controls }: { title: string; source: string; intro?: string; columns: Array<{ title: string; minWidth?: number }>; rows: ReactNode[][]; loading?: boolean; controls?: ReactNode }) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const filtered = rows.filter(row => cellSearchText(row).toLocaleLowerCase().includes(query.toLocaleLowerCase()))
  const pages = Math.max(1, Math.ceil(filtered.length / 20))
  const current = Math.min(page, pages - 1)
  const visible = filtered.slice(current * 20, current * 20 + 20)
  return <section className="page-section">
    <PageHeader title={title} description={intro} actions={<SourceBadge source={source} />} />
    {controls}
    <Toolbar end={<span role="status" className="gov-count">{query ? '本次加载匹配 ' : '已加载 '}{filtered.length} 条</span>}>
      <TextField label={`搜索${title}`} placeholder="名称、状态或编号" value={query} onChange={e => { setQuery(e.target.value); setPage(0) }} />
      {query && <Button type="button" onClick={() => { setQuery(''); setPage(0) }}>清除搜索</Button>}
    </Toolbar>
    <Table caption={`${title}列表`} rows={visible} rowKey={(_, i) => i} state={loading ? 'loading' : visible.length ? 'ready' : 'empty'} emptyText={query ? '没有匹配结果，请调整搜索条件。' : '当前范围暂无记录。'}
      columns={columns.map((column, cellIndex) => ({ key: String(cellIndex), title: column.title, minWidth: column.minWidth ?? 140, render: (row: ReactNode[]) => { const cell = row[cellIndex]; return typeof cell === 'string' && isOpaqueIdentifier(cell) ? <Identifier value={cell} label={column.title} /> : cell } }))} />
    {pages > 1 && <div className="gov-pager"><Button size="sm" disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</Button><span>第 {current + 1}/{pages} 页</span><Button size="sm" disabled={current === pages - 1} onClick={() => setPage(current + 1)}>下一页</Button></div>}
  </section>
}

type PageProps = { roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }

const inspectionCreateFields: MutationField[] = [
  { name: 'batch_id', label: '生产批次编号', required: true },
  { name: 'inspection_item', label: '检测项目', kind: 'select', required: true, options: ['水质检测', '病毒病菌检测', '动物DNA检测', '植物DNA检测', '无抗检测', '药物残留检测', '饲料检测', '其他检测'] },
  { name: 'result', label: '检测结论', kind: 'select', required: true, options: ['PASS', 'FAIL', 'INCONCLUSIVE'] },
  { name: 'conclusion', label: '结论说明', required: true },
  { name: 'testing_organization', label: '检测机构' },
  { name: 'report_number', label: '报告编号' },
  { name: 'sampled_at', label: '采样时间', placeholder: '例如：2026-09-04 10:30' },
  { name: 'source_type', label: '结果来源', kind: 'select', required: true, options: ['LAB', 'MANUAL', 'TEST_GENERATOR'] },
]
const buildInspectionPayload = (values: Record<string, string>) => ({ batch_id: values.batch_id.trim(), source_type: values.source_type, result_payload: { item: values.inspection_item, result: values.result, conclusion: values.conclusion.trim(), testing_organization: values.testing_organization?.trim() || undefined, report_number: values.report_number?.trim() || undefined, sampled_at: values.sampled_at?.trim() || undefined } })

export function AdvicePage({ advice, roles, onRefresh, onDetail }: PageProps & { advice: Advice[] }) {
  const currentRoles = roles ?? useContext(AdminRoleContext)
  const canReview = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN', 'REVIEWER'])
  return <><GovList title="建议审核" source={sourceSummary(advice)} intro="AI建议必须绑定证据并经人工审核，未经批准不会进入执行流程。" columns={[{ title: '建议', minWidth: 280 }, { title: '基地' }, { title: '审核状态', minWidth: 120 }, { title: '有效期' }, { title: '来源', minWidth: 120 }]} rows={advice.map((item) => [<RowLink id={String(item.id ?? '—')} sub={abbreviateIdentifier(String(item.id ?? '—'))} onClick={() => onDetail({ title: item.title, subtitle: item.id, facts: [['基地', item.stationCode], ['审核状态', item.reviewStatus], ['有效期', shortDateTime(item.validUntil)], ['来源', sourceLabel(item.source)]] })}>{item.title}</RowLink>, item.stationCode, <StatusPill>{item.reviewStatus}</StatusPill>, <TimeText className="gov-time" value={item.validUntil} />, <SourceBadge source={item.source} />])} /><section className="mutation-stack">{advice.map((item) => <MutationPanel key={item.id} title={'审核建议 ' + item.id} path={'/decision-advice/' + item.id + '/review'} version={item.version} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVED', 'REJECTED'] }, { name: 'comment', label: '审核意见' }]} highRisk impact="决定该建议是否生效" enabled={canReview} stateAllowed={item.rawStatus === 'PENDING_REVIEW'} onSuccess={onRefresh} />)}</section></>
}

export function InspectionPage({ records, roles, onRefresh, onDetail }: PageProps & { records: AdminSnapshot['inspections'] }) {
  const currentRoles = roles ?? useContext(AdminRoleContext)
  const canInspect = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'INSPECTOR'])
  return <section className="page-section"><PageHeader title="检测档案" actions={<SourceBadge source={sourceSummary(records)} />} />
    <Table caption="检测档案列表" rows={records} rowKey="id" columns={[
      { key: 'item', title: '检测项目', minWidth: 240, render: item => <RowLink id={String(item.id ?? '—')} sub={abbreviateIdentifier(String(item.id ?? '—'))} onClick={() => onDetail({ title: item.item, subtitle: item.id, facts: [['基地', item.stationCode], ['批次', item.batchId], ['档案状态', item.status], ['报告文件', item.attachment], ['安全检查', item.quarantine]] })}>{item.item}</RowLink> },
      { key: 'batch', title: '批次', minWidth: 160, render: item => <Identifier value={String(item.batchId ?? '—')} /> },
      { key: 'status', title: '档案状态', minWidth: 120, render: item => <StatusPill>{item.status}</StatusPill> },
      { key: 'attachment', title: '报告文件', minWidth: 180, render: item => item.attachment },
      { key: 'quarantine', title: '安全检查', minWidth: 120, render: item => <StatusPill>{item.quarantine}</StatusPill> },
      { key: 'source', title: '来源', minWidth: 120, render: item => <SourceBadge source={item.source} /> },
    ]} />
    <section className="mutation-stack"><MutationPanel title="新建检测档案" path="/inspections" fields={inspectionCreateFields} buildPayload={buildInspectionPayload} impact="新增待复核检测档案" enabled={canInspect} onSuccess={onRefresh} /><div className="boundary-note"><strong>检测报告文件上传暂未启用</strong><p>正确流程应直接上传 PDF、JPG 或 PNG 报告。当前服务器还没有配置文件存储与病毒隔离扫描，所以系统暂不接收文件内容，也不会再要求你手工填写JSON、文件名或哈希。完成文件安全链路后将在这里开放上传。</p></div></section></section>
}

export function IngressPage({ messages, onDetail, stationId }: { messages: AdminSnapshot['ingressMessages']; onDetail: (detail: Detail) => void; stationId?: string }) {
  const [cursor, setCursor] = useState<string | null>(null)
  const [previous, setPrevious] = useState<Array<string | null>>([])
  const [result, setResult] = useState<{ cursor: string | null; rows: IngressMessage[]; next: string | null } | null>(null)
  const [loading, setLoading] = useState(false), [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (adminApi.mode !== 'api' || !stationId) return
    const controller = new AbortController()
    let active = true, inFlight = false
    const load = async () => {
      if (inFlight || document.visibilityState === 'hidden') return
      inFlight = true
      setLoading(true)
      try {
        const query = new URLSearchParams({ station_id: stationId, limit: '20' })
        if (cursor) query.set('cursor', cursor)
        const page = await adminApi.readPage<Record<string, unknown>[]>(`/ingest/messages?${query}`,controller.signal)
        if (!Array.isArray(page.data) || page.data.some(row => row.station_id !== stationId)) throw new Error('接入消息的基地归属无法确认，请重新读取。')
        if (active) {
          setResult({ cursor, rows: page.data.map(mapIngressMessage), next: page.nextCursor })
          setError('')
        }
      } catch (reason) {
        if (active) {
          if (reason && typeof reason === 'object' && 'status' in reason && [401, 403, 404].includes(Number(reason.status))) setResult(null)
          setError(uiError(reason, '接入消息暂时无法读取，请重试。'))
        }
      } finally {
        inFlight = false
        if (active) setLoading(false)
      }
    }
    void load()
    const timer = window.setInterval(() => { void load() }, snapshotRefreshMs)
    return () => { active = false; controller.abort(); window.clearInterval(timer) }
  }, [stationId, cursor, attempt])
  const current = result?.cursor === cursor ? result : null
  const rows = adminApi.mode === 'api' ? current?.rows ?? [] : messages

  // 刷新与分页放在标题下方（GovList 的 controls），不再压在标题上面
  const controls = <>{adminApi.mode === 'api' && <Toolbar label="接入消息分页">
    <Button disabled={loading || !stationId} onClick={() => setAttempt(value => value + 1)}>刷新消息</Button>
    <span role="status" className="gov-count">{loading || stationId && !current && !error ? '正在读取本基地消息…' : current ? `本页 ${rows.length} 条` : error ? '读取失败' : '请选择基地'}</span>
    <Button disabled={loading || !previous.length} onClick={() => { setCursor(previous[previous.length - 1]); setPrevious(items => items.slice(0, -1)) }}>上一页</Button>
    <span className="gov-count">第 {previous.length + 1} 页</span>
    <Button disabled={loading || !current?.next} onClick={() => { setPrevious(items => [...items, cursor]); setCursor(current!.next) }}>下一页</Button>
  </Toolbar>}{error && <p role="alert" className="gov-note gov-note--error">{error} <Button size="sm" variant="text" disabled={loading} onClick={() => setAttempt(value => value + 1)}>重试读取</Button></p>}</>
  return <><GovList title="接入消息与拒绝" controls={controls} loading={adminApi.mode === 'api' && !current && (loading || !error)} source={sourceSummary(rows)} intro="只读显示已接收与被拒绝的接入事实及稳定原因码；不包含原始凭证或报文密钥。" columns={[{ title: '消息', minWidth: 200 }, { title: '网关' }, { title: '接收时间', minWidth: 170 }, { title: '结果', minWidth: 110 }, { title: '原因码', minWidth: 180 }, { title: '来源', minWidth: 120 }]} rows={rows.map((item) => [<RowLink id={String(item.id ?? '—')} onClick={() => onDetail({ title: '接入消息', subtitle: item.id, facts: [['基地', item.stationCode], ['网关', item.gateway], ['接收时间', item.receivedAt], ['结果', item.outcome], ['原因码', item.reasonCode], ['来源', sourceLabel(item.source)]], note: '拒绝记录是安全证据；此页面不提供重新投递或绕过隔离的操作。' })}>{abbreviateIdentifier(String(item.id ?? '—'))}</RowLink>, item.gateway, <TimeText className="gov-time" value={item.receivedAt} />, <StatusPill>{item.outcome}</StatusPill>, <code>{item.reasonCode}</code>, <SourceBadge source={item.source} />])} /></>
}

export function CorrectionPage({ corrections, roles, onRefresh, onDetail }: { corrections: AdminSnapshot['telemetryCorrections']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const canReview = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'REVIEWER'])
  return <><GovList title="遥测更正申请" source={sourceSummary(corrections)} intro="更正是追加式申请：原始遥测永远保留，发起人与审批人必须不同。" columns={[{ title: '申请' }, { title: '原始记录' }, { title: '原值' }, { title: '建议值' }, { title: '状态' }, { title: '来源' }]} rows={corrections.map((item) => [<RowLink ariaLabel={item.id} id={String(item.id ?? '—')} sub={<>版本 {item.version ?? '待提供'}</>} onClick={() => onDetail({ title: '遥测更正申请', subtitle: item.id, facts: [['基地', item.stationCode], ['原始记录', item.telemetryId], ['不可覆盖的原值', item.originalValue], ['建议校正值', item.proposedValue], ['依据', item.reason], ['申请人', item.applicant], ['状态', item.status], ['版本', String(item.version ?? '待提供')], ['来源', sourceLabel(item.source)]], note: '确认流程：冻结原始事实与证据 → 不同人员复核 → 管理服务 追加更正链。前端不会将建议值写回原值。' })}>{abbreviateIdentifier(String(item.id ?? '—'))}</RowLink>, item.telemetryId, item.originalValue, item.proposedValue, <StatusPill>{item.status}</StatusPill>, <SourceBadge source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="新建遥测更正申请" path="/telemetry-corrections" fields={[{ name: 'observation_event_id', label: '原始观测 ID', required: true }, { name: 'correction_type', label: '更正类型', kind: 'select', required: true, options: ['INVALIDATE', 'RECLASSIFY_QUALITY', 'REPLACE_DISPLAY_VALUE'] }, { name: 'replacement_quality', label: '替代质量', kind: 'select', options: ['GOOD', 'SUSPECT', 'BAD', 'MISSING'] }, { name: 'corrected_value', label: '展示替代值' }, { name: 'reason', label: '原因', required: true }, { name: 'evidence_hash', label: '证据哈希（64位十六进制）', required: true }, { name: 'supersedes_correction_id', label: '替代的更正 ID' }, { name: 'base_version', label: '原始版本', kind: 'number', required: true }]} highRisk impact="追加更正层，不覆盖 TDengine 原始值" enabled={canReview} onSuccess={onRefresh} />{corrections.map((item) => <div key={`correction-${item.id}`} className="mutation-pair"><MutationPanel title={`审核 ${item.id}`} path={`/telemetry-corrections/${item.id}/review`} method="POST" version={item.version} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVED', 'REJECTED'] }, { name: 'payload_hash', label: '内容校验码（64位）', required: true }, { name: 'object_hash', label: '对象校验码（64位）', required: true }, { name: 'scope_hash', label: '范围校验码（64位）', required: true }, { name: 'leaf_hash', label: '记录校验码（64位）', required: true }]} highRisk impact={`审核 ${item.id} 的更正层是否生效`} enabled={canReview} onSuccess={onRefresh} /><MutationPanel title={`撤销 ${item.id}`} path={`/telemetry-corrections/${item.id}/revoke`} version={item.version} fields={[{ name: 'reason', label: '撤销原因', required: true }, { name: 'evidence_hash', label: '证据哈希（64位十六进制）', required: true }]} highRisk impact={`撤销 ${item.id} 当前有效更正叶子`} enabled={canReview} onSuccess={onRefresh} /></div>)}</section></>
}


export function ProtocolPage({ metrics, changes, roles, onRefresh, onDetail }: { metrics: AdminSnapshot['protocolMetrics']; changes: AdminSnapshot['protocolChanges']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  roles = roles ?? contextRoles
  const canChange = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'REVIEWER'])
  return <section className="page-section"><PageHeader title="协议指标与变更" description="指标编码和协议变更均需版本、影响范围与审批证据；前端不修改运行中协议。" actions={<SourceBadge source={sourceSummary(metrics)} />} /><GovList title="已登记指标" source={sourceSummary(metrics)} intro="编码只读，变更不会改写历史遥测的解释上下文。" columns={[{ title: '指标编码' }, { title: '名称' }, { title: '单位' }, { title: '协议版本' }, { title: '状态' }, { title: '来源' }]} rows={metrics.map((item) => [<RowLink id={String(item.code ?? '—')} onClick={() => onDetail({ title: item.name, subtitle: item.code, facts: [['单位', item.unit], ['当前版本', item.version], ['状态', item.status], ['来源', sourceLabel(item.source)]], note: '协议指标由受控版本发布。历史数据继续关联采集时的协议版本。' })}>{abbreviateIdentifier(String(item.code ?? '—'))}</RowLink>, item.name, item.unit, item.version, <StatusPill>{item.status}</StatusPill>, <SourceBadge source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="提交协议指标变更申请" path="/metric-change-requests" fields={[{ name: 'action', label: '变更动作', kind: 'select', required: true, options: ['ADD', 'CHANGE', 'DEPRECATE'] }, { name: 'code', label: '指标编码', kind: 'number', required: true }, { name: 'direction_domain', label: '数据方向', kind: 'select', required: true, options: ['DISPLAY', 'CONTROL', 'STATION_REPORT', 'TERMINAL_REPORT'] }, { name: 'name', label: '名称', required: true }, { name: 'unit', label: '单位' }, { name: 'value_type', label: '值类型', required: true }, { name: 'recommended_interval_seconds', label: '推荐采样秒', kind: 'number' }, { name: 'display_interval_seconds', label: '展示刷新秒', kind: 'number' }, { name: 'valid_min', label: '最小值', kind: 'number' }, { name: 'valid_max', label: '最大值', kind: 'number' }, { name: 'allowed_station_types', label: '适用基地类型列表', kind: 'json', placeholder: '["AQUACULTURE"]' }, { name: 'registry_status', label: '注册状态', required: true }, { name: 'protocol_version', label: '协议版本', required: true }, { name: 'metadata', label: '附加信息', kind: 'json', placeholder: '{}' }, { name: 'source_document_ref', label: '资料引用', required: true }, { name: 'compatibility_plan', label: '兼容计划' }, { name: 'base_version', label: '基线版本', kind: 'number', required: true }]} highRisk impact="通过双人复核变更受控协议指标目录" enabled={canChange} onSuccess={onRefresh} /></section><GovList title="协议变更申请" source={sourceSummary(changes)} intro="仅展示申请和证据，批准流程必须由不同人员在服务端完成。" columns={[{ title: '申请' }, { title: '版本变化' }, { title: '状态' }, { title: '来源' }]} rows={changes.map((item) => [<RowLink id={String(item.id ?? '—')} sub={abbreviateIdentifier(String(item.id ?? '—'))} onClick={() => onDetail({ title: item.title, subtitle: item.id, facts: [['范围', item.stationCode ?? '全局'], ['原版本', item.fromVersion], ['目标版本', item.toVersion], ['状态', item.status], ['对象版本', String(item.version ?? '待提供')], ['来源', sourceLabel(item.source)]], note: '确认流程：提交影响评估 → 冻结协议草案和兼容性证据 → 双人审批 → 受控发布。不会从前端直接生效。' })}>{item.title}</RowLink>, `${item.fromVersion} → ${item.toVersion}`, <StatusPill>{item.status}</StatusPill>, <SourceBadge source={item.source} />])} /><section className="mutation-stack">{changes.map((item) => <div key={`protocol-${item.id}`} className="mutation-pair"><MutationPanel title={`审核 ${item.id}`} path={`/metric-change-requests/${item.id}/review`} version={item.version} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVED', 'REJECTED'] }, { name: 'payload_hash', label: '内容校验码（64位）', required: true }, { name: 'object_hash', label: '对象校验码（64位）', required: true }, { name: 'scope_hash', label: '范围校验码（64位）', required: true }, { name: 'base_version', label: '基线版本', kind: 'number', required: true }]} highRisk impact={`审核 ${item.id} 的协议变更`} enabled={canChange} onSuccess={onRefresh} /><MutationPanel title={`应用 ${item.id}`} path={`/metric-change-requests/${item.id}/apply`} version={item.version} fields={[{ name: 'payload_hash', label: '内容校验码（64位）', required: true }, { name: 'object_hash', label: '对象校验码（64位）', required: true }, { name: 'scope_hash', label: '范围校验码（64位）', required: true }]} highRisk impact={`应用 ${item.id} 到协议目录；不执行数据库结构变更`} enabled={canRole(roles, ['PLATFORM_SUPER_ADMIN'])} onSuccess={onRefresh} /></div>)}</section></section>
}

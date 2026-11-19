// 系统健康 / 备份恢复与外部对接 / 系统审计：清透数据版。
// 行为与 App.tsx 中旧的 ListPage 写法逐项一致（搜索范围、每页 20 条、空状态文案、详情抽屉内容、导出任务读取）；
// 只换标记与样式。导出任务面板沿用共用的 MutationPanel（governanceShared），写操作逻辑不复制。
import { useState, type ReactNode } from 'react'
import { adminApi } from '../api'
import Identifier from '../Identifier'
import { abbreviateIdentifier, isOpaqueIdentifier } from '../identifierText'
import { Button, PageHeader, Pill, Table, TextField, Toolbar, type TableColumn } from '../design'
import { statusTone } from '../statusTone'
import { sourceLabel, uiText } from '../uiText'
import { uiError } from '../uiError'
import type { AdminJob, AdminSnapshot } from '../types'
import { MutationPanel, canRole, sourceSummary } from '../governanceShared'
import { TimeText } from '../timeText'
import './system-pages.css'

export type SystemDetail = { title: string; subtitle: string; facts: Array<[string, string]>; note?: string }
const PAGE_SIZE = 20

function SourcePill({ source }: { source: string }) {
  const title = source === 'TEST_GENERATOR' ? '当前界面使用测试生成数据，并非现场设备接入' : source === 'ADMIN_MANAGED' ? '记录由管理后台建档，现场传感器数据尚未验收' : `数据来源：${sourceLabel(source)}`
  return <Pill tone="neutral" dot={false} title={title}>{sourceLabel(source)}</Pill>
}
function StatusPill({ value }: { value: string }) {
  const label = uiText(value)
  return <Pill tone={statusTone(label)}>{label}</Pill>
}
/** 数据驱动的文字：换行不裁切；不透明编号走 Identifier（与旧 ListPage 一致）。 */
function Text({ value, label }: { value: string; label: string }) {
  return isOpaqueIdentifier(value) ? <Identifier value={value} label={label} /> : <span className="sys-wrap">{value}</span>
}
/** 时间列：短格式（11-20 02:57:59），完整时间在悬停提示里，列宽固定不再压进相邻列。 */
const Time = ({ value }: { value: string }) => <TimeText className="sys-time" value={value} />

/** 旧 ListPage 的清透数据版：标题 + 来源、搜索、计数、表格、分页。 */
function SystemList<T>({ title, intro, source, columns, rows, rowKey, searchText, children }: { title: string; intro?: string; source: string; columns: TableColumn<T>[]; rows: T[]; rowKey: (row: T, index: number) => string; searchText: (row: T) => string; children?: ReactNode }) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const filtered = rows.filter(row => searchText(row).toLocaleLowerCase().includes(query.toLocaleLowerCase()))
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const current = Math.min(page, pages - 1)
  return <section className="sys-page">
    <PageHeader title={title} description={intro} actions={<SourcePill source={source} />} />
    <Toolbar label={`${title}筛选`} end={<span className="sys-count" role="status">{`${query ? '本次加载匹配 ' : '已加载 '}${filtered.length} 条`}</span>}>
      <TextField label={`搜索${title}`} aria-label={`搜索${title}`} placeholder="名称、状态或编号" value={query} onChange={event => { setQuery(event.target.value); setPage(0) }} />
      {query && <Button onClick={() => { setQuery(''); setPage(0) }}>清除搜索</Button>}
    </Toolbar>
    <Table label={title} columns={columns} rows={filtered.slice(current * PAGE_SIZE, current * PAGE_SIZE + PAGE_SIZE)} rowKey={rowKey} emptyText={query ? '没有匹配结果，请调整搜索条件。' : '当前范围暂无记录。'} />
    {pages > 1 && <div className="sys-pagination"><Button disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</Button><span className="sys-count">{`第 ${current + 1}/${pages} 页`}</span><Button disabled={current === pages - 1} onClick={() => setPage(current + 1)}>下一页</Button></div>}
    {children}
  </section>
}

export function HealthPage({ health }: { health: AdminSnapshot['systemHealth'] }) {
  type Row = AdminSnapshot['systemHealth'][number]
  const columns: TableColumn<Row>[] = [
    { key: 'component', title: '组件', minWidth: 160, render: row => <Text value={row.component} label="组件" /> },
    { key: 'status', title: '状态', width: 120, render: row => <StatusPill value={row.status} /> },
    { key: 'checkedAt', title: '检查时间', width: 180, render: row => <Time value={row.checkedAt} /> },
    { key: 'evidence', title: '证据', minWidth: 240, render: row => <Text value={row.evidence} label="证据" /> },
    { key: 'source', title: '来源', width: 140, render: row => <SourcePill source={row.source} /> },
  ]
  return <SystemList title="系统健康" source={sourceSummary(health)} intro="健康状态只作为管理观察；演示快照不构成生产可用性、备份成功或真实设备在线证明。" columns={columns} rows={health} rowKey={(row, index) => `${row.component}-${index}`}
    searchText={row => [row.component, uiText(row.status), row.checkedAt, row.evidence, sourceLabel(row.source)].join(' ')} />
}

/** 操作人：审计记录里只有账号编号，能在账号列表里找到就显示“姓名（登录名）”，找不到时不显示截断的编号。 */
export function auditActorName(actor: string, users: AdminSnapshot['identityUsers'] = []): string {
  const user = users.find(item => item.id === actor)
  if (user) {
    const name = user.name.trim(), login = user.login.trim()
    if (name && login && name !== login) return `${name}（${login}）`
    if (name || login) return name || login
  }
  return isOpaqueIdentifier(actor) ? '未识别账号' : actor || '系统'
}

export function AuditPage({ audit, users }: { audit: AdminSnapshot['audit']; users?: AdminSnapshot['identityUsers'] }) {
  type Row = AdminSnapshot['audit'][number]
  const columns: TableColumn<Row>[] = [
    { key: 'at', title: '时间', width: 180, render: row => <Time value={row.at} /> },
    { key: 'action', title: '操作', minWidth: 160, render: row => <Text value={uiText(row.action)} label="操作" /> },
    { key: 'actor', title: '操作人', minWidth: 140, render: row => <span className="sys-wrap" title={auditActorName(row.actor, users) === row.actor ? undefined : row.actor}>{auditActorName(row.actor, users)}</span> },
    { key: 'target', title: '对象', minWidth: 200, render: row => <Text value={row.target} label="对象" /> },
    { key: 'result', title: '结果', width: 120, render: row => <StatusPill value={row.result} /> },
    { key: 'source', title: '来源', width: 140, render: row => <SourcePill source={row.source} /> },
  ]
  return <SystemList title="系统审计" source={sourceSummary(audit)} columns={columns} rows={audit} rowKey={(row, index) => `${row.id}-${index}`}
    searchText={row => [row.at, uiText(row.action), row.actor, auditActorName(row.actor, users), row.target, uiText(row.result), sourceLabel(row.source)].join(' ')} />
}

export function RecoveryPage({ items, jobs, roles, onRefresh, onDetail }: { items: AdminSnapshot['recoveryIntegrations']; jobs: AdminJob[]; roles: string[]; onRefresh: () => void; onDetail: (detail: SystemDetail) => void }) {
  const canExport = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'AUDITOR'])
  type Row = AdminSnapshot['recoveryIntegrations'][number]
  const columns: TableColumn<Row>[] = [
    { key: 'type', title: '类型', minWidth: 200, render: item => <span className="sys-identified"><button type="button" className="sys-row-link" onClick={() => onDetail({ title: item.type, subtitle: item.id, facts: [['对象', item.target], ['状态', item.status], ['检查时间', item.checkedAt], ['来源', sourceLabel(item.source)]], note: '高风险流程：申请 → 隔离环境/恢复点证据 → 人工确认 → 管理服务 执行并审计。此页面没有恢复、导出密钥或连通生产设备的按钮。' })}><span>{item.type}</span><small title={String(item.id ?? '—')}>{abbreviateIdentifier(String(item.id ?? '—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id ?? '—')} /></span> },
    { key: 'target', title: '对象', minWidth: 200, render: item => <Text value={item.target} label="对象" /> },
    { key: 'status', title: '状态', width: 120, render: item => <StatusPill value={item.status} /> },
    { key: 'checkedAt', title: '检查时间', width: 180, render: item => <Time value={item.checkedAt} /> },
    { key: 'source', title: '来源', width: 140, render: item => <SourcePill source={item.source} /> },
  ]
  const openJob = (job: AdminJob) => {
    void adminApi.read<Record<string, unknown>>(`/system/jobs/${job.id}`).then(detail => onDetail({ title: '任务详情', subtitle: job.id, facts: [['类型', job.type], ['状态', String(detail.status ?? job.status)], ['输入哈希', String(detail.input_hash ?? '未提供')], ['版本', String(detail.version ?? job.version ?? '待提供')], ['来源', sourceLabel(job.source)]], note: '任务详情只展示服务端返回的受控摘要；不会下载永久密钥或直接执行恢复。' }))
      .catch(reason => onDetail({ title: '任务详情读取失败', subtitle: job.id, facts: [['错误', uiError(reason, '暂时无法读取任务，请重试。')]], note: '请检查当前账户的任务读取权限。' }))
  }
  const jobColumns: TableColumn<AdminJob>[] = [
    { key: 'id', title: '任务', minWidth: 180, render: job => <code className="sys-code"><Identifier value={String(job.id ?? '—')} /></code> },
    { key: 'type', title: '类型', minWidth: 140, render: job => <Text value={job.type} label="类型" /> },
    { key: 'status', title: '状态', width: 120, render: job => <StatusPill value={job.status} /> },
    { key: 'createdAt', title: '创建时间', width: 180, render: job => <Time value={job.createdAt} /> },
    { key: 'source', title: '来源', width: 140, render: job => <SourcePill source={job.source} /> },
    { key: 'action', title: '操作', width: 120, render: job => <Button size="sm" onClick={() => openJob(job)}>查看详情</Button> },
  ]
  return <SystemList title="备份恢复与外部对接" source={sourceSummary(items)} intro="只读展示验证证据；导出只能创建候选任务，恢复、凭证轮换或外部连接仍须独立审批。" columns={columns} rows={items} rowKey={(row, index) => `${row.id}-${index}`}
    searchText={item => [item.type, item.id, item.target, uiText(item.status), item.checkedAt, sourceLabel(item.source)].join(' ')}>
    <section className="mutation-stack"><MutationPanel title="创建审计/确权证据导出任务" path="/audit-exports" fields={[{ name: 'export_kind', label: '导出类型', kind: 'select', required: true, options: ['AUDIT', 'CREDIT_EVIDENCE'] }, { name: 'organization_id', label: '组织 ID', required: true }, { name: 'station_id', label: '基地 ID' }, { name: 'time_from', label: '开始时间（带时区）', required: true, placeholder: '2026-09-01T00:00:00+00:00' }, { name: 'time_to', label: '结束时间（带时区）', required: true, placeholder: '2026-09-02T00:00:00+00:00' }]} highRisk impact="创建带范围和时间窗的候选导出任务" enabled={canExport} onSuccess={onRefresh} /></section>
    <section className="sys-stack" aria-labelledby="sys-jobs-title">
      <h2 id="sys-jobs-title" className="sys-section-title">导出任务状态</h2>
      <Table label="导出任务状态" columns={jobColumns} rows={jobs} rowKey={(job, index) => `${job.id}-${index}`} emptyText="暂无导出任务。" />
    </section>
  </SystemList>
}

// 系统健康 / 备份恢复与外部对接 / 系统审计：清透数据版。
// 审计会一直涨，按页码向后端取；导出任务一次读全，在网页里筛、排、翻页。导出任务面板沿用共用的 MutationPanel（governanceShared），写操作逻辑不复制。
import { adminApi } from '../api'
import { mapAuditEvent } from '../api/http'
import { baseLabel } from '../baseLabels'
import Identifier from '../Identifier'
import { abbreviateIdentifier, isOpaqueIdentifier } from '../identifierText'
import { Button, ListFrame, PageHeader, Pill, Table, timeValue, useListView, useServerList, type TableColumn } from '../design'
import { dayParams } from '../farmList'
import { statusTone } from '../statusTone'
import { sourceLabel, uiText } from '../uiText'
import { uiError } from '../uiError'
import type { AdminJob, AdminSnapshot } from '../types'
import { MutationPanel, canRole, sourceSummary } from '../governanceShared'
import { TimeText } from '../timeText'
import './system-pages.css'

export type SystemDetail = { title: string; subtitle: string; facts: Array<[string, string]>; note?: string }

function SourcePill({ source }: { source: string }) {
  const title = source === 'TEST_GENERATOR' ? '当前界面使用测试生成数据，并非现场设备接入' : source === 'ADMIN_MANAGED' ? '记录由管理后台建档，现场传感器数据尚未验收' : `数据来源：${sourceLabel(source)}`
  return <Pill tone="neutral" dot={false} title={title}>{sourceLabel(source)}</Pill>
}
function StatusPill({ value }: { value: string }) {
  const label = uiText(value)
  return <Pill tone={statusTone(label)}>{label}</Pill>
}
/** 数据驱动的文字：换行不裁切；不透明编号走 Identifier。 */
function Text({ value, label }: { value: string; label: string }) {
  return isOpaqueIdentifier(value) ? <Identifier value={value} label={label} /> : <span className="sys-wrap">{value}</span>
}
/** 时间列：短格式（11-20 02:57:59），完整时间在悬停提示里，列宽固定不再压进相邻列。 */
const Time = ({ value }: { value: string }) => <TimeText className="sys-time" value={value} />

/** 组件就这几个，一眼看完，不摆搜索和翻页。 */
export function HealthPage({ health }: { health: AdminSnapshot['systemHealth'] }) {
  type Row = AdminSnapshot['systemHealth'][number]
  const columns: TableColumn<Row>[] = [
    { key: 'component', title: '组件', minWidth: 160, render: row => <Text value={row.component} label="组件" /> },
    { key: 'status', title: '状态', width: 120, render: row => <StatusPill value={row.status} /> },
    { key: 'checkedAt', title: '检查时间', width: 180, render: row => <Time value={row.checkedAt} /> },
    { key: 'evidence', title: '证据', minWidth: 240, render: row => <Text value={row.evidence} label="证据" /> },
    { key: 'source', title: '来源', width: 140, render: row => <SourcePill source={row.source} /> },
  ]
  return <section className="sys-page">
    <PageHeader title="系统健康" description="健康状态只作为管理观察；演示快照不构成生产可用性、备份成功或真实设备在线证明。" actions={<SourcePill source={sourceSummary(health)} />} />
    <Table label="系统健康" columns={columns} rows={health} rowKey={(row, index) => `${row.component}-${index}`} emptyText="当前范围暂无记录。" />
  </section>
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

/** 常查的操作 → 中文；没列到的照原样显示操作代码。 */
const auditActions: Record<string, string> = {
  'auth.login': '密码登录', 'auth.phone.login': '短信登录', 'auth.qr.login': '扫码登录', 'auth.logout': '退出登录', 'auth.session.create': '建立登录会话', 'auth.session.resolve': '核对登录会话', 'auth.session.revoke_others': '退出其他设备', 'auth.session.revoke_all': '退出全部设备', 'auth.password.change': '修改密码', 'auth.password.set': '设置密码', 'auth.mfa.verify': '二次验证', 'auth.mfa.recovery.verify': '用恢复码验证',
  'iam.role.assign': '授予角色', 'iam.function_permissions.replace': '修改功能权限', 'iam.company_permission_owner.replace': '更换公司最高权限人', 'iam.user.read': '查看账号',
  'scope.read': '查看范围外资料', 'scope.write': '修改范围外资料', 'request.origin': '来源不符的请求', 'request.csrf': '校验不符的请求', 'request.validation': '填写不合规的请求',
  'organization.open': '开通公司', 'organization.create': '新建公司', 'organization.update': '修改公司', 'organization.transition': '启用或停用公司', 'station.create': '新建基地', 'station.update': '修改基地', 'station.transition': '启用或停用基地',
  'gateway.create': '新建网关', 'gateway.update': '修改网关', 'gateway.activate': '激活网关', 'gateway.quarantine': '隔离网关', 'gateway.revoke': '撤销网关', 'sensor.create': '新建传感器', 'sensor.update': '修改传感器', 'sensor.transition': '变更传感器状态', 'sensor.calibrate': '传感器标定',
  'batch.create': '新建批次', 'batch.update': '修改批次', 'batch.transition': '变更批次状态', 'batch.cancel': '取消批次', 'inspection.create': '新建检测档案', 'inspection.finalize': '检测档案定稿', 'inspection.revise': '修订检测档案', 'inspection.cancel': '取消检测档案',
  'change_request.review': '审核申请', 'change_request.apply': '应用申请', 'metric.change.create': '申请指标变更', 'metric.change.review': '审核指标变更', 'metric.change.apply': '应用指标变更', 'telemetry.correct.create': '申请遥测更正', 'telemetry.correct.review': '审核遥测更正', 'telemetry.correct.revoke': '撤销遥测更正',
  'alert.ack': '确认安全事件', 'alert.resolve': '处置安全事件', 'alert.suppress': '抑制安全事件', 'audit.export.create': '导出审计', 'audit.read': '查看审计', 'billing.order.create': '新建收费单', 'billing.order.confirm': '确认收费单',
}
const auditResults: Record<string, string> = { SUCCESS: '成功', RECORDED: '已记录', DENIED: '拒绝', FAILED: '失败', CONFLICT: '冲突', RATE_LIMITED: '太频繁', CHALLENGE: '待二次验证' }
const optionsOf = (names: Record<string, string>) => Object.entries(names).map(([value, label]) => ({ value, label }))

/** 审计记录里只存账号编号：按姓名或登录名搜时换成那个账号的编号；对上好几个人就不猜。 */
export function auditSearch(word: string, users: AdminSnapshot['identityUsers'] = []): { q: string; people: number } {
  const wanted = word.trim().toLowerCase()
  if (!wanted) return { q: '', people: 0 }
  const exact = users.filter(user => [user.name, user.login].some(name => name.trim().toLowerCase() === wanted))
  // 英文、数字多半是在找对象或编号，只认完整登录名；中文按姓名的一部分找
  const found = exact.length ? exact : /[\u3400-\u9fff]/.test(wanted) ? users.filter(user => user.name.toLowerCase().includes(wanted)) : []
  return { q: found.length === 1 ? found[0].id : word, people: found.length }
}

export function AuditPage({ audit, users, stations = [] }: { /** 演示数据；在线时本页自己按页码读 */ audit: AdminSnapshot['audit']; users?: AdminSnapshot['identityUsers']; stations?: AdminSnapshot['stations'] }) {
  type Row = AdminSnapshot['audit'][number]
  const names = new Map(stations.map(station => [station.id ?? station.code, baseLabel(station, stations)]))
  const list = useServerList({
    id: 'system.audit', every: 60_000,
    load: async ({ q, filters, sort, limit, offset, signal }) => {
      if (adminApi.mode !== 'api') return { items: audit.slice(offset, offset + limit), total: audit.length }
      const { time, ...rest } = filters
      const query = new URLSearchParams({ limit: String(limit), offset: String(offset) })
      for (const [key, value] of Object.entries({ ...rest, ...dayParams(time), q: auditSearch(q, users).q })) if (value) query.set(key, value)
      if (sort?.dir === 'asc') query.set('oldest_first', 'true')
      const page = await adminApi.readPage<Record<string, unknown>[]>(`/audit-logs?${query}`, signal)
      if (!Array.isArray(page.data)) throw new Error('审计记录读取不完整，请重试。')
      return { items: page.data.map(row => mapAuditEvent(row)), total: page.total, has_more: page.data.length === limit }
    },
    filters: {
      ...(stations.length > 1 ? { station_id: { all: '全部基地', options: [...names].map(([value, label]) => ({ value, label })) } } : {}),
      action: { all: '全部操作', options: optionsOf(auditActions) },
      result: { all: '全部结果', options: optionsOf(auditResults) },
      time: { all: '全部时间', kind: 'time' },
    },
    sorts: { at: { label: '时间', first: 'desc' } }, sort: { key: 'at', dir: 'desc' },
    message: reason => uiError(reason, '审计记录暂时无法读取，请重试。'),
  })
  const { people } = auditSearch(list.query, users)
  const columns: TableColumn<Row>[] = [
    { key: 'at', title: '时间', width: 180, render: row => <Time value={row.at} /> },
    { key: 'action', title: '操作', minWidth: 160, render: row => <Text value={auditActions[row.action] ?? uiText(row.action)} label="操作" /> },
    { key: 'actor', title: '操作人', minWidth: 140, render: row => <span className="sys-wrap" title={auditActorName(row.actor, users) === row.actor ? undefined : row.actor}>{auditActorName(row.actor, users)}</span> },
    { key: 'target', title: '对象', minWidth: 200, render: row => <Text value={names.get(row.target) ?? row.target} label="对象" /> },
    { key: 'result', title: '结果', width: 120, render: row => <StatusPill value={auditResults[row.result] ?? row.result} /> },
    { key: 'source', title: '来源', width: 140, render: row => <SourcePill source={row.source} /> },
  ]
  return <section className="sys-page">
    <PageHeader title="系统审计" actions={<SourcePill source={sourceSummary(list.rows)} />} />
    <ListFrame list={list} label="系统审计" search="操作人、对象" empty="当前范围暂无记录。" tools={people > 1 && <span className="sys-count">{`有 ${people} 个人对得上，请写全名`}</span>}>
      <Table label="系统审计" columns={columns} rows={list.rows} rowKey={(row, index) => `${row.id}-${index}`} list={list} />
    </ListFrame>
  </section>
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
    { key: 'type', title: '类型', minWidth: 140, render: job => <Text value={uiText(job.type)} label="类型" /> },
    { key: 'status', title: '状态', width: 120, render: job => <StatusPill value={job.status} /> },
    { key: 'createdAt', title: '创建时间', width: 180, render: job => <Time value={job.createdAt} /> },
    { key: 'source', title: '来源', width: 140, render: job => <SourcePill source={job.source} /> },
    { key: 'action', title: '操作', width: 120, render: job => <Button size="sm" onClick={() => openJob(job)}>查看详情</Button> },
  ]
  const list = useListView(jobs, {
    id: 'system.jobs',
    text: job => [job.id, job.type, uiText(job.type)],
    filters: { status: { all: '全部状态', of: job => uiText(job.status) }, time: { all: '全部时间', kind: 'time', of: job => job.createdAt } },
    sorts: { createdAt: { label: '创建时间', of: job => timeValue(job.createdAt), first: 'desc' } }, sort: { key: 'createdAt', dir: 'desc' },
  })
  return <section className="sys-page">
    <PageHeader title="备份恢复与外部对接" description="只读展示验证证据；导出只能创建候选任务，恢复、凭证轮换或外部连接仍须独立审批。" actions={<SourcePill source={sourceSummary(items)} />} />
    <Table label="备份恢复与外部对接" columns={columns} rows={items} rowKey={(row, index) => `${row.id}-${index}`} emptyText="当前范围暂无记录。" />
    <section className="mutation-stack"><MutationPanel title="创建审计/确权证据导出任务" path="/audit-exports" fields={[{ name: 'export_kind', label: '导出类型', kind: 'select', required: true, options: ['AUDIT', 'CREDIT_EVIDENCE'] }, { name: 'organization_id', label: '组织 ID', required: true }, { name: 'station_id', label: '基地 ID' }, { name: 'time_from', label: '开始时间（带时区）', required: true, placeholder: '2026-09-01T00:00:00+00:00' }, { name: 'time_to', label: '结束时间（带时区）', required: true, placeholder: '2026-09-02T00:00:00+00:00' }]} highRisk impact="创建带范围和时间窗的候选导出任务" enabled={canExport} onSuccess={onRefresh} /></section>
    <section className="sys-stack" aria-labelledby="sys-jobs-title">
      <h2 id="sys-jobs-title" className="sys-section-title">导出任务状态</h2>
      <ListFrame list={list} label="导出任务" search="任务编号、类型" empty="暂无导出任务。">
        <Table label="导出任务状态" columns={jobColumns} rows={list.rows} rowKey={(job, index) => `${job.id}-${index}`} list={list} />
      </ListFrame>
    </section>
  </section>
}

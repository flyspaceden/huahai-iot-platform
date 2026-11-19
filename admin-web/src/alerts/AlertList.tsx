// 预警列表：顶部三个计数（进行中 / 处理中 / 今日已恢复）+ 分段切换；每行严重度色条 + 塘·指标 + 当前值/阈值 + 持续 + 状态 + 主按钮。
// 点开右侧抽屉看详情与处理。每 60 秒自动刷新（标签页隐藏时暂停）。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, EmptyState, ErrorState, KPI, KPIGrid, Loading, PageHeader, Pill, Segmented, Select, ToastProvider, Toolbar } from '../design'
import { shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import AlertDrawer from './AlertDrawer'
import {
  alertError, alertsApi, durationText, notifyAlertsChanged, rowTone, severityLabel, stateText, valueText,
  type AlertCounts, type AlertKind, type AlertRow, type AlertStatus,
} from './api'
import './alerts.css'

const REFRESH_MS = 60_000
const statusOptions: Array<{ value: AlertStatus; label: string }> = [
  { value: 'active', label: '进行中' }, { value: 'handling', label: '处理中' }, { value: 'ended', label: '已结束' },
]
const emptyText: Record<AlertStatus, [string, string]> = {
  active: ['没有进行中的预警', '有新预警时会出现在这里，侧栏“预警列表”也会亮红点。'],
  handling: ['没有正在处理的预警', '有人点了“我来处理”或填写了处理结果、数值还没恢复的预警会出现在这里。'],
  ended: ['还没有已结束的预警', '数值恢复正常或因修改提醒设置关闭的预警会出现在这里。'],
}
const rank = (row: AlertRow) => (row.severity === 'CRITICAL' ? 0 : 1)

function AlertItem({ row, onOpen, onClaim, claiming }: { row: AlertRow; onOpen: () => void; onClaim: () => void; claiming: boolean }) {
  const tone = rowTone(row)
  const active = row.condition === 'ACTIVE'
  const meta = [
    row.station_name,
    active ? `已持续 ${durationText(row.duration_minutes)}` : row.recovered_at ? `${shortTime(row.recovered_at)} 已恢复 · 持续 ${durationText(row.duration_minutes)}` : `持续 ${durationText(row.duration_minutes)}`,
  ].filter(Boolean).join(' · ')
  return (
    <li className="alert-row" data-tone={tone}>
      <div className="alert-row__main">
        <p className="alert-row__title">{row.unit_name ?? '未关联塘'} · {row.metric_name}</p>
        <p className="alert-row__meta">{meta}</p>
      </div>
      <div className="alert-row__value">
        {row.kind === 'DEVICE' && row.last_value == null
          ? <span className="alert-row__num alert-row__num--text">离线</span>
          : <span className="alert-row__num">{valueText(row.last_value)}</span>}
        {row.unit && <span className="alert-row__unit">{row.unit}</span>}
        {row.threshold_text && <span className="alert-row__threshold">{row.threshold_text}</span>}
      </div>
      <div className="alert-row__state">
        <Pill tone={tone}>{`${severityLabel(row.severity)} · ${stateText(row)}`}</Pill>
      </div>
      <div className="alert-row__actions">
        {row.display_state === 'OPEN'
          ? <Button variant="primary" loading={claiming} onClick={onClaim}>我来处理</Button>
          : <Button onClick={onOpen}>查看</Button>}
      </div>
    </li>
  )
}

function AlertListPage({ local }: { local: boolean }) {
  const { client, companies, org, bootstrap, error, choose, permissions } = useFarmCompany(local)
  const [status, setStatus] = useState<AlertStatus>('active')
  const [unitId, setUnitId] = useState('')
  const [kind, setKind] = useState<AlertKind | ''>('')
  const [rows, setRows] = useState<AlertRow[] | null>(null)
  const [counts, setCounts] = useState<AlertCounts | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)
  const [listError, setListError] = useState('')
  const [actionError, setActionError] = useState('')
  const [more, setMore] = useState(false)
  const [claiming, setClaiming] = useState('')
  const [opened, setOpened] = useState<AlertRow | null>(null)
  const [refresh, setRefresh] = useState(0)
  const request = useRef(0)
  const canRead = permissions.has('iot.alerts.read')

  const load = useCallback(async (quiet: boolean) => {
    if (!org || !canRead) return
    const id = ++request.current
    if (!quiet) { setRows(null); setListError('') }
    try {
      const page = await alertsApi.list(client, org, { status, unit_id: unitId || undefined, kind })
      if (id !== request.current) return
      setRows([...page.items].sort((a, b) => rank(a) - rank(b)))
      setCounts(page.counts)
      setCursor(page.next_cursor)
      setListError('')
    } catch (reason) {
      if (id !== request.current) return
      if (!quiet) setListError(alertError(reason, '预警列表没有读取成功。'))
    }
  }, [client, org, canRead, status, unitId, kind])

  useEffect(() => { void load(false) }, [load, refresh])
  // 自动刷新：标签页隐藏时不读，回到前台立即读一次
  useEffect(() => {
    if (!org || !canRead) return
    const tick = () => { if (document.visibilityState !== 'hidden') void load(true) }
    const timer = window.setInterval(tick, REFRESH_MS)
    document.addEventListener('visibilitychange', tick)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick) }
  }, [org, canRead, load])
  useEffect(() => { setUnitId(''); setRows(null); setCounts(null); setOpened(null) }, [org])

  async function loadMore() {
    if (!org || !cursor) return
    setMore(true)
    try {
      const page = await alertsApi.list(client, org, { status, unit_id: unitId || undefined, kind, cursor })
      setRows(list => [...(list ?? []), ...page.items])
      setCounts(page.counts)
      setCursor(page.next_cursor)
    } catch (reason) {
      setActionError(alertError(reason, '更多预警没有读取成功。'))
    } finally { setMore(false) }
  }

  async function claim(row: AlertRow) {
    if (!org) return
    setClaiming(row.alert_id); setActionError('')
    try {
      const detail = await alertsApi.claim(client, org, row.alert_id, row.revision)
      setOpened(detail)
      notifyAlertsChanged()
    } catch (reason) {
      // 别人抢先认领：服务端返回“已由某某处理”，直接告诉用户是谁
      setActionError(alertError(reason, '没有认领成功，请刷新后再看。'))
      notifyAlertsChanged()
    } finally {
      setClaiming('')
      void load(true)
    }
  }

  const units = bootstrap?.units ?? []
  const [emptyTitle, emptyDesc] = emptyText[status]
  return (
    <section className="board alerts-page">
      <PageHeader title="预警列表" description="水质越线或设备离线时会在这里出现；点“我来处理”认领，处理完填写措施。"
        actions={org && canRead ? <Button onClick={() => setRefresh(n => n + 1)}>刷新</Button> : undefined} />
      {companies && (companies.length > 1 || (org && canRead)) && (
        <Toolbar label="筛选">
          {companies.length > 1 && (
            <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)}
              options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
          )}
          {org && canRead && units.length > 1 && (
            <Select label="塘" value={unitId} onChange={e => setUnitId(e.target.value)}
              options={[{ value: '', label: '全部塘' }, ...units.map(u => ({ value: String(u.unit_id), label: String(u.name) }))]} />
          )}
          {org && canRead && (
            <Select label="类型" value={kind} onChange={e => setKind(e.target.value as AlertKind | '')}
              options={[{ value: '', label: '全部' }, { value: 'WATER', label: '水质' }, { value: 'DEVICE', label: '设备离线' }]} />
          )}
        </Toolbar>
      )}

      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {!companies && !error && <Loading label="正在读取公司…" />}
      {companies && !companies.length && <EmptyState title="还没有加入任何公司" description="请在小程序里申请加入，或请公司负责人把你加进来。" />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" description="在上方“公司”里选一家公司后显示它的预警。" compact />}
      {org && !canRead && <EmptyState title="没有查看预警的权限" description="请联系公司负责人开通“预警”权限。" />}

      {org && canRead && (
        <>
          <KPIGrid className="alert-kpis">
            <KPI label="进行中" value={counts ? counts.active : '—'} tone={counts?.active ? 'crit' : undefined} hint="还没人处理" />
            <KPI label="处理中" value={counts ? counts.handling : '—'} tone={counts?.handling ? 'warn' : undefined} hint="有人在处理，数值未恢复" />
            <KPI label="今日已恢复" value={counts ? counts.recovered_today : '—'} tone={counts?.recovered_today ? 'ok' : undefined} />
          </KPIGrid>
          <Segmented label="预警状态" value={status} onChange={value => setStatus(value as AlertStatus)} options={statusOptions} />
          {actionError && <p className="alert-error" role="alert">{actionError}</p>}
          {listError ? <ErrorState title="没有读取成功" message={listError} onRetry={() => setRefresh(n => n + 1)} />
            : !rows ? <Loading label="正在读取预警…" />
              : !rows.length ? <EmptyState title={emptyTitle} description={emptyDesc} />
                : (
                  <>
                    <ul className="alert-list" aria-label="预警">
                      {rows.map(row => (
                        <AlertItem key={row.alert_id} row={row} claiming={claiming === row.alert_id}
                          onOpen={() => { setActionError(''); setOpened(row) }} onClaim={() => void claim(row)} />
                      ))}
                    </ul>
                    {cursor && <div className="alert-more"><Button loading={more} onClick={() => void loadMore()}>加载更多</Button></div>}
                  </>
                )}
        </>
      )}

      {opened && org && (
        <AlertDrawer client={client} org={org} alert={opened} permissions={permissions}
          onClose={() => setOpened(null)} onChanged={() => void load(true)} />
      )}
    </section>
  )
}

export default function AlertList({ local = false }: { local?: boolean }) {
  return <ToastProvider><AlertListPage local={local} /></ToastProvider>
}

// 预警列表：顶部三个计数（进行中 / 处理中 / 今日已恢复）+ 分段切换；每行严重度色条 + 塘口/地块·指标（天气预警为“基地（全基地）·灾害”） + 当前值/阈值 + 持续 + 状态 + 主按钮。
// 点开右侧抽屉看详情与处理。每 60 秒自动刷新（标签页隐藏时暂停）。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, EmptyState, ErrorState, KPI, KPIGrid, ListFrame, Loading, PageHeader, Pill, Segmented, ToastProvider, optionsByName, useServerList, type ServerQuery } from '../design'
import { farmPage } from '../farmList'
import { recordTime, shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import AlertDrawer from './AlertDrawer'
import {
  alertError, alertHeading, alertsApi, durationText, isDenied, notifyAlertsChanged, rowTone, severityLabel, stateText, valueText,
  type AlertCounts, type AlertPage, type AlertRow, type AlertStatus,
} from './api'
import '../board.css'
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

function AlertItem({ row, onOpen, onClaim, claiming }: { row: AlertRow; onOpen: () => void; onClaim: () => void; claiming: boolean }) {
  const tone = rowTone(row)
  const active = row.condition === 'ACTIVE'
  const name = alertHeading(row)
  const meta = [
    // 天气预警的标题里已经有基地名
    row.kind === 'WEATHER' ? '' : row.station_name,
    active ? `已持续 ${durationText(row.duration_minutes)}` : row.recovered_at ? `${recordTime(row.recovered_at)} 已恢复 · 持续 ${durationText(row.duration_minutes)}` : `持续 ${durationText(row.duration_minutes)}`,
  ].filter(Boolean).join(' · ')
  return (
    <li className="alert-row" data-tone={tone}>
      <div className="alert-row__main">
        <p className="alert-row__title">{name}</p>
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
        {/* 每行按钮的读屏名称带上塘口/地块和指标，便于区分 */}
        {/* 未认领的也可以先“查看”详情再决定是否认领 */}
        {row.display_state === 'OPEN' && <Button variant="primary" loading={claiming} onClick={onClaim} aria-label={`我来处理：${name}`}>我来处理</Button>}
        <Button onClick={onOpen} aria-label={`查看：${name}`}>查看</Button>
      </div>
    </li>
  )
}

function AlertListPage({ local }: { local: boolean }) {
  const { client, org, bootstrap, error, permissions, reload } = useFarmCompany(local)
  const [status, setStatus] = useState<AlertStatus>('active')
  const [actionError, setActionError] = useState('')
  const [claiming, setClaiming] = useState('')
  const [opened, setOpened] = useState<AlertRow | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [stale, setStale] = useState('')          // 自动刷新没成功时的提示
  const [denied, setDenied] = useState(false)     // 401/403 后停止自动刷新，换公司或手动刷新再开始
  // 最近一次读成功的那一页：自动刷新没成功时接着显示它，并写明是几点读到的
  const last = useRef<{ about: string; at: string; page: AlertPage } | null>(null)
  // 换状态、换条件读取时，上面三个数先留着上一次的
  const held = useRef<{ org: string; counts: AlertCounts } | null>(null)
  // 换状态时带着已选的塘口、类型等条件；换公司不带
  const carried = useRef<{ org: string; filters: Record<string, string> } | null>(null)
  const canRead = permissions.has('iot.alerts.read')
  const stations = bootstrap?.stations ?? [], units = bootstrap?.units ?? []
  const ended = status === 'ended'
  // 选了基地只列这个基地的塘口；没选时，几个基地都有的名字（1号塘）后面带上基地
  const placesIn = ({ station_id: at }: Record<string, string>) => {
    const bases = new Map(stations.map(s => [String(s.station_id), String(s.name)])), times = new Map<string, number>()
    for (const { name } of units) times.set(String(name), (times.get(String(name)) ?? 0) + 1)
    return optionsByName(units.filter(u => !at || String(u.station_id) === at).map(u => [String(u.unit_id), !at && times.get(String(u.name))! > 1 ? `${u.name}（${bases.get(String(u.station_id)) ?? '基地未命名'}）` : String(u.name)]))
  }

  const list = useServerList({
    id: 'alerts.list', scope: `${org}|${status}`, refresh, every: denied ? undefined : REFRESH_MS, off: !org || !canRead,
    initial: carried.current?.org === org ? { filters: carried.current.filters } : undefined,
    load: async (query: ServerQuery) => {
      const { signal, ...asked } = query, about = JSON.stringify([org, status, asked])
      // 默认顺序：没结束的严重在前（接口默认），已结束的最近结束在前
      const sort = query.sort ?? (ended ? { key: 'ended_at', dir: 'desc' as const } : null)
      try {
        const page = await farmPage<AlertRow>(client, client.organizationPath(org, `/alerts?status=${status}`))({ ...query, sort }) as AlertPage
        if (!signal.aborted) { last.current = { about, at: new Date().toISOString(), page }; setStale(''); setDenied(false) }
        return page
      } catch (reason) {
        if (signal.aborted) throw reason
        // 没有权限了：旧的预警和计数一条都不留
        if (isDenied(reason)) { setDenied(true); last.current = held.current = null }
        if (last.current?.about !== about) { setStale(''); throw reason }
        setStale(`自动刷新没有成功（${alertError(reason, '请稍后再试')}），计数和列表是 ${shortTime(last.current.at)} 读到的数据；点“刷新”重新读取。`)
        return last.current.page
      }
    },
    filters: {
      ...(stations.length > 1 ? { station_id: { all: '全部基地', options: optionsByName(stations.map(s => [String(s.station_id), String(s.name)])) } } : {}),
      ...(units.length > 1 ? { unit_id: { all: '全部塘口/地块', options: placesIn } } : {}),
      kind: { all: '全部类型', options: [{ value: 'WATER', label: '水质/土壤' }, { value: 'WEATHER', label: '天气' }, { value: 'DEVICE', label: '设备离线' }] },
      severity: { all: '全部级别', options: [{ value: 'CRITICAL', label: '严重' }, { value: 'WARNING', label: '预警' }] },
      time: { all: '全部时间', label: '开始时间', kind: 'time' },
    },
    sorts: { opened_at: { label: '开始时间', first: 'desc' } },
    natural: ended ? '最近结束的在前' : '严重的在前',
    message: reason => alertError(reason, '预警列表没有读取成功。'),
  })
  if (list.data) held.current = { org, counts: (list.data as AlertPage).counts }
  const counts = held.current?.org === org ? held.current.counts : null

  const reread = useCallback(() => setRefresh(n => n + 1), [])
  // 手动刷新没读到就直接写没读到，不拿旧的顶上
  const refreshNow = () => { last.current = null; reread() }
  // 回到前台立即读一次；正在读、或没有权限时不读
  const wake = useRef(() => undefined as void)
  wake.current = () => { if (document.visibilityState !== 'hidden' && !denied && !list.busy && list.state !== 'loading') reread() }
  useEffect(() => {
    const visible = () => wake.current()
    document.addEventListener('visibilitychange', visible)
    return () => document.removeEventListener('visibilitychange', visible)
  }, [])
  useEffect(() => { setOpened(null); setStale(''); setActionError(''); setDenied(false) }, [org])

  function show(next: AlertStatus) {
    carried.current = { org, filters: Object.fromEntries(list.filters.map(filter => [filter.key, filter.value])) }
    setStale('')
    setStatus(next)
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
      reread()   // 只重读眼前这一页
    }
  }

  const [emptyTitle, emptyDesc] = emptyText[status]
  return (
    <section className="board alerts-page">
      <PageHeader title="预警列表" description="水质、土壤越线，基地出现灾害性天气，或设备离线时会在这里出现；点“我来处理”认领，处理完填写措施。"
        actions={org && canRead ? <Button onClick={refreshNow}>刷新</Button> : undefined} />
      {error && <ErrorState title="没有读取成功" message={error} onRetry={reload} compact />}
      {!org && !error && <Loading label="正在读取公司…" />}
      {org && !canRead && <EmptyState title="没有查看预警的权限" description="请联系公司负责人开通“预警”权限。" />}

      {org && canRead && (
        <>
          <KPIGrid className="alert-kpis">
            <KPI label="进行中" value={counts ? counts.active : '—'} tone={counts?.active ? 'crit' : undefined} hint="还没人处理" />
            <KPI label="处理中" value={counts ? counts.handling : '—'} tone={counts?.handling ? 'warn' : undefined} hint="有人在处理，数值未恢复" />
            <KPI label="今日已恢复" value={counts ? counts.recovered_today : '—'} tone={counts?.recovered_today ? 'ok' : undefined} />
          </KPIGrid>
          <Segmented label="预警状态" value={status} onChange={value => show(value as AlertStatus)} options={statusOptions} />
          {actionError && <p className="alert-error" role="alert">{actionError}</p>}
          {stale && <p className="alert-muted" role="status">{stale}</p>}
          <ListFrame list={list} label="预警" sortable empty={<EmptyState title={emptyTitle} description={emptyDesc} />}>
            <ul className="alert-list" aria-label="预警">
              {list.rows.map(row => (
                <AlertItem key={row.alert_id} row={row} claiming={claiming === row.alert_id}
                  onOpen={() => { setActionError(''); setOpened(row) }} onClaim={() => void claim(row)} />
              ))}
            </ul>
          </ListFrame>
        </>
      )}

      {opened && org && (
        <AlertDrawer client={client} org={org} alert={opened} permissions={permissions}
          onClose={() => setOpened(null)} onChanged={reread} />
      )}
    </section>
  )
}

export default function AlertList({ local = false }: { local?: boolean }) {
  return <ToastProvider><AlertListPage local={local} /></ToastProvider>
}

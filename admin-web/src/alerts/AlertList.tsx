// 预警列表：顶部三个计数（进行中 / 处理中 / 今日已恢复）+ 分段切换；每行严重度色条 + 塘口/地块·指标（天气预警为“基地（全基地）·灾害”） + 当前值/阈值 + 持续 + 状态 + 主按钮。
// 点开右侧抽屉看详情与处理。每 60 秒自动刷新（标签页隐藏时暂停）。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, EmptyState, ErrorState, KPI, KPIGrid, Loading, PageHeader, Pill, Segmented, Select, ToastProvider, Toolbar } from '../design'
import { shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import AlertDrawer from './AlertDrawer'
import {
  alertError, alertHeading, alertsApi, durationText, isDenied, notifyAlertsChanged, rowTone, severityLabel, stateText, valueText,
  type AlertCounts, type AlertKind, type AlertRow, type AlertStatus,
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
const rank = (row: AlertRow) => (row.severity === 'CRITICAL' ? 0 : 1)

function AlertItem({ row, onOpen, onClaim, claiming }: { row: AlertRow; onOpen: () => void; onClaim: () => void; claiming: boolean }) {
  const tone = rowTone(row)
  const active = row.condition === 'ACTIVE'
  const name = alertHeading(row)
  const meta = [
    // 天气预警的标题里已经有基地名
    row.kind === 'WEATHER' ? '' : row.station_name,
    active ? `已持续 ${durationText(row.duration_minutes)}` : row.recovered_at ? `${shortTime(row.recovered_at)} 已恢复 · 持续 ${durationText(row.duration_minutes)}` : `持续 ${durationText(row.duration_minutes)}`,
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
  const [stale, setStale] = useState('')          // 自动刷新失败 / 暂停时的提示
  const request = useRef(0)                         // 整页读取的编号：新读取开始后，旧响应和进行中的“加载更多”作废
  const pagesRef = useRef(1)                        // 已经读到第几页（加载过更多时，自动刷新只更新计数）
  const lastOkRef = useRef('')                     // 最后一次读成功的时间
  const deniedRef = useRef(false)                   // 401/403 后停止自动刷新，换公司或手动刷新再开始
  const loadingRef = useRef(false)                  // 整页读取（切换状态/筛选/手动刷新）进行中：自动刷新这一轮跳过，不往加载中的列表上写计数或提示
  const canRead = permissions.has('iot.alerts.read')

  const load = useCallback(async (quiet: boolean) => {
    if (!org || !canRead) return
    const params = { status, unit_id: unitId || undefined, kind }
    if (quiet && loadingRef.current) return
    if (quiet && pagesRef.current > 1) {
      // 已加载更多：不整体替换（不会缩回第一页、不丢滚动位置），只更新顶部计数
      const id = request.current
      try {
        const page = await alertsApi.list(client, org, params)
        if (id === request.current) { setCounts(page.counts); setStale('已加载更多，列表暂停自动刷新；计数仍会更新，点“刷新”看最新列表。') }
      } catch (reason) {
        if (id !== request.current) return
        if (isDenied(reason)) deniedRef.current = true
        // 与整页自动刷新一致：计数没更新成功，明确告诉用户顶部计数和列表都是旧数据
        setStale(`自动刷新没有成功（${alertError(reason, '请稍后再试')}），计数和列表是 ${lastOkRef.current ? shortTime(lastOkRef.current) : '之前'} 读到的数据；点“刷新”重新读取。`)
      }
      return
    }
    const id = ++request.current
    if (!quiet) {
      // 切换状态/筛选或手动刷新：回到第一页，“已加载更多、暂停自动刷新”的状态立即解除，不等新结果回来
      pagesRef.current = 1
      loadingRef.current = true
      setRows(null); setListError(''); setStale(''); deniedRef.current = false
    }
    try {
      const page = await alertsApi.list(client, org, params)
      if (id !== request.current) return
      pagesRef.current = 1
      loadingRef.current = false
      lastOkRef.current = new Date().toISOString()
      setRows([...page.items].sort((a, b) => rank(a) - rank(b)))
      setCounts(page.counts)
      setCursor(page.next_cursor)
      setListError('')
      setStale('')
    } catch (reason) {
      if (id !== request.current) return
      if (!quiet) { loadingRef.current = false; setListError(alertError(reason, '预警列表没有读取成功。')); return }
      if (isDenied(reason)) deniedRef.current = true
      // 自动刷新失败：保留当前列表，但明确告诉用户这是旧数据
      setStale(`自动刷新没有成功（${alertError(reason, '请稍后再试')}），下面是 ${lastOkRef.current ? shortTime(lastOkRef.current) : '之前'} 读到的数据。`)
    }
  }, [client, org, canRead, status, unitId, kind])
  const loadRef = useRef(load)
  loadRef.current = load

  useEffect(() => { void load(false) }, [load, refresh])
  // 自动刷新：标签页隐藏时不读，回到前台立即读一次；401/403 后不再读（换公司或手动刷新恢复）
  useEffect(() => {
    if (!org || !canRead) return
    const tick = () => { if (document.visibilityState !== 'hidden' && !deniedRef.current) void loadRef.current(true) }
    const timer = window.setInterval(tick, REFRESH_MS)
    document.addEventListener('visibilitychange', tick)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick) }
  }, [org, canRead])
  useEffect(() => { setUnitId(''); setRows(null); setCounts(null); setOpened(null); setStale(''); deniedRef.current = false; pagesRef.current = 1 }, [org])

  async function loadMore() {
    if (!org || !cursor) return
    // 与整页读取共用编号：期间切换了状态/筛选/公司，这一页直接丢弃，不会接到新列表后面
    const id = request.current
    setMore(true)
    try {
      const page = await alertsApi.list(client, org, { status, unit_id: unitId || undefined, kind, cursor })
      if (id !== request.current) return
      pagesRef.current += 1
      setRows(list => (list ? [...list, ...page.items.filter(item => !list.some(row => row.alert_id === item.alert_id))] : list))
      setCounts(page.counts)
      setCursor(page.next_cursor)
    } catch (reason) {
      if (id === request.current) setActionError(alertError(reason, '更多预警没有读取成功。'))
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
      // 用最新的读取函数（认领期间可能换了筛选），整页刷新回第一页
      pagesRef.current = 1
      void loadRef.current(true)
    }
  }

  const units = bootstrap?.units ?? []
  const [emptyTitle, emptyDesc] = emptyText[status]
  return (
    <section className="board alerts-page">
      <PageHeader title="预警列表" description="水质、土壤越线，基地出现灾害性天气，或设备离线时会在这里出现；点“我来处理”认领，处理完填写措施。"
        actions={org && canRead ? <Button onClick={() => setRefresh(n => n + 1)}>刷新</Button> : undefined} />
      {companies && (companies.length > 1 || (org && canRead)) && (
        <Toolbar label="筛选">
          {companies.length > 1 && (
            <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)}
              options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
          )}
          {org && canRead && units.length > 1 && (
            <Select label="塘口/地块" value={unitId} onChange={e => setUnitId(e.target.value)}
              options={[{ value: '', label: '全部' }, ...units.map(u => ({ value: String(u.unit_id), label: String(u.name) }))]} />
          )}
          {org && canRead && (
            <Select label="类型" value={kind} onChange={e => setKind(e.target.value as AlertKind | '')}
              options={[{ value: '', label: '全部' }, { value: 'WATER', label: '水质/土壤' }, { value: 'WEATHER', label: '天气' }, { value: 'DEVICE', label: '设备离线' }]} />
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
          {stale && <p className="alert-muted" role="status">{stale}</p>}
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
          onClose={() => setOpened(null)} onChanged={() => { pagesRef.current = 1; void loadRef.current(true) }} />
      )}
    </section>
  )
}

export default function AlertList({ local = false }: { local?: boolean }) {
  return <ToastProvider><AlertListPage local={local} /></ToastProvider>
}

import { useEffect, useState, type ReactNode } from 'react'
import { adminApi } from '../api'
import Identifier from '../Identifier'
import { Button, Card, EmptyState, PageHeader, Pill, Truncate, type Tone } from '../design'
import type { AdminPage } from '../AdminSidebar'
import { placesApi } from '../places/places.api'
import type { AdminSnapshot } from '../types'
import { sourceLabel, uiText } from '../uiText'
import { statusTone } from '../statusTone'
import './overview.css'

/** 与 App 证据抽屉相同的结构（App 传入 setDetail）。 */
type OverviewDetail = { title: string; subtitle: string; facts: Array<[string, string]>; technicalFacts?: Array<[string, string]>; actions?: ReactNode; note?: string } | null

const pondSelectionRequired = (data: AdminSnapshot, module: keyof AdminSnapshot['moduleAvailability']) => !data.moduleAvailability[module] && data.moduleReasons?.[module] === '请先选择塘口或地块'

function SourcePill({ source }: { source: string }) {
  const title = source === 'TEST_GENERATOR'
    ? '当前界面使用测试生成数据，并非现场设备接入'
    : source === 'ADMIN_MANAGED'
      ? '记录由管理后台建档，现场传感器数据尚未验收'
      : `数据来源：${sourceLabel(source)}`
  return <Pill tone={source === 'TEST_GENERATOR' ? 'warn' : 'info'} title={title}>{sourceLabel(source)}</Pill>
}

/** 顶部状态卡：整块可点击进入对应页面；标签单行，数值与说明来自数据，换行显示。 */
function FactCard({ label, value, hint, tone, onClick }: { label: string; value: ReactNode; hint: ReactNode; tone?: Tone; onClick: () => void }) {
  return <button type="button" className="ov-kpi" data-tone={tone} onClick={onClick}>
    <span className="ov-kpi__label"><Truncate text={label} /></span>
    <strong className="ov-kpi__value">{value}</strong>
    <span className="ov-kpi__hint">{hint}</span>
  </button>
}

type DeviceCount = { total: number; attention: number } | 'loading' | 'denied' | 'failed'
/** 这家公司的设备数：各基地盒子数相加，和基地页、设备页是同一份。农事客户端按需下载，不进首屏。 */
function useDeviceCount(org: string | undefined): DeviceCount {
  const [loaded, setLoaded] = useState<{ org: string; count: DeviceCount } | null>(null)
  useEffect(() => {
    if (!org || adminApi.mode !== 'api') return
    let live = true
    const done = (count: DeviceCount) => { if (live) setLoaded({ org, count }) }
    void import('../api/farm').then(({ FarmClient }) => placesApi.bases(new FarmClient(), org)).then(({ items }) => {
      // 没有看设备权限的基地是 null
      const boxes = items.flatMap(base => base.boxes ?? [])
      done(items.length && !boxes.length ? 'denied' : boxes.reduce((sum, item) => ({ total: sum.total + item.total, attention: sum.attention + item.attention }), { total: 0, attention: 0 }))
    }).catch((reason: unknown) => done(reason && typeof reason === 'object' && 'status' in reason && (reason.status === 403 || reason.status === 404) ? 'denied' : 'failed'))
    return () => { live = false }
  }, [org])
  if (!org || adminApi.mode !== 'api') return 'failed'
  return loaded?.org === org ? loaded.count : 'loading'
}

type OverviewPageProps = {
  data: AdminSnapshot
  /** 当前是否已选中基地（App 的 selectedStation）。 */
  hasStation: boolean
  canCreateStation: boolean
  onPage: (page: AdminPage) => void
  onDetail: (detail: OverviewDetail) => void
}

export default function OverviewPage({ data, hasStation, canCreateStation, onPage, onDetail }: OverviewPageProps) {
  const devices = useDeviceCount(hasStation ? data.stations[0]?.organizationId : undefined)
  if (!hasStation) return <section className="ov-page">
    <PageHeader title="运营总览" />
    <EmptyState title="当前暂无基地" action={canCreateStation ? <Button variant="primary" onClick={() => onPage('stations')}>创建基地</Button> : undefined} />
  </section>
  const station = data.stations[0]
  const pendingApprovals = data.moduleAvailability.approvals ? data.approvals.filter(item => item.rawStatus === 'PENDING_REVIEW') : []
  const pendingCount = data.moduleAvailability.approvals ? pendingApprovals.length : '—'
  const needsAttention = data.sensors.find((item) => item.status === '需关注')
  const source = station?.source ?? 'UNAVAILABLE'
  const hasObservations = data.moduleAvailability.telemetry && data.telemetry.length > 0
  const telemetryNeedsPond = pondSelectionRequired(data, 'telemetry')
  const deviceText = typeof devices === 'object' ? `${devices.total} 台` : { loading: '正在读取', denied: '无权查看', failed: '—' }[devices]
  const telemetryUnavailable = data.moduleReasons?.telemetry === '无权限' ? '无权查看观测' : '观测暂不可用'
  if (!station) return <section className="ov-page"><PageHeader title="运营总览" /><EmptyState title="尚无授权基地" description="当前账户范围内没有可查看的基地，请联系组织管理员分配范围。" /></section>
  const stationStatus = uiText(station.status)
  const telemetryHeading = telemetryNeedsPond ? '塘口和地块采样' : !data.moduleAvailability.telemetry ? telemetryUnavailable : hasObservations ? '数据已接入' : '等待观测接入'
  return <section className="ov-page">
    <PageHeader title="运营总览" actions={<SourcePill source={source} />} />
    <div className="ov-kpis" role="group" aria-label="当前状态">
      <FactCard label="当前基地" value={station.name} hint={<Pill tone={statusTone(stationStatus)}>{stationStatus}</Pill>} onClick={() => onPage('stations')} />
      <FactCard label="设备" tone={typeof devices === 'object' && devices.attention > 0 ? 'warn' : undefined} value={deviceText}
        hint={typeof devices === 'object' && devices.total > 0 && (devices.attention ? `${devices.attention} 台要处理` : '正常')} onClick={() => onPage('devices')} />
      <FactCard label="待审批" tone={typeof pendingCount === 'number' && pendingCount > 0 ? 'warn' : undefined} value={pendingCount} hint={data.moduleAvailability.approvals ? '需要双人复核' : '审批模块暂不可用'} onClick={() => onPage('approvals')} />
      <FactCard label="数据新鲜度"
        value={telemetryNeedsPond ? '请先选择塘口或地块' : data.moduleAvailability.telemetry ? station.freshness : data.moduleReasons?.telemetry === '无权限' ? '无权查看' : '新鲜度不可用'}
        hint={telemetryNeedsPond ? '进入采样页选塘或地块查看' : `来源：${sourceLabel(source)}`}
        onClick={() => onPage('telemetry')} />
    </div>
    <div className="ov-grid">
      <Card className="ov-card">
        <header className="ov-card__head"><h2 className="ov-card__title">{station.name}</h2><Button variant="text" size="sm" onClick={() => onDetail({ title: station.name, subtitle: station.code, facts: [['组织', station.organization], ['状态', station.status], ['数据来源', sourceLabel(source)], ['最新观测', telemetryNeedsPond ? '选塘或地块后查看' : !data.moduleAvailability.telemetry ? telemetryUnavailable : station.freshness]], note: source === 'TEST_GENERATOR' ? '当前仅为隔离测试数据，不能据此认定为现场设备接入。' : '所有操作仍需服务端权限、范围和状态机校验。' })}>查看基地证据</Button></header>
        <dl className="ov-facts">
          <div><dt>基地</dt><dd><Identifier value={String(station.code ?? '—')} /></dd></div>
          <div><dt>设备</dt><dd>{deviceText}</dd></div>
          <div><dt>事实</dt><dd>{telemetryNeedsPond ? '选塘或地块后查看采样' : !data.moduleAvailability.telemetry ? telemetryUnavailable : `${data.telemetry.length} 项已读取观测 · ${station.freshness} · ${sourceLabel(source)}`}</dd></div>
          <div><dt>建议</dt><dd>{data.advice.length} 项建议记录</dd></div>
          <div><dt>审批</dt><dd>{pendingCount} 个申请待审核</dd></div>
        </dl>
      </Card>
      <Card className="ov-card">
        <header className="ov-card__head"><h2 className="ov-card__title">{telemetryHeading}</h2></header>
        {telemetryNeedsPond ? <div><Button onClick={() => onPage('telemetry')}>选择塘口或地块查看采样</Button></div>
          : !data.moduleAvailability.telemetry ? <p className="ov-text">{data.moduleReasons?.telemetry === '无权限' ? '当前账号无采样查看权限。' : '当前未完整读取采样模块，请核对权限或稍后刷新。'}</p>
          : !hasObservations ? <p className="ov-text">还没有读数。</p>
          : <><p className="ov-text">本站已读取 {data.telemetry.length} 项观测。</p>
            <ul className="ov-todo">
              {needsAttention && <li><Pill tone={statusTone('需关注')}>需关注</Pill><span>{needsAttention.name}：{needsAttention.calibration}</span><Button variant="text" size="sm" onClick={() => onPage('devices')}>查看</Button></li>}
              {pendingApprovals.length > 0 && <li><Pill tone={statusTone('待审批')}>待审批</Pill><span>{pendingApprovals[0].type}需要按审批策略处理</span><Button variant="text" size="sm" onClick={() => onPage('approvals')}>查看</Button></li>}
              {data.advice.length > 0 && <li><Pill tone={statusTone('待审批')}>待审批</Pill><span>AI 建议证据集尚未审核</span><Button variant="text" size="sm" onClick={() => onPage('advice')}>核验</Button></li>}
            </ul></>}
      </Card>
    </div>
  </section>
}

import { useEffect, useState } from 'react'
import { adminApi } from './api'
import ScreenMap, { geographicMapEnabled } from './ScreenMap'
import type { MappedStation } from './ScreenMap'
import { ScreenDisplayControls, useScreenDisplay } from './ScreenDisplayControls'
import ScreenCapabilities from './ScreenCapabilities'

type ScreenItem = {
  station_id: string
  slug: string
  published_revision_id?: string | null
}
type DirectoryResult = { items: ScreenItem[]; total: number }
type OverviewResult = {
  items: MappedStation[]
  total: number
  station_count: number
  test_station_count: number
  field_station_count: number
  unknown_station_count: number
  gateway_count: number
  sensor_count: number
}
const stationType = (value?: string) => ({
  CROP: '种植', AQUACULTURE: '水产', LIVESTOCK: '畜牧',
  POULTRY: '禽类', MIXED: '综合',
} as Record<string, string>)[value ?? ''] ?? '类型待核验'
const errorText = (error: unknown) => error instanceof Error ? error.message : '读取失败，请重试'

export default function ScreenOverview() {
  const displayControls = useScreenDisplay()
  const [stations, setStations] = useState<MappedStation[]>([])
  const [overview, setOverview] = useState<OverviewResult | null>(null)
  const [total, setTotal] = useState(0)
  const [loadedAt, setLoadedAt] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [selectedData, setSelectedData] = useState<{ observations: Record<string, unknown>[]; metrics: { code: number; name: string; unit: string }[]; status?: string } | null>(null)
  const [selectedBusy, setSelectedBusy] = useState(false)
  const [selectedError, setSelectedError] = useState('')
  useEffect(() => {
    let active = true
    setStations([]); setOverview(null); setLoading(true); setError('')
    void Promise.all([
      adminApi.read<DirectoryResult>('/screens?limit=100&offset=0'),
      adminApi.read<OverviewResult>('/screen-overview?limit=100&offset=0'),
    ]).then(([directory, summary]) => {
      if (!active) return
      if (directory.total !== summary.total) throw new Error('基地目录正在更新，请重新加载')
      const screens = new Map(directory.items.map(item => [item.station_id, item]))
      const authorized = summary.items.flatMap(station => {
        const screen = screens.get(station.station_id)
        return screen ? [{ ...station, slug: screen.slug, published_revision_id: screen.published_revision_id }] : []
      })
      setStations(authorized)
      setSelectedId(current => authorized.some(station => station.station_id === current) ? current : authorized.find(station => station.published_revision_id)?.station_id ?? authorized[0]?.station_id ?? '')
      setOverview(summary)
      setTotal(directory.total)
      setLoadedAt(new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false,
      }).format(new Date()))
    }).catch(reason => { if (active) { setStations([]); setOverview(null); setError(errorText(reason)) } })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [])
  const selected = stations.find(station => station.station_id === selectedId)
  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    setSelectedData(null); setSelectedError(''); setSelectedBusy(false)
    if (!selected?.slug || !selected.published_revision_id) return () => { active = false }
    setSelectedBusy(true)
    const load = async () => {
      if (!active) return
      if (document.visibilityState === 'hidden') { timer = setTimeout(() => { void load() }, 30000); return }
      try {
        const bootstrap = await adminApi.read<{ revision: { revision_id: string }; metrics?: { code: number; name: string; unit: string }[] }>(`/screens/${encodeURIComponent(selected.slug!)}/bootstrap`)
        const snapshot = await adminApi.read<{ revision_id?: string; observations: Record<string, unknown>[]; module_status?: Record<string, string> }>(`/screens/${encodeURIComponent(selected.slug!)}/snapshot`)
        if (snapshot.revision_id && snapshot.revision_id !== bootstrap.revision.revision_id) throw new Error('版本更新中')
        if (active) { setSelectedData({ observations: snapshot.observations, metrics: bootstrap.metrics ?? [], status: snapshot.module_status?.metrics }); setSelectedError('') }
      } catch { if (active) { setSelectedData(null); setSelectedError('本站感知数据暂不可用，请稍后重试。') } }
      finally { if (active) { setSelectedBusy(false); timer = setTimeout(() => { void load() }, 30000) } }
    }
    void load()
    return () => { active = false; if (timer) clearTimeout(timer) }
  }, [selected?.slug, selected?.published_revision_id])
  const published = stations.filter(station => station.published_revision_id).length
  const types = [...stations.reduce((counts, station) => {
    const label = stationType(station.station_type)
    counts.set(label, (counts.get(label) ?? 0) + 1)
    return counts
  }, new Map<string, number>()).entries()].sort((a, b) => b[1] - a[1])
  const stat = (name: string, value: number | string, detail: string) =>
    <article key={name}><span>{name}</span><strong>{value}</strong><small>{detail}</small></article>

  return <main className={`screens-main screen-overview appearance-${displayControls.appearance}`}>
    <header className="screen-overview-header">
      <div><p>华海农业物联网 · 平台视角</p><h1>全国基地网络</h1><span>按当前登录人的有效授权范围计算；现场、测试和待核验来源分别展示。</span></div>
      <div className="screen-overview-actions"><a href="/screens">返回基地目录</a><ScreenDisplayControls fullscreen={displayControls.fullscreen} appearance={displayControls.appearance} onFullscreen={()=>{void displayControls.toggleFullscreen()}} onAppearance={displayControls.toggleAppearance}/></div>
    </header>
    {loading && <p role="status">正在读取授权基地…</p>}
    {error && <p role="alert">{error}</p>}
    {overview && <>
      <div className="screen-overview-kpis" aria-label="当前页平台基地统计">
        {stat('授权基地', overview.station_count, `当前页 / 共 ${total} 个`)}
        {stat('已发布大屏', published, '未发布基地仅管理人员可见')}
        {stat('测试数据基地', overview.test_station_count, '不能当作现场生产数据')}
        {stat('现场来源已核验', overview.field_station_count, '按基地档案口径')}
        {stat('网关 / 传感器', `${overview.gateway_count} / ${overview.sensor_count}`, '登记数量，不代表在线')}
      </div>
      <nav className="screen-overview-shortcuts" aria-label="已发布基地大屏快捷入口">
        <strong>直接进入基地大屏</strong>
        <div>{stations.filter(station => station.slug && station.published_revision_id).map(station =>
          <a key={station.station_id} href={`/screens/base/${encodeURIComponent(station.slug!)}`}>{station.station_name}<span aria-hidden="true">↗</span></a>)}</div>
        <small>{published ? `当前页 ${published} 个已发布基地可进入；其他基地发布后会出现在这里。` : '当前页没有已发布的大屏，请到基地目录查看可配置基地。'}</small>
      </nav>
      <div className="screen-overview-primary">
        <section className="screen-overview-capabilities" aria-label="当前选中基地感知能力"><header><h2>当前基地感知能力</h2><span>{selected?.station_name ?? '未选择基地'}</span></header><ScreenCapabilities key={selected?.station_id ?? 'none'} observations={selectedData?.observations ?? []} metrics={selectedData?.metrics} status={selectedData?.status} unavailableReason={!selected?.published_revision_id ? '该基地大屏尚未发布；不读取本站观测。' : selectedBusy ? '正在读取本站感知数据…' : selectedError || undefined}/></section>
        <section className="screen-overview-map" aria-label={geographicMapEnabled?'平台授权基地地图':'平台授权基地地区档案'}>
          <ScreenMap stations={stations} scope="platform" selectedStationId={selectedId} onSelect={setSelectedId} />
        </section>
      </div>
      <div className="screen-overview-lower">
        <section><h2>基地类型</h2><div>{types.map(([name, count]) => <p key={name}><span>{name}</span><strong>{count}</strong></p>)}</div></section>
        <section><h2>来源核验</h2><p>测试数据 {overview.test_station_count} 个</p><p>已核验现场 {overview.field_station_count} 个</p><p>来源待核验 {overview.unknown_station_count} 个</p></section>
        <section><h2>展示范围</h2><p>{geographicMapEnabled?'地图':'地区档案'}只覆盖当前授权页的 {stations.length} 个基地。{geographicMapEnabled?'没有档案坐标的基地只高亮所属行政区域。':'地图底图未公开启用，不能据行政区域推定设备位置。'}</p><p>{total > stations.length ? `还有 ${total - stations.length} 个基地在后续页，请到目录继续查看。` : '当前授权基地均已列出。'}</p></section>
      </div>
      <footer>页面读取时间（北京时间）{loadedAt} · 基地间不同指标不合并求平均</footer>
    </>}
  </main>
}

// 大屏本机样张（仅 vite dev + 本机地址）：渲染真实 ScreenWorkspace，所有接口由假数据拦截，不连任何后端。
// 用法：/screen-local.html?path=/screens/overview&appearance=dark
//   path：/screens（目录）、/screens/overview（平台总屏）、/screens/company/org-yongxing（公司屏）、
//         /screens/base/base-1（基地屏）、/screen-settings/stations/station-1（大屏配置）
//   appearance：dark（默认）/ light；case：critical（默认）/ quiet / error
import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import ScreenWorkspace from '../ScreenWorkspace'
import { PermissionContext } from '../PermissionContext'
import { alerts, adviceStationId, channels, config, devices, inspections, metrics, observations, remoteDetail, remoteSummary, screenCompanies, screenStations, waterSnapshot } from './screenMock'
import { installScreenPondMock, pondStationOrganization } from './screenPondMock'
import '../design/tokens.css'
import '../styles.css'
import '../admin-responsive.css'
import '../design/base.css'
import '../design/components.css'
import '../people-management.css'
import '../asset-workspace.css'
import '../AdminSidebar.css'
import '../shell.css'

if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
const params = new URLSearchParams(location.search)
const path = params.get('path') ?? '/screens/overview'
const scenario = params.get('case') ?? 'critical'
try { localStorage.setItem('huahai-screen-appearance', params.get('appearance') === 'light' ? 'light' : 'dark') } catch { /* 私密模式 */ }
window.history.replaceState(null, '', path + '?' + params.toString())

const stationBySlug = (slug: string) => screenStations.find(station => station.slug === slug) ?? screenStations[0]
const snapshot = (station: typeof screenStations[number]) => ({
  revision_id: station.published_revision_id ?? 'rev-draft', retrieved_at: new Date().toISOString(), data_truth: station.data_truth, truth_label: '现场来源待核验',
  module_status: { metrics: 'OK', alerts: scenario === 'error' ? 'UNAVAILABLE' : 'OK', inspections: 'OK', advice: 'OK', devices: 'OK' },
  observations: observations(), alerts: scenario === 'quiet' ? [] : alerts(), devices, inspections, advice: [],
})
const bootstrap = (station: typeof screenStations[number]) => ({
  revision: { revision_id: station.published_revision_id ?? 'rev-draft', revision_no: 7, published_at: new Date().toISOString(), config: config() },
  metrics, available_channels: channels,
  screen: { station_id: station.station_id, organization_id: station.organization_id, station_name: station.station_name, slug: station.slug, status: station.status, version: 3, published_revision_id: station.published_revision_id },
  station: { ...station, gateway_count: 128, sensor_count: 1046 },
})
const directory = (url: URL) => {
  const organization = url.searchParams.get('organization_id')
  const scoped = organization ? screenStations.filter(station => station.organization_id === organization) : screenStations
  const limit = Number(url.searchParams.get('limit') ?? 20), offset = Number(url.searchParams.get('offset') ?? 0)
  const items = scoped.slice(offset, offset + limit)
  return {
    items, total: scoped.length,
    filters: { organizations: screenCompanies, station_types: ['AQUACULTURE', 'CROP', 'MIXED'], source_types: ['DEVICE', 'TEST_GENERATOR', 'MANUAL'] },
    overview: { items, total: scoped.length, station_count: items.length, test_station_count: items.filter(item => item.data_truth === 'TEST_ONLY').length, field_station_count: 9, unknown_station_count: 4, gateway_count: 1286, sensor_count: 10462 },
  }
}
Object.assign(adminApi, { mode: 'api', read: async (raw: string) => {
  const url = new URL(raw, location.origin)
  const parts = url.pathname.split('/').filter(Boolean)
  if (url.pathname === '/screens' && url.searchParams.get('limit') === '2') return { items: screenStations.slice(0, 2), total: screenStations.length }
  if (url.pathname === '/screens') return directory(url)
  if (url.pathname === '/screen-overview/water-monitor' || url.pathname === '/water-monitor') {
    if (scenario === 'error') throw new Error('模拟读取失败，请稍后重试')
    return waterSnapshot(url.searchParams.get('station_id') ?? adviceStationId)
  }
  if (url.pathname === '/remote-sensing') return { items: screenStations.slice(0, 8).map((station, i) => remoteSummary(station.station_id, i)), jobs: [] }
  if (parts[0] === 'screens' && parts[2] === 'remote-sensing') { const station = screenStations.find(item => item.slug === decodeURIComponent(parts[1])); return { items: [remoteSummary(station?.station_id ?? decodeURIComponent(parts[1]))], jobs: [] } }
  if (parts[0] === 'remote-sensing' && parts[1]) return remoteDetail(decodeURIComponent(parts[1]).replace(/^rs-/, ''))
  if (url.pathname.startsWith('/telemetry/latest')) return []
  if (parts[0] === 'screens' && parts[2] === 'bootstrap') return bootstrap(stationBySlug(decodeURIComponent(parts[1])))
  if (parts[0] === 'screens' && parts[2] === 'snapshot') return snapshot(stationBySlug(decodeURIComponent(parts[1])))
  if (url.pathname.includes('/series')) {
    const start = Date.parse(url.searchParams.get('time_from') ?? new Date(Date.now() - 6 * 3_600_000).toISOString())
    return { revision_id: 'rev-1', aggregated: true, sample_count: 288, items: Array.from({ length: 48 }, (_, index) => ({ time_from_ms: start + index * 450_000, time_to_ms: start + (index + 1) * 450_000, value: 6.8 + Math.sin(index / 5) * .5, quality: 'GOOD' })) }
  }
  if (parts[0] === 'stations' && parts[2] === 'screen-draft') {
    const station = screenStations.find(item => item.station_id === parts[1]) ?? screenStations[0]
    return { metrics, available_channels: channels, screen: { ...bootstrap(station).screen, can_configure: true }, draft: { version: 4, config: config() } }
  }
  if (parts[0] === 'stations' && parts[2] === 'screen-revisions') return { items: Array.from({ length: 5 }, (_, index) => ({ revision_id: 'rev-' + index, revision_no: 7 - index, published_at: new Date(Date.now() - index * 86_400_000).toISOString(), config: config({ title: index ? '旧版标题 · 粤西沿海高位池与循环水养殖示范区（第 ' + (7 - index) + ' 版）' : undefined }) })) }
  if (parts[0] === 'organizations' && parts[2] === 'screen-profile') return { version: 2, config: config() }
  throw new Error('本机样张未提供此接口：' + url.pathname)
}, mutate: async () => { throw new Error('本机样张不支持写入') } })

// ?pond=1：塘口模式（需 VITE_ADMIN_MODE=api 启动 vite），path 用 /screens/base/<塘口夹具基地 id>
const pond = params.has('pond')
if (pond) installScreenPondMock()
const user = { userId: 'local-user', displayName: '华海农科平台运营值班长（夜班）· 示例值班员', roles: ['PLATFORM_SUPER_ADMIN'], farmEnabled: pond }
const screenGrant = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'surface.screen.access', 'screen:read'], version: 1, is_company_permission_owner: false }
const access = { organization_id: 'org-huahai', ...screenGrant, organization_permissions: [pondStationOrganization, ...screenCompanies.map(company => company.organization_id)].map(organization_id => ({ organization_id, ...screenGrant })) }
createRoot(document.getElementById('root')!).render(
  <PermissionContext.Provider value={access as never}><ScreenWorkspace user={user} onLogout={async () => undefined} /></PermissionContext.Provider>,
)

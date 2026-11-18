// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → 页面样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { adminApi } from './api'
import type { AdminSnapshot } from './types'
import { AssetWorkspace } from './AssetWorkspace'
import MqttWorkspace from './MqttWorkspace'
import GatewayApplicationWorkspace from './GatewayApplicationWorkspace'
import SensorInventoryWorkspace from './SensorInventoryWorkspace'
import SensorConfigurationWorkspace from './SensorConfigurationWorkspace'
import LocalShell from './test/LocalShell'
import type { AdminPage } from './AdminSidebar'

// 仅本机开发样张（vite dev，VITE_ADMIN_MODE=demo）：用超长名称的假数据检查 12b 各页版面。
const LONG = '阳江沿海超长名称水产养殖示范基地第三生产片区东南角备用塘口与设备机房'
const pages: Record<string, AdminPage> = { stations: 'stations', gateways: 'gateways', mqtt: 'mqtt', sensors: 'sensors', 'sensor-config': 'sensor-config', 'gateway-apps': 'gateway-apps' }
function Page() {
  const [data, setData] = useState<AdminSnapshot | null>(null)
  const which = new URLSearchParams(window.location.search).get('p') ?? 'stations'
  useEffect(() => { void adminApi.getSnapshot().then(d => setData({ ...d, stations: d.stations.map(s => ({ ...s, name: LONG + s.name, organization: LONG, addressDetail: LONG })), gateways: d.gateways.map(g => ({ ...g, name: LONG, serialNo: 'SN-' + '0123456789'.repeat(5) })) })) }, [])
  if (!data) return <p>正在读取…</p>
  const station = data.stations[0], roles = ['PLATFORM_SUPER_ADMIN'], noop = () => undefined
  return <LocalShell page={pages[which] ?? 'stations'} title={which}>
    {which === 'stations' && <AssetWorkspace kind="stations" data={data} roles={roles} onRefresh={noop} />}
    {which === 'gateways' && <AssetWorkspace kind="gateways" data={data} roles={roles} onRefresh={noop} currentStationCode={station?.code} maintenance={() => <p>维护</p>} />}
    {which === 'mqtt' && <MqttWorkspace station={station} gateways={data.gateways} roles={roles} />}
    {which === 'sensors' && <SensorInventoryWorkspace station={station} data={data} roles={roles} onRefresh={noop} />}
    {which === 'sensor-config' && <SensorConfigurationWorkspace station={station} gateways={data.gateways} roles={roles} metrics={data.protocolMetrics} />}
    {which === 'gateway-apps' && <GatewayApplicationWorkspace station={station} gateways={data.gateways} roles={roles} />}
  </LocalShell>
}
createRoot(document.getElementById('root')!).render(<StrictMode><Page /></StrictMode>)

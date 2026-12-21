// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → 页面样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import './people-management.css'
import './asset-workspace.css'
import { StrictMode, useState, type ReactNode } from 'react'
import { Button } from './design'
import { createRoot } from 'react-dom/client'
import { farmLocalEnabled } from './api/farm'
import OverviewPage from './overview/OverviewPage'
import OrganizationPage from './organizations/OrganizationPage'
import { organizationTransition } from './App'
import LocalShell from './test/LocalShell'
import { installAccessMock, overviewSnapshot } from './test/accessMock'
import RoleSettingsPage from './roles/RoleSettingsPage'
import { createDemoRolesTransport, setRolesTransport } from './roles/roles.api'
import PlatformSettingsPage from './platform/PlatformSettingsPage'
import { createDemoPlatformSettingsTransport, setPlatformSettingsTransport } from './platform/platformSettings.api'
import CropsPage from './crops/CropsPage'
import { createDemoCropsTransport, setCropsTransport } from './crops/crops.api'
import StockPage from './stock/StockPage'
import { createDemoStockTransport, setStockTransport } from './stock/stock.api'
import BillingPage from './billing/BillingPage'
import { createDemoBillingTransport, setBillingTransport } from './billing/billing.api'

// 仅本机开发样张：?mock=1&view=overview|organizations|roles|platform-settings|crops|billing|stock。需 VITE_ADMIN_MODE=api 与 VITE_FARM_LOCAL_TEST=true，并只在本机地址启用。
// 与 App 相同，people-management.css / asset-workspace.css 由外壳静态带入。
const params = new URLSearchParams(window.location.search)
const enabled = farmLocalEnabled() && params.has('mock')
if (enabled) installAccessMock()
// 职责设置样张：用内存里的演示职责数据（与演示模式同一实现）
if (enabled) setRolesTransport(createDemoRolesTransport())
// 平台开关样张：内存里的演示开关（与演示模式同一实现）
if (enabled) setPlatformSettingsTransport(createDemoPlatformSettingsTransport())
// 作物管理样张：内存里的演示作物清单（与演示模式同一实现）
if (enabled) setCropsTransport(createDemoCropsTransport())
// AI 用量与成本样张：内存里的演示用量与模型价格（与演示模式同一实现）
if (enabled) setBillingTransport(createDemoBillingTransport())
// 进出库样张：内存里的演示型号、设备和单据（与演示模式同一实现）
if (enabled) setStockTransport(createDemoStockTransport())
const view = params.get('view') ?? 'overview'
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {!enabled ? <main><h1>本地演练入口未启用</h1><p>此入口仅供显式启用的本机开发环境（加 ?mock=1）。</p></main>
      : view === 'roles'
        ? <LocalShell page="roles" title="职责设置"><RoleSettingsPage /></LocalShell>
      : view === 'platform-settings'
        ? <LocalShell page="platform-settings" title="平台开关"><PlatformSettingsPage /></LocalShell>
      : view === 'crops'
        ? <LocalShell page="crops" title="作物管理"><CropsPage /></LocalShell>
      : view === 'billing'
        ? <LocalShell page="billing" title="AI 用量与成本"><BillingPage companyNames={new Map()} /></LocalShell>
      : view === 'stock'
        ? <LocalShell page="stock" title="进出库"><StockPage /></LocalShell>
      : view === 'organizations'
        ? <LocalShell page="organizations" title="公司"><OrganizationsSample /></LocalShell>
        : <LocalShell page="overview" title="运营总览"><OverviewPage data={overviewSnapshot} hasStation={!params.has('empty')} canCreateStation onPage={() => {}} onDetail={() => {}} /></LocalShell>}
  </StrictMode>,
)

/** 公司管理样张：详情抽屉在 App 里，这里用一个简单面板放出详情里的操作（含“编辑名称”），供版面审计。 */
function OrganizationsSample() {
  const [detail, setDetail] = useState<{ title: string; actions?: ReactNode } | null>(null)
  return <>
    <OrganizationPage actorId="u-admin" organizations={overviewSnapshot.organizations} roles={['PLATFORM_SUPER_ADMIN']} onDetail={setDetail} onPeople={() => {}} onStations={() => {}} renderTransition={organizationTransition} />
    {detail && <section className="acc-card" role="region" aria-label={`公司详情：${detail.title}`}><h2>{detail.title}</h2><div className="acc-actions">{detail.actions}</div><div className="acc-actions"><Button onClick={() => setDetail(null)}>关闭详情</Button></div></section>}
  </>
}

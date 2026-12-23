import { useCallback, useEffect, useState } from 'react'
import { PageHeader, Tabs, ToastProvider, tabPanelProps } from '../design'
import { confirmLeave } from '../companySelection'
import { billingErrorText, fetchFeatures, fetchModels } from './billing.api'
import FeaturesTab from './FeaturesTab'
import ModelsTab from './ModelsTab'
import ObjectsTab from './ObjectsTab'
import ParamsTab from './ParamsTab'
import TenantsTab from './TenantsTab'
import UsageTab from './UsageTab'
import WatchTab from './WatchTab'
import './billing.css'

type TabKey = 'usage' | 'models' | 'features' | 'params' | 'objects' | 'tenants' | 'watchlist'
const TABS = [
  { key: 'usage', label: '用量与成本' }, { key: 'models', label: '模型成本' }, { key: 'features', label: '功能' },
  { key: 'params', label: '价格与参数' }, { key: 'objects', label: '面积核定' }, { key: 'tenants', label: '公司会员' }, { key: 'watchlist', label: '观察清单' },
]
const EMPTY_NAMES: ReadonlyMap<string, string> = new Map()

export interface Loaded<T> { data: T | null; error: string }

/** 读一份清单（模型 / 功能）：失败时保留上一次读到的数据，另给错误文字。 */
function useCatalog<T>(load: () => Promise<T>) {
  const [state, setState] = useState<Loaded<T>>({ data: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let alive = true
    setState(prior => ({ ...prior, error: '' }))
    load()
      .then(data => { if (alive) setState({ data, error: '' }) })
      .catch(reason => { if (alive) setState(prior => ({ ...prior, error: billingErrorText(reason) })) })
    return () => { alive = false }
  }, [attempt, load])
  const reload = useCallback(() => setAttempt(value => value + 1), [])
  return [state, reload] as const
}

/**
 * 平台“AI 用量与成本”：各功能调用大模型的次数和成本、模型单价、功能由谁出钱。只有平台超级管理员能进。
 * companyNames：App 已经读到的公司名称（编号 → 名称），用来把用量里的公司编号换成名字。
 */
function BillingContent({ companyNames }: { companyNames: ReadonlyMap<string, string> }) {
  const [tab, setTab] = useState<TabKey>('usage')
  const [models, reloadModels] = useCatalog(fetchModels)
  const [features, reloadFeatures] = useCatalog(fetchFeatures)
  return (
    <section className="billing-page">
      <PageHeader eyebrow="人员与公司 · 平台" title="AI 用量与成本"
        description="各功能调用大模型的次数和成本。成本按调用当时登记的单价计算，单位是元；改单价不影响之前的用量。" />
      <Tabs items={TABS} value={tab} onChange={key => { if (key !== tab && confirmLeave('换一栏')) setTab(key as TabKey) }} label="AI 用量与成本" idPrefix="billing" />
      <div {...tabPanelProps('billing', tab)} className="billing-panel">
        {tab === 'usage' && <UsageTab companyNames={companyNames} models={models.data} features={features.data} onGoModels={() => setTab('models')} />}
        {tab === 'models' && <ModelsTab state={models} onReload={reloadModels} />}
        {tab === 'features' && <FeaturesTab state={features} onReload={reloadFeatures} />}
        {tab === 'params' && <ParamsTab companyNames={companyNames} />}
        {tab === 'objects' && <ObjectsTab />}
        {tab === 'tenants' && <TenantsTab companyNames={companyNames} />}
        {tab === 'watchlist' && <WatchTab companyNames={companyNames} features={features.data?.items ?? null} />}
      </div>
    </section>
  )
}

export default function BillingPage({ companyNames = EMPTY_NAMES }: { companyNames?: ReadonlyMap<string, string> }) {
  return <ToastProvider><BillingContent companyNames={companyNames} /></ToastProvider>
}

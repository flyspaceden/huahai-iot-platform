// 公司设置（公司超级管理员；平台超级管理员进入公司后也可用）：公司名称（只读）、公开申请开关、超级管理员名单 + [添加]。
//   GET/PATCH ORG/directory-settings（农事，带 expected_version；被别人改过时显示最新值）
//   GET/POST /organizations/{org}/super-admins（后台，添加带 Idempotency-Key，见 SuperAdminsDrawer）
import { useCallback, useEffect, useState } from 'react'
import { Button, Card, EmptyState, ErrorState, Loading, PageHeader, Pill, Select, Switch, Toolbar } from '../design'
import { uiError } from '../uiError'
import '../board.css'
import '../organizations/organizations.css'
import SuperAdminsDrawer from '../organizations/SuperAdminsDrawer'
import { displayPhone, listSuperAdmins, type SuperAdmin } from '../organizations/companyOpening.api'
import { submit } from '../pondBoard/api'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import { codeOf, peopleApi, peopleError } from '../peopleBoard/people.api'
import './company.css'

interface Directory { organization_id: string; public_join_enabled: boolean; public_summary: string | null; version: number; updated_by_name?: string | null }
type Load<T> = { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready'; value: T }

export default function CompanySettingsPage({ local = false, platformAdmin = false }: { local?: boolean; platformAdmin?: boolean }) {
  const { client, companies, org, bootstrap, error, choose } = useFarmCompany(local)
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const [directory, setDirectory] = useState<Load<Directory>>({ status: 'loading' })
  const [admins, setAdmins] = useState<Load<SuperAdmin[]>>({ status: 'loading' })
  const [saving, setSaving] = useState(false)
  const [directoryError, setDirectoryError] = useState('')
  const [notice, setNotice] = useState('')
  const [adding, setAdding] = useState(false)
  const companyName = bootstrap?.organization?.name ?? companies?.find(c => c.organization_id === org)?.name ?? ''

  // 只有公司超级管理员（含进入公司的平台超级管理员）能看到；服务端仍会校验
  useEffect(() => {
    if (!org) { setAllowed(null); return }
    let alive = true
    const owner = platformAdmin || Boolean(bootstrap?.member.is_company_permission_owner) || bootstrap?.member.role_code === 'COMPANY_ADMIN'
    peopleApi.authority(client, org).then(a => { if (alive) setAllowed(platformAdmin || a.kind === 'SUPER_ADMIN') }).catch(() => { if (alive) setAllowed(owner) })
    return () => { alive = false }
  }, [client, org, bootstrap, platformAdmin])

  const loadDirectory = useCallback(async () => {
    if (!org) return
    setDirectory({ status: 'loading' })
    try { setDirectory({ status: 'ready', value: await client.request<Directory>(client.organizationPath(org, '/directory-settings')) }) }
    catch (reason) { setDirectory({ status: 'error', message: peopleError(reason, '公开申请设置没有读到。') }) }
  }, [client, org])
  const loadAdmins = useCallback(async () => {
    if (!org) return
    setAdmins({ status: 'loading' })
    try { setAdmins({ status: 'ready', value: await listSuperAdmins(org) }) }
    catch (reason) { setAdmins({ status: 'error', message: uiError(reason, '超级管理员名单没有读到，请重试。') }) }
  }, [org])
  useEffect(() => { if (allowed) { void loadDirectory(); void loadAdmins() } }, [allowed, loadDirectory, loadAdmins])

  async function toggle(next: boolean) {
    if (directory.status !== 'ready' || saving) return
    const current = directory.value
    setSaving(true); setDirectoryError(''); setNotice('')
    try {
      const saved = await submit<Directory>(client, client.organizationPath(org, '/directory-settings'),
        { expected_version: current.version, public_join_enabled: next, public_summary: current.public_summary ?? '' }, 'PATCH')
      setDirectory({ status: 'ready', value: saved?.version ? saved : { ...current, public_join_enabled: next, version: current.version + 1 } })
      setNotice(next ? '已允许在小程序里搜索并申请加入' : '已关闭：小程序里搜索不到本公司')
    } catch (reason) {
      if (codeOf(reason) === 'VERSION_CONFLICT') {
        // 别人刚改过：读最新值显示出来，不覆盖
        try {
          const fresh = await client.request<Directory>(client.organizationPath(org, '/directory-settings'))
          setDirectory({ status: 'ready', value: fresh })
          setDirectoryError(`这个设置刚被${fresh.updated_by_name || '别人'}改过，已显示最新的设置。`)
        } catch { setDirectoryError('这个设置刚被别人改过，请刷新后再试。') }
      } else {
        setDirectoryError(peopleError(reason, '没有保存成功，请稍后再试。'))
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="board company-settings">
      <PageHeader title="公司设置" />
      {companies && companies.length > 1 && (
        <Toolbar label="公司">
          <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)} options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
        </Toolbar>
      )}
      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" compact />}
      {org && allowed === null && <Loading label="正在读取…" />}
      {org && allowed === false && <EmptyState title="公司设置只有公司超级管理员可以修改" compact />}
      {org && allowed && <>
        {notice && <p className="board-notice" role="status">{notice}</p>}
        <Card title="公司名称">
          <p className="company-settings__name">{companyName || '—'}</p>
        </Card>
        <Card title="加入申请">
          {directory.status === 'loading' && <Loading compact label="正在读取…" />}
          {directory.status === 'error' && <ErrorState compact message={directory.message} onRetry={() => void loadDirectory()} />}
          {directory.status === 'ready' && (
            <Switch label="允许在小程序里搜索到本公司并申请加入" checked={directory.value.public_join_enabled} disabled={saving}
              onChange={next => void toggle(next)} />
          )}
          {directoryError && <p className="board-error" role="alert">{directoryError}</p>}
        </Card>
        <Card title="超级管理员" actions={<Button variant="primary" size="sm" onClick={() => setAdding(true)}>添加</Button>}>
          {admins.status === 'loading' && <div className="sa-skeleton" role="status" aria-label="正在读取名单">{[0, 1].map(i => <span key={i} className="sa-skeleton__row" />)}</div>}
          {admins.status === 'error' && <ErrorState compact message={admins.message} onRetry={() => void loadAdmins()} />}
          {admins.status === 'ready' && (admins.value.length === 0
            ? <EmptyState compact title="还没有超级管理员" />
            : <ul className="sa-list" aria-label="超级管理员名单">{admins.value.map(item => <li key={item.userId} className="sa-list__item">
              <span className="sa-list__avatar" aria-hidden="true">{item.displayName.slice(0, 1)}</span>
              <span className="sa-list__who"><strong className="sa-list__name" title={item.displayName}>{item.displayName}</strong><span className="sa-list__phone">{item.phoneMasked ? displayPhone(item.phoneMasked) : '—'}</span></span>
              {item.status === 'DISABLED' ? <Pill tone="neutral">已停用</Pill>
                : item.wechatBound ? <Pill tone="ok">微信已绑定</Pill> : <Pill tone="neutral" dot={false} className="pill-outline">未登录过</Pill>}
            </li>)}</ul>)}
        </Card>
        <SuperAdminsDrawer open={adding} organization={{ id: org, name: companyName }} canAdd initialView="add"
          onClose={() => setAdding(false)} onChanged={() => void loadAdmins()} />
      </>}
    </section>
  )
}

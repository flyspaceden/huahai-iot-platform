import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Button, ErrorState, Loading, PageHeader, ProgressRing, Segmented, Switch, cx } from '../design'
import { CategoryIcon, RoleIcon, diffItems, itemsIn, labels, sameSet, tierCount } from './model'
import { FACTORY_ROLE_ITEMS, ROLE_ORDER, TIER_LABELS, newKey, rolesApi, type PermissionCatalog, type PermissionItem, type RoleCode, type RoleDefinition, type Tier } from './roles.api'
import './roles.css'

type View = 'role' | 'category'
type Drafts = Partial<Record<RoleCode, string[]>>
const TIERS: Tier[] = ['d', 'a', 'o']

function reasonOf(reason: unknown) {
  const value = reason as { reasonCode?: unknown; status?: unknown } | null
  return { code: typeof value?.reasonCode === 'string' ? value.reasonCode : '', status: typeof value?.status === 'number' ? value.status : 0 }
}
function saveError(reason: unknown): { message: string; uncertain: boolean; conflict: boolean } {
  const { code, status } = reasonOf(reason)
  if (code === 'ROLE_NOT_EDITABLE') return { message: '公司超级管理员恒为本公司全部功能，不能修改。', uncertain: false, conflict: false }
  if (/VERSION|CONFLICT/.test(code) || status === 409) return { message: '这个职责刚被别人改过，已显示最新内容；你的改动还在，请核对后再保存。', uncertain: false, conflict: true }
  if (status === 403 || /FORBIDDEN/.test(code)) return { message: '只有平台超级管理员可以修改职责默认。', uncertain: false, conflict: false }
  if (status === 401) return { message: '登录已过期，请重新登录后再保存。', uncertain: false, conflict: false }
  if (status >= 400 && status < 500) return { message: '这次改动没有保存成功，请核对后重试。', uncertain: false, conflict: false }
  return { message: '保存结果暂未确认，请再点一次“保存”核对，不会重复保存。', uncertain: true, conflict: false }
}

/** 平台“职责设置”：按职责看（一个职责的全部权限）/ 按类别看（7 个职责在一类里的矩阵）；改动汇总在底部，保存后立即对所有公司生效。 */
export default function RoleSettingsPage() {
  const [catalog, setCatalog] = useState<PermissionCatalog | null>(null)
  const [roles, setRoles] = useState<RoleDefinition[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [view, setView] = useState<View>('role')
  const [roleCode, setRoleCode] = useState<RoleCode>('FARMER')
  const [tier, setTier] = useState<Tier>('d')
  const [categoryId, setCategoryId] = useState(3)
  const [drafts, setDrafts] = useState<Drafts>({})
  const [impact, setImpact] = useState<Partial<Record<RoleCode, { people: number; companies: number }>>>({})
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const commands = useRef<Partial<Record<RoleCode, { body: string; key: string }>>>({})

  useEffect(() => {
    let alive = true
    setLoadError('')
    Promise.all([rolesApi.permissionItems(), rolesApi.roleDefinitions()])
      .then(([nextCatalog, nextRoles]) => { if (alive) { setCatalog(nextCatalog); setRoles(nextRoles) } })
      .catch(() => { if (alive) setLoadError('职责和权限清单没有读取成功。') })
    return () => { alive = false }
  }, [attempt])

  const allKeys = useMemo(() => new Set(catalog?.items.map(item => item.key) ?? []), [catalog])
  const roleOf = useCallback((code: RoleCode) => roles?.find(role => role.role_code === code), [roles])
  const savedOf = useCallback((code: RoleCode): Set<string> => {
    const role = roleOf(code)
    return !role ? new Set() : role.editable ? new Set(role.item_keys) : new Set(allKeys)
  }, [roleOf, allKeys])
  const desiredOf = useCallback((code: RoleCode): Set<string> => (drafts[code] ? new Set(drafts[code]) : savedOf(code)), [drafts, savedOf])

  const putDraft = (code: RoleCode, next: Set<string>) => {
    if (!catalog || !roleOf(code)?.editable) return
    setNotice('')
    setDrafts(prior => {
      const copy = { ...prior }
      if (sameSet(next, savedOf(code))) delete copy[code]
      else copy[code] = catalog.items.map(item => item.key).filter(key => next.has(key))
      return copy
    })
  }
  const setItems = (code: RoleCode, keys: string[], on: boolean) => {
    const next = desiredOf(code)
    for (const key of keys) { if (on) next.add(key); else next.delete(key) }
    putDraft(code, next)
  }

  const changes = useMemo(() => !catalog || !roles ? [] : ROLE_ORDER.filter(code => drafts[code]).map(code => {
    const role = roles.find(item => item.role_code === code)!
    return { code, role, ...diffItems(catalog, savedOf(code), new Set(drafts[code])) }
  }), [catalog, roles, drafts, savedOf])

  // 保存前预览影响范围：改动停下 400ms 后向服务端试算（不写入）；读不到时沿用职责当前人数
  const draftKey = JSON.stringify(drafts)
  useEffect(() => {
    if (!roles) return
    const timer = window.setTimeout(() => {
      for (const code of ROLE_ORDER) {
        const keys = drafts[code], role = roles.find(item => item.role_code === code)
        if (!keys || !role) continue
        rolesApi.preview(code, keys, role.version)
          .then(result => setImpact(prior => ({ ...prior, [code]: { people: result.people_count, companies: result.company_count } })))
          .catch(() => { /* 预览失败不影响保存，显示职责当前人数 */ })
      }
    }, 400)
    return () => window.clearTimeout(timer)
  }, [draftKey, roles])

  async function reloadRoles() {
    try {
      const fresh = await rolesApi.roleDefinitions()
      setRoles(fresh)
      setDrafts(prior => {
        const copy: Drafts = {}
        for (const code of ROLE_ORDER) {
          const keys = prior[code], role = fresh.find(item => item.role_code === code)
          if (keys && role?.editable && !sameSet(new Set(keys), new Set(role.item_keys))) copy[code] = keys
        }
        return copy
      })
    } catch { /* 保留当前内容，下次保存仍按旧版本，由服务端再次提示 */ }
  }

  async function save() {
    if (busy || !changes.length || !catalog) return
    setBusy(true); setError(''); setNotice('')
    const done: string[] = []
    try {
      for (const change of changes) {
        const keys = drafts[change.code]!
        const body = JSON.stringify([keys, change.role.version])
        const command = commands.current[change.code]?.body === body ? commands.current[change.code]! : { body, key: newKey() }
        commands.current[change.code] = command
        const result = await rolesApi.save(change.code, keys, change.role.version, command.key)
        delete commands.current[change.code]
        setRoles(prior => prior?.map(role => role.role_code === change.code ? { ...role, version: result.version, item_keys: [...keys], people_count: result.people_count, company_count: result.company_count } : role) ?? prior)
        setDrafts(prior => { const copy = { ...prior }; delete copy[change.code]; return copy })
        setImpact(prior => ({ ...prior, [change.code]: { people: result.people_count, companies: result.company_count } }))
        done.push(`${change.role.name}（${result.company_count} 家公司 ${result.people_count} 人）`)
      }
      setNotice(`已保存，立即生效：${done.join('、')}`)
    } catch (reason) {
      const failure = saveError(reason)
      setError(failure.message)
      if (done.length) setNotice(`已保存：${done.join('、')}`)
      if (!failure.uncertain) commands.current = {}
      if (failure.conflict) await reloadRoles()
    } finally {
      setBusy(false)
    }
  }
  const discard = () => { setDrafts({}); setError(''); commands.current = {} }

  const header = (
    <PageHeader eyebrow="人员与公司 · 平台" title="职责设置"
      actions={<Segmented label="看法" value={view} onChange={next => setView(next as View)} options={[{ value: 'role', label: '按职责看' }, { value: 'category', label: '按类别看' }]} />} />
  )
  if (loadError) return <section className="roles-page">{header}<ErrorState message={loadError} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" /></section>
  if (!catalog || !roles) return <section className="roles-page">{header}<Loading label="正在读取职责…" /></section>

  const total = catalog.items.length
  const role = roleOf(roleCode) ?? roles[0]
  const desired = desiredOf(role.role_code), saved = savedOf(role.role_code)
  const factory = new Set(role.editable ? FACTORY_ROLE_ITEMS[role.role_code] ?? [] : allKeys)

  const switchRow = (code: RoleCode, editable: boolean, item: PermissionItem) => {
    const on = desired.has(item.key), changed = on !== saved.has(item.key)
    return <Switch key={item.key} label={item.label} checked={on} disabled={!editable} onChange={value => setItems(code, [item.key], value)}
      fieldClassName={cx('roles-row', changed && (on ? 'is-added' : 'is-removed'))} className={cx(changed && 'is-changed')} />
  }

  const byRole = (
    <div className="roles-layout">
      <nav className="roles-nav" aria-label="职责">
        <p className="roles-nav__title">7 个职责</p>
        {roles.map(item => {
          const active = item.role_code === role.role_code, on = desiredOf(item.role_code).size
          return (
            <button key={item.role_code} type="button" className={cx('roles-nav__item', active && 'is-active')} aria-pressed={active} onClick={() => setRoleCode(item.role_code)}>
              <span className="roles-nav__icon"><RoleIcon code={item.role_code} /></span>
              <span className="roles-nav__text"><span className="roles-nav__name">{item.name}</span><span className="roles-nav__who" title={item.who}>{item.who}</span></span>
              <span className="roles-nav__count">{on}/{total}</span>
              {drafts[item.role_code] && <span className="roles-nav__dot" role="img" aria-label="有未保存的改动" />}
            </button>
          )
        })}
      </nav>
      <div className="roles-main">
        <section className="roles-hero" aria-label={`${role.name}概况`}>
          <ProgressRing size="lg" display="percent" value={desired.size} total={total} label={`${role.name}已开 ${desired.size} / ${total} 项`} />
          <div className="roles-hero__text">
            <div className="roles-hero__title"><h2>{role.name}</h2><span className="roles-hero__count">已开 {desired.size} / {total} 项</span></div>
            <p className="roles-hero__who">{role.who} · 主要用{role.device}</p>
          </div>
          {role.editable && <Button onClick={() => putDraft(role.role_code, new Set(factory))} disabled={sameSet(desired, factory)}>恢复默认</Button>}
        </section>
        {!role.editable && <p className="roles-locked" role="note">公司超级管理员恒为本公司全部功能，这里不能修改。</p>}
        <Segmented label="层级" value={tier} onChange={next => setTier(next as Tier)} options={TIERS.map(value => ({ value, label: TIER_LABELS[value], count: tierCount(catalog, value) }))} />
        <div className="roles-cards">
          {catalog.categories.map(category => {
            const items = itemsIn(catalog, category.id, tier)
            if (!items.length) return null
            const on = items.filter(item => desired.has(item.key)).length
            const allOn = on === items.length
            return (
              <section key={category.id} className="roles-card" aria-label={category.name}>
                <header className="roles-card__head">
                  <span className="roles-icon-tile"><CategoryIcon icon={category.icon} /></span>
                  <h3 className="roles-card__title">{category.name}</h3>
                  {role.editable && items.length > 1 && <button type="button" className="roles-link" aria-label={`${category.name}${allOn ? '全关' : '全开'}`} onClick={() => setItems(role.role_code, items.map(item => item.key), !allOn)}>{allOn ? '全关' : '全开'}</button>}
                  <ProgressRing value={on} total={items.length} label={`${category.name}已开 ${on} / ${items.length} 项`} />
                </header>
                <div className="roles-card__rows">{items.map(item => switchRow(role.role_code, role.editable, item))}</div>
              </section>
            )
          })}
        </div>
      </div>
    </div>
  )

  const category = catalog.categories.find(item => item.id === categoryId) ?? catalog.categories[0]
  const rows = itemsIn(catalog, category.id)
  const byCategory = (
    <div className="roles-layout">
      <nav className="roles-nav" aria-label="类别">
        <p className="roles-nav__title">{catalog.categories.length} 类权限</p>
        {catalog.categories.map(item => {
          const active = item.id === category.id
          return (
            <button key={item.id} type="button" className={cx('roles-nav__item', 'roles-nav__item--compact', active && 'is-active')} aria-pressed={active} onClick={() => setCategoryId(item.id)}>
              <span className="roles-nav__glyph"><CategoryIcon icon={item.icon} size={18} /></span>
              <span className="roles-nav__text"><span className="roles-nav__name" title={item.name}>{item.name}</span></span>
              <span className="roles-nav__count">{itemsIn(catalog, item.id).length}</span>
            </button>
          )
        })}
      </nav>
      <div className="roles-main">
        <section className="roles-matrix" aria-label={`${category.name}：各职责`}>
          <div className="roles-matrix__scroll">
            <div className="roles-matrix__grid" role="table" aria-label={`${category.name}：各职责`}>
              <div className="roles-matrix__row roles-matrix__row--head" role="row">
                <div className="roles-matrix__corner" role="columnheader">
                  <span className="roles-icon-tile roles-icon-tile--lg"><CategoryIcon icon={category.icon} size={22} /></span>
                  <h2>{category.name}</h2>
                </div>
                {roles.map(item => {
                  const mine = desiredOf(item.role_code), on = rows.filter(row => mine.has(row.key)).length
                  return (
                    <div key={item.role_code} className="roles-matrix__role" role="columnheader">
                      <span className="roles-matrix__role-icon"><RoleIcon code={item.role_code} size={18} /></span>
                      <span className="roles-matrix__role-name">{item.name}</span>
                      <span className="roles-matrix__role-count">{on}/{rows.length}</span>
                    </div>
                  )
                })}
              </div>
              {rows.map(row => (
                <div key={row.key} className="roles-matrix__row" role="row">
                  <div className="roles-matrix__label" role="rowheader"><span>{row.label}</span><span className="roles-tag">{TIER_LABELS[row.tier]}</span></div>
                  {roles.map(item => {
                    const on = desiredOf(item.role_code).has(row.key), changed = on !== savedOf(item.role_code).has(row.key)
                    return (
                      <div key={item.role_code} className="roles-matrix__cell" role="cell">
                        <button type="button" className={cx('roles-dot', on && 'is-on', changed && 'is-changed')} aria-pressed={on} aria-label={`${item.name} · ${row.label}`}
                          disabled={!item.editable} title={item.editable ? undefined : '公司超级管理员恒为全部功能'} onClick={() => setItems(item.role_code, [row.key], !on)}>
                          <span className="roles-dot__mark" aria-hidden="true"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12l5 5L19 7" /></svg></span>
                        </button>
                      </div>
                    )
                  })}
                </div>
              ))}
            </div>
          </div>
        </section>
      </div>
    </div>
  )

  return (
    <section className="roles-page">
      {header}
      {view === 'role' ? byRole : byCategory}
      {notice && <p className="roles-notice" role="status">{notice}</p>}
      <section className="roles-changes" aria-label="改动摘要">
        <div className="roles-changes__text">
          {!changes.length
            ? <span className="roles-muted">{view === 'role' ? '没有改动' : '点圆点即可给某个职责开或关这一项'}</span>
            : changes.map(change => {
              const counts = impact[change.code] ?? { people: change.role.people_count, companies: change.role.company_count }
              return (
                <p key={change.code} className="roles-changes__line">
                  <strong>{change.role.name}将</strong>
                  {change.added.length > 0 && <span className="roles-chip roles-chip--add">增加：{labels(change.added)}</span>}
                  {change.removed.length > 0 && <span className="roles-chip roles-chip--remove">去掉：{labels(change.removed)}</span>}
                  <span className="roles-changes__impact">{` · 影响 ${counts.companies} 家公司 ${counts.people} 人`}</span>
                </p>
              )
            })}
          {error && <p className="roles-error" role="alert">{error}</p>}
        </div>
        <div className="roles-changes__actions">
          <Button onClick={discard} disabled={!changes.length || busy}>撤销改动</Button>
          <Button variant="primary" onClick={() => void save()} disabled={!changes.length} loading={busy}>{busy ? '正在保存…' : '保存'}</Button>
        </div>
      </section>
    </section>
  )
}

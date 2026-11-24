import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Button, ErrorState, Loading, PageHeader, ProgressRing, Segmented, Switch, TextField, cx } from '../design'
import { CategoryIcon, RoleIcon, diffItems, itemsIn, labels, sameSet, shortLabel, tierCount } from './model'
import {
  FACTORY_ROLE_ITEMS, ROLE_INFO_FIELDS, ROLE_INFO_LIMITS, ROLE_ORDER, LOCKED_ROLE_NOTES, TIER_LABELS, followedBy, newKey, rolesApi,
  type PermissionCatalog, type PermissionItem, type RoleChangeEvent, type RoleCode, type RoleDefinition, type RoleInfo, type Tier,
} from './roles.api'
import './roles.css'

type View = 'role' | 'category'
/**
 * 草稿只记“差异”：项 → 期望开 / 关（相对于读到的职责默认）。版本冲突重读后把差异重新套到最新的默认上，
 * 别人刚改的项不会被这份草稿整体覆盖回去；底部摘要也只显示自己的改动。
 */
type Delta = Record<string, boolean>
type Drafts = Partial<Record<RoleCode, Delta>>
/** 名称 / 说明草稿：输入框里的原文（保存时去掉首尾空白）。 */
type InfoDrafts = Partial<Record<RoleCode, RoleInfo>>
type InfoField = keyof RoleInfo
const TIERS: Tier[] = ['d', 'a', 'o']
const INFO_LABELS: Record<InfoField, string> = { name: '名称', who: '现实里是谁', device: '主要用' }

/** 与已保存内容不同的名称 / 说明字段（去掉首尾空白后比较）。 */
function infoChange(role: RoleDefinition | undefined, draft?: RoleInfo): RoleInfo {
  const change: RoleInfo = {}
  if (!role || !draft) return change
  for (const field of ROLE_INFO_FIELDS) {
    const value = draft[field]?.trim()
    if (value !== undefined && value !== role[field]) change[field] = value
  }
  return change
}
function infoErrors(draft?: RoleInfo): Partial<Record<InfoField, string>> {
  const errors: Partial<Record<InfoField, string>> = {}
  for (const field of ROLE_INFO_FIELDS) {
    const value = draft?.[field]
    if (value === undefined) continue
    if (!value.trim()) errors[field] = `${INFO_LABELS[field]}不能为空`
    else if (value.trim().length > ROLE_INFO_LIMITS[field]) errors[field] = `${INFO_LABELS[field]}最多 ${ROLE_INFO_LIMITS[field]} 个字`
  }
  return errors
}
const historyTime = (at: string) => Number.isFinite(Date.parse(at))
  ? new Date(at).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  : '时间未确认'

function applyDelta(saved: ReadonlySet<string>, delta?: Delta): Set<string> {
  const next = new Set(saved)
  for (const [key, on] of Object.entries(delta ?? {})) { if (on) next.add(key); else next.delete(key) }
  return next
}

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

/** 平台“职责设置”：按职责看（一个职责的全部权限）/ 按类别看（8 个职责在一类里的矩阵）；改动汇总在底部，保存后立即对所有公司生效。 */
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
  const [infos, setInfos] = useState<InfoDrafts>({})
  const [editing, setEditing] = useState(false)
  const [history, setHistory] = useState<{ code: RoleCode; items: RoleChangeEvent[] } | { code: RoleCode; failed: true } | null>(null)
  const [historyTick, setHistoryTick] = useState(0)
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
    return !role ? new Set() : role.editable || role.role_code !== 'COMPANY_ADMIN' ? new Set(role.item_keys) : new Set(allKeys)
  }, [roleOf, allKeys])
  const desiredOf = useCallback((code: RoleCode): Set<string> => applyDelta(savedOf(code), drafts[code]), [drafts, savedOf])

  // 背后的码与另一项相同的项（查看接入消息与拒绝 ↔ 看读数和曲线）：不单独开关，跟随那一项
  const leaderOf = useCallback((item: PermissionItem): string | undefined => {
    const key = followedBy(item)
    return key && allKeys.has(key) ? key : undefined
  }, [allKeys])
  const followerKeys = useMemo(() => new Set(catalog?.items.filter(item => leaderOf(item)).map(item => item.key) ?? []), [catalog, leaderOf])
  const independent = useMemo<PermissionCatalog | null>(() => catalog && { ...catalog, items: catalog.items.filter(item => !followerKeys.has(item.key)) }, [catalog, followerKeys])

  /** 只留与默认不同的差异；只剩跟随项差异时整份丢弃（跟随项随主项一起提交）。 */
  const normalize = useCallback((delta: Delta, saved: ReadonlySet<string>): Delta | undefined => {
    const kept = Object.fromEntries(Object.entries(delta).filter(([key, on]) => on !== saved.has(key)))
    return Object.keys(kept).some(key => !followerKeys.has(key)) ? kept : undefined
  }, [followerKeys])
  const putDelta = (code: RoleCode, delta: Delta) => {
    if (!catalog || !roleOf(code)?.editable) return
    setNotice('')
    setDrafts(prior => {
      const copy = { ...prior }, next = normalize({ ...prior[code], ...delta }, savedOf(code))
      if (next) copy[code] = next
      else delete copy[code]
      return copy
    })
  }
  /** 开 / 关若干项；主项连带它的跟随项。跟随项本身不能单独改。 */
  const setItems = (code: RoleCode, keys: string[], on: boolean) => {
    if (!catalog) return
    const delta: Delta = {}
    for (const key of keys) {
      if (followerKeys.has(key)) continue
      delta[key] = on
      for (const item of catalog.items) if (leaderOf(item) === key) delta[item.key] = on
    }
    putDelta(code, delta)
  }
  const restoreFactory = (code: RoleCode, factory: ReadonlySet<string>) => {
    if (!catalog) return
    setNotice('')
    const saved = savedOf(code), delta: Delta = {}
    for (const item of catalog.items) if (factory.has(item.key) !== saved.has(item.key)) delta[item.key] = factory.has(item.key)
    setDrafts(prior => { const copy = { ...prior }, next = normalize(delta, saved); if (next) copy[code] = next; else delete copy[code]; return copy })
  }

  const changes = useMemo(() => !independent || !roles ? [] : ROLE_ORDER.filter(code => drafts[code] || infos[code]).map(code => {
    const role = roles.find(item => item.role_code === code)!
    const info = role.editable ? infoChange(role, infos[code]) : {}
    return { code, role, info, ...diffItems(independent, savedOf(code), desiredOf(code)) }
  }).filter(change => change.added.length || change.removed.length || Object.keys(change.info).length), [independent, roles, drafts, infos, savedOf, desiredOf])
  const invalidInfo = ROLE_ORDER.some(code => Object.keys(infoErrors(infos[code])).length > 0)
  const setInfo = (code: RoleCode, field: InfoField, value: string) => {
    setNotice('')
    setInfos(prior => ({ ...prior, [code]: { ...prior[code], [field]: value } }))
  }
  const keysFor = (code: RoleCode) => catalog ? catalog.items.map(item => item.key).filter(key => desiredOf(code).has(key)) : []

  // 保存前预览影响范围：改动停下 400ms 后向服务端试算（不写入）；读不到时沿用职责当前人数
  const draftKey = JSON.stringify(drafts)
  useEffect(() => {
    if (!roles) return
    const timer = window.setTimeout(() => {
      for (const code of ROLE_ORDER) {
        const role = roles.find(item => item.role_code === code)
        if (!drafts[code] || !role) continue
        rolesApi.preview(code, keysFor(code), role.version)
          .then(result => setImpact(prior => ({ ...prior, [code]: { people: result.people_count, companies: result.company_count } })))
          .catch(() => { /* 预览失败不影响保存，显示职责当前人数 */ })
      }
    }, 400)
    return () => window.clearTimeout(timer)
  }, [draftKey, roles])

  // 修改记录：按职责看时读当前职责最近 20 条；保存成功后重读
  const historyReady = Boolean(catalog && roles)
  useEffect(() => {
    if (!historyReady || view !== 'role') return
    let alive = true
    rolesApi.events(roleCode, 20)
      .then(items => { if (alive) setHistory({ code: roleCode, items }) })
      .catch(() => { if (alive) setHistory({ code: roleCode, failed: true }) })
    return () => { alive = false }
  }, [historyReady, view, roleCode, historyTick])

  async function reloadRoles() {
    try {
      const fresh = await rolesApi.roleDefinitions()
      setRoles(fresh)
      // 差异重新套到最新默认上：别人已经做了同样改动的项自动消掉，其余保留
      setDrafts(prior => {
        const copy: Drafts = {}
        for (const code of ROLE_ORDER) {
          const delta = prior[code], role = fresh.find(item => item.role_code === code)
          const next = delta && role?.editable ? normalize(delta, new Set(role.item_keys)) : undefined
          if (next) copy[code] = next
        }
        return copy
      })
      // 名称 / 说明草稿：与最新内容相同的字段消掉，其余保留
      setInfos(prior => {
        const copy: InfoDrafts = {}
        for (const code of ROLE_ORDER) {
          const role = fresh.find(item => item.role_code === code), draft = prior[code]
          if (!draft || !role?.editable) continue
          const kept = Object.fromEntries(ROLE_INFO_FIELDS.filter(field => draft[field] !== undefined && draft[field]!.trim() !== role[field]).map(field => [field, draft[field]]))
          if (Object.keys(kept).length) copy[code] = kept
        }
        return copy
      })
    } catch { /* 保留当前内容，下次保存仍按旧版本，由服务端再次提示 */ }
  }

  async function save() {
    if (busy || !changes.length || !catalog || invalidInfo) return
    setBusy(true); setError(''); setNotice('')
    const done: string[] = []
    try {
      for (const change of changes) {
        const keys = keysFor(change.code)
        const body = JSON.stringify([keys, change.role.version, change.info])
        const command = commands.current[change.code]?.body === body ? commands.current[change.code]! : { body, key: newKey() }
        commands.current[change.code] = command
        const result = await rolesApi.save(change.code, keys, change.role.version, command.key, change.info)
        delete commands.current[change.code]
        setRoles(prior => prior?.map(role => role.role_code === change.code ? { ...role, ...change.info, version: result.version, item_keys: [...keys], people_count: result.people_count, company_count: result.company_count } : role) ?? prior)
        setDrafts(prior => { const copy = { ...prior }; delete copy[change.code]; return copy })
        setInfos(prior => { const copy = { ...prior }; delete copy[change.code]; return copy })
        setImpact(prior => ({ ...prior, [change.code]: { people: result.people_count, companies: result.company_count } }))
        done.push(`${change.info.name ?? change.role.name}（${result.company_count} 家公司 ${result.people_count} 人）`)
      }
      setEditing(false)
      setNotice(`已保存，立即生效：${done.join('、')}`)
    } catch (reason) {
      const failure = saveError(reason)
      setError(failure.message)
      if (done.length) setNotice(`已保存：${done.join('、')}`)
      if (!failure.uncertain) commands.current = {}
      if (failure.conflict) await reloadRoles()
    } finally {
      setBusy(false)
      if (done.length) setHistoryTick(value => value + 1)
    }
  }
  const discard = () => { setDrafts({}); setInfos({}); setEditing(false); setError(''); commands.current = {} }

  const header = (
    <PageHeader eyebrow="人员与公司 · 平台" title="职责设置"
      actions={<Segmented label="看法" value={view} onChange={next => setView(next as View)} options={[{ value: 'role', label: '按职责看' }, { value: 'category', label: '按类别看' }]} />} />
  )
  if (loadError) return <section className="roles-page">{header}<ErrorState message={loadError} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" /></section>
  if (!catalog || !roles) return <section className="roles-page">{header}<Loading label="正在读取职责…" /></section>

  const total = catalog.items.length
  const role = roleOf(roleCode) ?? roles[0]
  const desired = desiredOf(role.role_code), saved = savedOf(role.role_code)
  const factory = new Set(role.editable ? FACTORY_ROLE_ITEMS[role.role_code] ?? [] : saved)
  const roleDraft = role.editable ? infos[role.role_code] : undefined
  const shown = { name: roleDraft?.name ?? role.name, who: roleDraft?.who ?? role.who, device: roleDraft?.device ?? role.device }
  const heroErrors = infoErrors(roleDraft)
  const events = history && history.code === role.role_code ? history : null
  const historySection = (
    <section className="roles-history" aria-label="修改记录">
      <h3 className="roles-history__title">修改记录</h3>
      {!events
        ? <p className="roles-muted">正在读取修改记录…</p>
        : 'failed' in events
          ? <p className="roles-muted">修改记录暂时没有读到，稍后刷新再看。</p>
          : !events.items.length
            ? <p className="roles-muted">还没有修改记录</p>
            : (
              <ol className="roles-history__list">
                {events.items.map((event, index) => (
                  <li key={`${event.at}-${index}`} className="roles-history__item">
                    <span className="roles-history__meta">{historyTime(event.at)} · {event.actor_name}</span>
                    <span className="roles-history__what">
                      {event.renamed && <span className="roles-chip roles-chip--info">改名：{event.renamed.from} → {event.renamed.to}</span>}
                      {event.added.length > 0 && <span className="roles-chip roles-chip--add">增加：{event.added.map(shortLabel).join('、')}</span>}
                      {event.removed.length > 0 && <span className="roles-chip roles-chip--remove">去掉：{event.removed.map(shortLabel).join('、')}</span>}
                      {!event.renamed && !event.added.length && !event.removed.length && <span className="roles-muted">改了说明</span>}
                    </span>
                  </li>
                ))}
              </ol>
            )}
    </section>
  )

  const leaderLabel = (key: string) => catalog.items.find(item => item.key === key)?.label ?? '相关项'
  const switchRow = (code: RoleCode, editable: boolean, item: PermissionItem) => {
    const leader = leaderOf(item)
    if (leader) {
      return <Switch key={item.key} label={item.label} checked={desired.has(leader)} disabled onChange={() => { /* 跟随另一项，不单独开关 */ }}
        fieldClassName="roles-row" aside={<span className="roles-muted roles-follow">跟随“{leaderLabel(leader)}”</span>} />
    }
    const on = desired.has(item.key), changed = on !== saved.has(item.key)
    return <Switch key={item.key} label={item.label} checked={on} disabled={!editable} onChange={value => setItems(code, [item.key], value)}
      fieldClassName={cx('roles-row', changed && (on ? 'is-added' : 'is-removed'))} className={cx(changed && 'is-changed')} />
  }

  const byRole = (
    <div className="roles-layout">
      <nav className="roles-nav" aria-label="职责">
        <p className="roles-nav__title">{roles.length} 个职责</p>
        {roles.map(item => {
          const active = item.role_code === role.role_code, on = desiredOf(item.role_code).size
          return (
            <button key={item.role_code} type="button" className={cx('roles-nav__item', active && 'is-active')} aria-pressed={active} onClick={() => { setRoleCode(item.role_code); setEditing(false) }}>
              <span className="roles-nav__icon"><RoleIcon code={item.role_code} /></span>
              <span className="roles-nav__text"><span className="roles-nav__name">{item.name}</span><span className="roles-nav__who" title={item.who}>{item.who}</span></span>
              <span className="roles-nav__count">{on}/{total}</span>
              {(drafts[item.role_code] || Object.keys(infoChange(item, infos[item.role_code])).length > 0) && <span className="roles-nav__dot" role="img" aria-label="有未保存的改动" />}
            </button>
          )
        })}
      </nav>
      <div className="roles-main">
        <section className="roles-hero" aria-label={`${role.name}概况`}>
          <ProgressRing size="lg" display="percent" value={desired.size} total={total} label={`${role.name}已开 ${desired.size} / ${total} 项`} />
          <div className="roles-hero__text">
            <div className="roles-hero__title"><h2>{shown.name}</h2><span className="roles-hero__count">已开 {desired.size} / {total} 项</span></div>
            {editing && role.editable
              ? (
                <div className="roles-hero__edit">
                  {ROLE_INFO_FIELDS.map(field => (
                    <TextField key={field} label={INFO_LABELS[field]} value={shown[field]} maxLength={ROLE_INFO_LIMITS[field]} error={heroErrors[field]}
                      onChange={event => setInfo(role.role_code, field, event.target.value)} />
                  ))}
                </div>
              )
              : <p className="roles-hero__who">{shown.who} · 主要用{shown.device}</p>}
          </div>
          {role.editable && (
            <div className="roles-hero__actions">
              <Button onClick={() => setEditing(value => !value)} aria-expanded={editing}>{editing ? '收起' : '改名称和说明'}</Button>
              <Button onClick={() => restoreFactory(role.role_code, factory)} disabled={sameSet(desired, factory)}>恢复默认</Button>
            </div>
          )}
        </section>
        {!role.editable && <p className="roles-locked" role="note">{LOCKED_ROLE_NOTES[role.role_code] ?? '这个职责固定，不能修改。'}</p>}
        <Segmented label="层级" value={tier} onChange={next => setTier(next as Tier)} options={TIERS.map(value => ({ value, label: TIER_LABELS[value], count: tierCount(catalog, value) }))} />
        <div className="roles-cards">
          {catalog.categories.map(category => {
            const items = itemsIn(catalog, category.id, tier)
            if (!items.length) return null
            const shownOn = (item: PermissionItem) => desired.has(leaderOf(item) ?? item.key)
            const on = items.filter(shownOn).length
            const toggles = items.filter(item => !leaderOf(item))
            const allOn = toggles.every(item => desired.has(item.key))
            return (
              <section key={category.id} className="roles-card" aria-label={category.name}>
                <header className="roles-card__head">
                  <span className="roles-icon-tile"><CategoryIcon icon={category.icon} /></span>
                  <h3 className="roles-card__title">{category.name}</h3>
                  {role.editable && toggles.length > 1 && <button type="button" className="roles-link" aria-label={`${category.name}${allOn ? '全关' : '全开'}`} onClick={() => setItems(role.role_code, toggles.map(item => item.key), !allOn)}>{allOn ? '全关' : '全开'}</button>}
                  <ProgressRing value={on} total={items.length} label={`${category.name}已开 ${on} / ${items.length} 项`} />
                </header>
                <div className="roles-card__rows">{items.map(item => switchRow(role.role_code, role.editable, item))}</div>
              </section>
            )
          })}
        </div>
        {historySection}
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
                  const mine = desiredOf(item.role_code), on = rows.filter(row => mine.has(leaderOf(row) ?? row.key)).length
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
                  <div className="roles-matrix__label" role="rowheader"><span>{row.label}</span><span className="roles-tag">{TIER_LABELS[row.tier]}</span>{leaderOf(row) && <span className="roles-muted roles-follow">跟随“{leaderLabel(leaderOf(row)!)}”</span>}</div>
                  {roles.map(item => {
                    const leader = leaderOf(row), key = leader ?? row.key
                    const on = desiredOf(item.role_code).has(key), changed = on !== savedOf(item.role_code).has(key)
                    return (
                      <div key={item.role_code} className="roles-matrix__cell" role="cell">
                        <button type="button" className={cx('roles-dot', on && 'is-on', changed && !leader && 'is-changed')} aria-pressed={on} aria-label={`${item.name} · ${row.label}`}
                          disabled={!item.editable || Boolean(leader)} title={leader ? `跟随“${leaderLabel(leader)}”` : item.editable ? undefined : item.role_code === 'COMPANY_ADMIN' ? '公司超级管理员恒为全部功能' : LOCKED_ROLE_NOTES[item.role_code]} onClick={() => setItems(item.role_code, [row.key], !on)}>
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
              const itemsChanged = change.added.length > 0 || change.removed.length > 0
              return (
                <p key={change.code} className="roles-changes__line">
                  <strong>{change.role.name}将</strong>
                  {change.info.name && <span className="roles-chip roles-chip--info">改名为“{change.info.name}”</span>}
                  {(change.info.who !== undefined || change.info.device !== undefined) && <span className="roles-chip roles-chip--info">更新说明</span>}
                  {change.added.length > 0 && <span className="roles-chip roles-chip--add">增加：{labels(change.added)}</span>}
                  {change.removed.length > 0 && <span className="roles-chip roles-chip--remove">去掉：{labels(change.removed)}</span>}
                  {itemsChanged && <span className="roles-changes__impact">{` · 影响 ${counts.companies} 家公司 ${counts.people} 人`}</span>}
                </p>
              )
            })}
          {error && <p className="roles-error" role="alert">{error}</p>}
        </div>
        <div className="roles-changes__actions">
          <Button onClick={discard} disabled={!changes.length || busy}>撤销改动</Button>
          <Button variant="primary" onClick={() => void save()} disabled={!changes.length || invalidInfo} loading={busy}>{busy ? '正在保存…' : '保存'}</Button>
        </div>
      </section>
    </section>
  )
}

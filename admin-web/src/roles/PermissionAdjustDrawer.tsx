import { useCallback, useEffect, useMemo, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Drawer, ErrorState, Loading, Pill, Segmented, Switch, TextField, cx } from '../design'
import { plainError } from '../pondBoard/api'
import { CategoryIcon, diffItems, itemsIn, labels, sameSet } from './model'
import { TIER_LABELS, followedBy, roleLabel, rolesApi, useRoleCatalog, type MemberAdjustments, type PermissionItem, type Tier } from './roles.api'
import './roles.css'

export interface AdjustTarget { membership_id: string; name: string; role_code: string; scope?: string }

/**
 * 个人调整（公司超级管理员 / 进入公司的平台超级管理员）：整张权限清单，每项一个开关，初始为此人现在实际有没有。
 * 和职责默认不同的项标“多给 / 收回”，可逐项或全部“恢复按职责”；保存时只提交差异（整体替换）。
 */
export default function PermissionAdjustDrawer({ open, onClose, client, org, member, onSaved }: {
  open: boolean; onClose: () => void; client: FarmClient; org: string; member: AdjustTarget | null; onSaved?: (message: string) => void
}) {
  const { catalog } = useRoleCatalog(client, { roles: false })
  const [data, setData] = useState<MemberAdjustments | null>(null)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [desired, setDesired] = useState<Set<string>>(new Set())
  const [tier, setTier] = useState<Tier>('d')
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const memberId = member?.membership_id ?? ''

  const load = useCallback(async () => {
    if (!open || !memberId) return
    setData(null); setLoadError(''); setError('')
    try {
      const result = await rolesApi.adjustments(client, org, memberId)
      setData(result)
      setDesired(new Set(result.items.filter(item => item.on).map(item => item.key)))
    } catch (reason) {
      setLoadError(plainError(reason, '这个人的权限没有读取成功。'))
    }
  }, [open, client, org, memberId])
  useEffect(() => { void load() }, [load, attempt])
  useEffect(() => { if (open) { setTier('d'); setQuery('') } }, [open, memberId])

  const byRole = useMemo(() => new Set(data?.items.filter(item => item.by_role).map(item => item.key) ?? []), [data])
  const initial = useMemo(() => new Set(data?.items.filter(item => item.on).map(item => item.key) ?? []), [data])
  const known = useMemo(() => new Set(data?.items.map(item => item.key) ?? []), [data])
  const items = catalog.items.filter(item => known.has(item.key))
  const leader = (item: PermissionItem) => { const key = followedBy(item); return key && known.has(key) ? key : undefined }
  const isOn = (item: PermissionItem): boolean => { const key = leader(item); return key ? desired.has(key) : desired.has(item.key) }
  const independent = items.filter(item => !leader(item))
  const effective = new Set(independent.filter(item => desired.has(item.key)).map(item => item.key))
  const roleSet = new Set(independent.filter(item => byRole.has(item.key)).map(item => item.key))
  const { added, removed } = diffItems(catalog, roleSet, effective)
  const dirty = !sameSet(new Set(independent.filter(item => desired.has(item.key)).map(item => item.key)), new Set(independent.filter(item => initial.has(item.key)).map(item => item.key)))
  const role = roleLabel(data?.role_code ?? member?.role_code)
  const summary = !added.length && !removed.length ? `和${role}的默认权限一样`
    : [added.length ? `将多给 ${added.length} 项：${labels(added)}` : '', removed.length ? `收回 ${removed.length} 项：${labels(removed)}` : ''].filter(Boolean).join('；')

  const set = (key: string, on: boolean) => setDesired(prior => { const next = new Set(prior); if (on) next.add(key); else next.delete(key); return next })
  const resetAll = () => setDesired(prior => { const next = new Set(prior); for (const item of independent) { if (byRole.has(item.key)) next.add(item.key); else next.delete(item.key) } return next })

  async function save() {
    if (!data || !member || busy || !dirty) return
    setBusy(true); setError('')
    const adjust: Record<string, boolean> = {}
    for (const item of independent) { const on = desired.has(item.key); if (on !== byRole.has(item.key)) adjust[item.key] = on }
    try {
      await rolesApi.saveAdjustments(client, org, member.membership_id, adjust, data.version)
      onSaved?.(`已保存：${member.name} 的个人调整`)
      onClose()
    } catch (reason) {
      setError(plainError(reason, '个人调整没有保存成功，请稍后再试。'))
      if (/VERSION|CONFLICT/.test(String((reason as { reasonCode?: unknown })?.reasonCode ?? ''))) {
        // 别人刚改过：读最新内容，保留本次开关供重新提交
        try { const fresh = await rolesApi.adjustments(client, org, member.membership_id); setData(fresh) } catch { /* 保留原内容 */ }
      }
    } finally {
      setBusy(false)
    }
  }

  const q = query.trim()
  const shown = (category: number) => q ? itemsIn(catalog, category).filter(item => known.has(item.key) && item.label.includes(q)) : itemsIn(catalog, category, tier).filter(item => known.has(item.key))
  const anyShown = catalog.categories.some(category => shown(category.id).length > 0)

  return (
    <Drawer open={open} onClose={() => { if (!busy) onClose() }} closeDisabled={busy} closeOnScrim={!busy} title={member ? `个人调整 · ${member.name}` : '个人调整'} size="md" panelClassName="roles-adjust"
      footer={<>
        <span className="roles-adjust__summary" role="status">{data ? summary : ''}</span>
        <Button onClick={onClose} disabled={busy}>取消</Button>
        <Button variant="primary" onClick={() => void save()} disabled={!dirty || !data} loading={busy}>{busy ? '正在保存…' : '保存'}</Button>
      </>}>
      {member && (
        <div className="roles-adjust__who">
          <Pill tone="info" dot={false}>{role}</Pill>
          {member.scope && <Pill dot={false}>{member.scope}</Pill>}
        </div>
      )}
      {loadError ? <ErrorState message={loadError} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" compact />
        : !data ? <Loading label="正在读取权限…" compact />
          : <>
            <div className="roles-adjust__tools">
              <TextField label="搜索权限" type="search" value={query} placeholder="比如“捕捞”" onChange={event => setQuery(event.target.value)} fieldClassName="roles-adjust__search" />
              {!q && <Segmented label="层级" value={tier} onChange={next => setTier(next as Tier)} options={(['d', 'a', 'o'] as Tier[]).map(value => ({ value, label: TIER_LABELS[value] }))} />}
              <button type="button" className="roles-link" disabled={!added.length && !removed.length} onClick={resetAll}>全部恢复按职责</button>
            </div>
            {!anyShown && <p className="roles-muted" role="status">没有找到“{q}”</p>}
            <div className="roles-adjust__list">
              {catalog.categories.map(category => {
                const rows = shown(category.id)
                if (!rows.length) return null
                return (
                  <section key={category.id} className="roles-adjust__group" aria-label={category.name}>
                    <h3 className="roles-adjust__group-title"><CategoryIcon icon={category.icon} size={16} />{category.name}</h3>
                    {rows.map(item => {
                      const follow = leader(item)
                      if (follow) {
                        const source = catalog.items.find(row => row.key === follow)
                        return <Switch key={item.key} label={item.label} checked={isOn(item)} disabled onChange={() => { /* 跟随另一项，不单独开关 */ }} fieldClassName="roles-row"
                          aside={<span className="roles-muted roles-follow">跟随“{source?.label ?? '相关项'}”</span>} />
                      }
                      const on = desired.has(item.key), changed = on !== byRole.has(item.key)
                      return <Switch key={item.key} label={item.label} checked={on} onChange={value => set(item.key, value)} disabled={busy}
                        fieldClassName={cx('roles-row', changed && (on ? 'is-added' : 'is-removed'))} className={cx(changed && 'is-changed')}
                        aside={changed && <>
                          <span className={cx('roles-badge', on ? 'roles-badge--add' : 'roles-badge--remove')}>{on ? '多给' : '收回'}</span>
                          <button type="button" className="roles-link" aria-label={`${item.label}恢复按职责`} onClick={() => set(item.key, byRole.has(item.key))}>恢复按职责</button>
                        </>} />
                    })}
                  </section>
                )
              })}
            </div>
            {error && <p className="roles-error" role="alert">{error}</p>}
          </>}
    </Drawer>
  )
}

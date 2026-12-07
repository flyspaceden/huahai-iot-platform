import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, EmptyState, ErrorState, Loading, Pill, Segmented, cx } from '../design'
import GrantDrawer from './GrantDrawer'
import GrantMatrix from './GrantMatrix'
import InsuredPeriodDialog from './InsuredPeriodDialog'
import { insurerErrorText, insurerErrorUncertain, insurersApi, newKey, type AiReportGrant, type Catalog, type Grant, type Insurer, type MatrixGroup } from './insurers.api'
import { NO_DOCUMENTS_TEXT, addOneYear, createCommandKeys, grantBody, grantStateLabel, insuredText, presetLabel, scopeText } from './model'

type View = 'list' | 'matrix'

/** 授权标签：按授权看（卡片，修改 / 延期一年 / 收回）与按塘看（矩阵）。 */
export default function InsurerGrants({ insurer, catalog, onChanged }: { insurer: Insurer; catalog: Catalog; onChanged?: () => void }) {
  const [view, setView] = useState<View>('list')
  const [grants, setGrants] = useState<Grant[] | null>(null)
  const [groups, setGroups] = useState<MatrixGroup[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [tick, setTick] = useState(0)
  const [drawer, setDrawer] = useState<{ grant: Grant | null; serial: number } | null>(null)
  const [confirm, setConfirm] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  // 各授权的保险期（来自 AI 分析报告接口）；读不到时显示“保险期没读到”
  const [insured, setInsured] = useState<Record<string, AiReportGrant> | null>(null)
  const [insuredFailed, setInsuredFailed] = useState(false)
  const [insuredFor, setInsuredFor] = useState<Grant | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  const serial = useRef(0)

  useEffect(() => {
    let alive = true
    setLoadError('')
    const read = view === 'list' ? insurersApi.grants(insurer.insurer_id).then(list => { if (alive) setGrants(list) })
      : insurersApi.unitMatrix(insurer.insurer_id).then(list => { if (alive) setGroups(list) })
    read.catch(reason => { if (alive) setLoadError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [insurer.insurer_id, view, tick])

  useEffect(() => {
    if (view !== 'list') return
    let alive = true
    insurersApi.aiReports(insurer.insurer_id)
      .then(data => { if (!alive) return; setInsured(Object.fromEntries(data.grants.map(item => [item.grant_id, item]))); setInsuredFailed(false) })
      .catch(() => { if (alive) setInsuredFailed(true) /* 不影响授权本身 */ })
    return () => { alive = false }
  }, [insurer.insurer_id, view, tick])

  const reload = useCallback(() => { setTick(value => value + 1); onChanged?.() }, [onChanged])
  const setError = (id: string, text: string) => setErrors(prior => { const next = { ...prior }; if (text) next[id] = text; else delete next[id]; return next })

  /** 执行写操作；成功返回 true。 */
  async function run(grant: Grant, slot: string, body: unknown, call: (key: string) => Promise<Grant>): Promise<boolean> {
    if (busy) return false
    const key = keys.current.keyFor(slot, body)
    setBusy(slot); setError(grant.grant_id, '')
    try {
      const saved = await call(key)
      keys.current.settle(slot)
      setGrants(prior => prior?.map(item => item.grant_id === saved.grant_id ? saved : item) ?? prior)
      setConfirm(null)
      reload()
      return true
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.current.settle(slot)
      setError(grant.grant_id, insurerErrorText(reason))
      return false
    } finally {
      setBusy(null)
    }
  }
  // 延期一年：原内容只改结束日，范围原样提交（原授权里已停用的塘或基地照样保留，重新启用后恢复）
  const extend = (grant: Grant) => {
    const next = { ...grantBody(grant), valid_until: addOneYear(grant.valid_until) }
    void run(grant, `extend:${grant.grant_id}`, [next, grant.version], key => insurersApi.updateGrant(insurer.insurer_id, grant.grant_id, next, grant.version, key))
  }
  const revoke = (grant: Grant) => void run(grant, `revoke:${grant.grant_id}`, grant.version, key => insurersApi.revokeGrant(insurer.insurer_id, grant.grant_id, grant.version, key))
  const openDrawer = (grant: Grant | null) => { serial.current += 1; setDrawer({ grant, serial: serial.current }) }

  const bar = (
    <div className="ins-bar">
      <Segmented label="看法" value={view} onChange={next => setView(next as View)} options={[{ value: 'list', label: '按授权看' }, { value: 'matrix', label: '按塘看' }]} />
      <Button variant="primary" onClick={() => openDrawer(null)}>＋ 新建授权</Button>
    </div>
  )

  let body
  if (loadError) body = <ErrorState message={loadError} onRetry={() => setTick(value => value + 1)} retryLabel="重新读取" />
  else if (view === 'matrix') body = groups ? <GrantMatrix groups={groups} catalog={catalog} /> : <Loading label="正在读取各塘的授权…" />
  else if (!grants) body = <Loading label="正在读取授权…" />
  else if (!grants.length) body = <EmptyState title="还没有授权。" description="点“新建授权”开始。" />
  else body = (
    <div className="ins-grants">
      {grants.map(grant => {
        const state = grantStateLabel(grant), scope = scopeText(grant), confirming = confirm === grant.grant_id
        return (
          <article key={grant.grant_id} className={cx('ins-grant', grant.state !== 'ACTIVE' && 'is-off')} aria-label={`${grant.organization.name} · ${scope}`}>
            <div className="ins-grant__main">
              <h3 className="ins-grant__title"><span>{grant.organization.name}</span><Pill tone={state.tone}>{state.text}</Pill></h3>
              <p className="ins-grant__line">{scope}</p>
              <p className="ins-grant__line">{presetLabel(grant.categories, catalog)}</p>
              <div className="ins-grant__cats">
                {catalog.categories.filter(item => grant.categories.includes(item.code)).map(item => <span key={item.code} className="ins-chip ins-chip--accent">{item.label}</span>)}
              </div>
              <p className="ins-grant__line">{grant.valid_from} 至 {grant.valid_until}{grant.note ? ` · ${grant.note}` : ''}</p>
              {grant.state !== 'REVOKED' && (insured ? (() => {
                const period = insured[grant.grant_id]
                const filled = Boolean(period?.insured_from && period?.insured_until)
                return (
                  <div className="ins-grant__insured">
                    <span className={filled ? 'ins-grant__line' : 'ins-warn'}>{insuredText(period ?? { insured_from: null, insured_until: null })}</span>
                    {period && <Button size="sm" disabled={Boolean(busy)} onClick={() => setInsuredFor(grant)}>{filled ? '改保险期' : '填写保险期'}</Button>}
                  </div>
                )
              })() : insuredFailed && <p className="ins-muted">保险期没读到</p>)}
              {grant.state !== 'REVOKED' && !grant.categories.includes('DOCUMENTS') && <p className="ins-warn">{NO_DOCUMENTS_TEXT}</p>}
              {errors[grant.grant_id] && <p className="ins-error" role="alert">{errors[grant.grant_id]}</p>}
            </div>
            {grant.state !== 'REVOKED' && (
              <div className="ins-grant__acts">
                {confirming
                  ? <>
                    <span className="ins-muted">收回后这家保险公司马上看不到这些塘。</span>
                    <Button size="sm" variant="danger" loading={busy === `revoke:${grant.grant_id}`} onClick={() => revoke(grant)}>确认收回</Button>
                    <Button size="sm" disabled={Boolean(busy)} onClick={() => setConfirm(null)}>不收回</Button>
                  </>
                  : <>
                    <Button size="sm" disabled={Boolean(busy)} onClick={() => openDrawer(grant)}>修改</Button>
                    <Button size="sm" loading={busy === `extend:${grant.grant_id}`} disabled={Boolean(busy)} onClick={() => extend(grant)}>延期一年</Button>
                    <Button size="sm" variant="danger" disabled={Boolean(busy)} onClick={() => { setError(grant.grant_id, ''); setConfirm(grant.grant_id) }}>收回</Button>
                  </>}
              </div>
            )}
          </article>
        )
      })}
    </div>
  )

  return (
    <div className="ins-tab">
      {bar}
      {body}
      {insuredFor && (
        <InsuredPeriodDialog insurerId={insurer.insurer_id} grant={insuredFor} insured={insured?.[insuredFor.grant_id] ?? null}
          onClose={() => setInsuredFor(null)}
          onConflict={() => setTick(value => value + 1)}
          onSaved={saved => {
            setInsured(prior => prior && prior[saved.grant_id] ? { ...prior, [saved.grant_id]: { ...prior[saved.grant_id], insured_from: saved.insured_from, insured_until: saved.insured_until } } : prior)
            setInsuredFor(null)
          }} />
      )}
      {drawer && (
        <GrantDrawer key={drawer.serial} open insurer={insurer} grant={drawer.grant} catalog={catalog}
          onClose={() => setDrawer(null)}
          onSaved={() => { setDrawer(null); setView('list'); reload() }} />
      )}
    </div>
  )
}

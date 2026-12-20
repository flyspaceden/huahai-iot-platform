import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Dialog, Drawer, EmptyState, ErrorState, Loading, PageHeader, Pill, Tabs, TextField, cx, tabPanelProps } from '../design'
import InsurerAiReports from './InsurerAiReports'
import InsurerCameraSwitch from './InsurerCameraSwitch'
import InsurerDisplays from './InsurerDisplays'
import InsurerGrants from './InsurerGrants'
import InsurerPeople from './InsurerPeople'
import { BUILTIN_CATALOG, insurerErrorText, insurerErrorUncertain, insurersApi, newKey, type Catalog, type Insurer } from './insurers.api'
import { createCommandKeys, nextExpiryLabel } from './model'
import './insurers.css'

type Tab = 'grants' | 'people' | 'displays' | 'ai-reports'

/** 新建 / 修改保险公司：只填名称和备注（修改带 expected_version）。 */
type CommandKeys = ReturnType<typeof createCommandKeys>

/** 幂等键由页面持有：关掉再打开重试同样内容时沿用原键；结果不确定时 onUncertain 刷新列表。 */
function InsurerFormDrawer({ editing, keys, onClose, onSaved, onUncertain }: { editing?: Insurer; keys: CommandKeys; onClose: () => void; onSaved: (insurer: Insurer) => void; onUncertain?: () => void }) {
  const [name, setName] = useState(editing?.name ?? '')
  const [note, setNote] = useState(editing?.note ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    const body = { name: name.trim(), note: note.trim() }
    if (!body.name || busy) return
    const slot = editing ? `update:${editing.insurer_id}` : 'create'
    const key = keys.keyFor(slot, editing ? { ...body, insurer_id: editing.insurer_id, v: editing.version } : body)
    setBusy(true); setError('')
    try {
      const saved = editing ? await insurersApi.update(editing.insurer_id, body, editing.version, key) : await insurersApi.create(body, key)
      keys.settle(slot)
      onSaved(saved)
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.settle(slot)
      else onUncertain?.()
      setError(insurerErrorText(reason))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Drawer open onClose={onClose} title={editing ? `修改 · ${editing.name}` : '新建保险公司'} size="sm" closeDisabled={busy}
      footer={<>
        {error && <p className="ins-error" role="alert">{error}</p>}
        <Button onClick={onClose} disabled={busy}>取消</Button>
        <Button variant="primary" onClick={() => void save()} disabled={!name.trim()} loading={busy}>保存</Button>
      </>}>
      <div className="ins-form">
        <TextField label="名称" required value={name} maxLength={64} placeholder="例如 保险公司甲" onChange={event => { setName(event.target.value); setError('') }} />
        <TextField label="备注（选填）" value={note} maxLength={200} placeholder="例如 合作项目、联系人" onChange={event => setNote(event.target.value)} />
      </div>
    </Drawer>
  )
}

/** 停用保险公司要第二次确认：它的人和大屏幕账号会立即退出。 */
function SuspendInsurerDialog({ insurer, keys, onClose, onSaved, onUncertain }: { insurer: Insurer; keys: CommandKeys; onClose: () => void; onSaved: (insurer: Insurer) => void; onUncertain: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run() {
    if (busy) return
    // 键名和记录内容都带 insurer_id：不同保险公司版本号相同也不会共用一把键
    const slot = `suspend:${insurer.insurer_id}`
    const key = keys.keyFor(slot, { insurer_id: insurer.insurer_id, status: 'SUSPENDED', v: insurer.version })
    setBusy(true); setError('')
    try {
      const saved = await insurersApi.update(insurer.insurer_id, { status: 'SUSPENDED' }, insurer.version, key)
      keys.settle(slot)
      onSaved(saved)
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.settle(slot)
      else onUncertain()
      setError(insurerErrorText(reason))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} role="alertdialog" closeDisabled={busy} title={`停用 ${insurer.name}？`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="danger" loading={busy} onClick={() => void run()}>确认停用</Button></>}>
      <p className="ins-warn">停用后，这家保险公司的人和大屏幕账号会立即退出，恢复后授权照旧。</p>
      {error && <p className="ins-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/** 平台“保险公司”：保险公司卡片列表 + 新建；选中一家后看授权和人员。只有平台超级管理员能进。 */
export default function InsurersPage() {
  const [catalog, setCatalog] = useState<Catalog>(BUILTIN_CATALOG)
  const [insurers, setInsurers] = useState<Insurer[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [selected, setSelected] = useState('')
  const [tab, setTab] = useState<Tab>('grants')
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState(false)
  const [suspending, setSuspending] = useState(false)
  const [restoring, setRestoring] = useState(false)
  const [headError, setHeadError] = useState('')
  // 新建、修改、停用、恢复的幂等键都放在页面这一级
  const createKeys = useRef(createCommandKeys(newKey))
  const editKeys = useRef(createCommandKeys(newKey))
  const suspendKeys = useRef(createCommandKeys(newKey))
  const restoreKeys = useRef(createCommandKeys(newKey))

  useEffect(() => {
    let alive = true
    insurersApi.catalog().then(next => { if (alive) setCatalog(next) }).catch(() => { /* 读不到时用内置清单 */ })
    return () => { alive = false }
  }, [])

  useEffect(() => {
    let alive = true
    setLoadError('')
    insurersApi.list()
      .then(list => {
        if (!alive) return
        setInsurers(list)
        setSelected(prior => (list.some(item => item.insurer_id === prior) ? prior : list[0]?.insurer_id ?? ''))
      })
      .catch(reason => { if (alive) setLoadError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [attempt])

  // 授权、人员改动后刷新卡片上的人数、授权条数、塘数
  const refreshList = useCallback(() => setAttempt(value => value + 1), [])

  const header = <PageHeader eyebrow="人员与公司 · 平台" title="保险公司" description="给保险公司开通查看：看哪些塘和地块、看哪几类数据、到哪天为止。保险公司的人只能看，不能改。" />
  if (loadError && !insurers) return <section className="ins-page">{header}<ErrorState message={loadError} onRetry={refreshList} retryLabel="重新读取" /></section>
  if (!insurers) return <section className="ins-page">{header}<Loading label="正在读取保险公司…" /></section>

  const current = insurers.find(item => item.insurer_id === selected) ?? null
  const replace = (saved: Insurer) => setInsurers(prior => (prior ?? []).map(item => item.insurer_id === saved.insurer_id ? saved : item))
  async function restore(insurer: Insurer) {
    if (restoring) return
    const slot = `restore:${insurer.insurer_id}`
    const key = restoreKeys.current.keyFor(slot, { insurer_id: insurer.insurer_id, status: 'ACTIVE', v: insurer.version })
    setRestoring(true); setHeadError('')
    try {
      const saved = await insurersApi.update(insurer.insurer_id, { status: 'ACTIVE' }, insurer.version, key)
      restoreKeys.current.settle(slot)
      replace(saved); refreshList()
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) restoreKeys.current.settle(slot)
      else refreshList()
      setHeadError(insurerErrorText(reason))
    } finally {
      setRestoring(false)
    }
  }
  return (
    <section className="ins-page">
      {header}
      <div className="ins-list" role="group" aria-label="保险公司">
        {insurers.map(item => {
          const expiry = nextExpiryLabel(item)
          return (
            <button key={item.insurer_id} type="button" className={cx('ins-card', item.insurer_id === selected && 'is-active', item.status === 'SUSPENDED' && 'is-off')}
              aria-pressed={item.insurer_id === selected} onClick={() => { setSelected(item.insurer_id); setTab('grants'); setHeadError('') }}>
              <span className="ins-card__name">{item.name}{item.status === 'SUSPENDED' && <span className="ins-muted">（已停用）</span>}</span>
              <span className="ins-card__meta">{item.member_count} 人 · {item.grant_count} 条授权 · {item.unit_count} 个塘/地块</span>
              <span className={cx('ins-card__meta', expiry.tone === 'warn' && 'is-warn')}>{expiry.text}</span>
            </button>
          )
        })}
        <button type="button" className="ins-card ins-card--new" onClick={() => setCreating(true)}>＋ 新建保险公司</button>
      </div>
      {loadError && <p className="ins-error" role="alert">{loadError}</p>}

      {!current
        ? <EmptyState title="还没有保险公司。" description="点“新建保险公司”开始。" />
        : (
          <div className="ins-detail">
            <div className="ins-detail__head">
              <h2 className="ins-detail__name">{current.name}</h2>
              <Pill tone={current.status === 'ACTIVE' ? 'ok' : 'neutral'}>{current.status === 'ACTIVE' ? '在用' : '已停用'}</Pill>
              {current.note && <span className="ins-muted">{current.note}</span>}
              {/* 平台预览：新标签页按这家保险公司此刻的授权打开保险大屏 */}
              <Button size="sm" onClick={() => window.open(`/screens/insurer?as_insurer=${encodeURIComponent(current.insurer_id)}`, '_blank', 'noopener')}>预览大屏</Button>
              <Button size="sm" disabled={restoring} onClick={() => { setHeadError(''); setEditing(true) }} aria-label={`修改${current.name}`}>修改</Button>
              {current.status === 'ACTIVE'
                ? <Button size="sm" variant="danger" disabled={restoring} onClick={() => { setHeadError(''); setSuspending(true) }} aria-label={`停用${current.name}`}>停用</Button>
                : <Button size="sm" loading={restoring} onClick={() => void restore(current)} aria-label={`恢复${current.name}`}>恢复</Button>}
              <InsurerCameraSwitch key={current.insurer_id} insurer={current} onSaved={replace} />
            </div>
            {headError && <p className="ins-error" role="alert">{headError}</p>}
            <Tabs label="保险公司详情" idPrefix="ins" value={tab} onChange={next => setTab(next as Tab)}
              items={[{ key: 'grants', label: '授权' }, { key: 'people', label: '人员' }, { key: 'displays', label: '大屏幕账号' }, { key: 'ai-reports', label: 'AI 分析报告' }]} />
            <div {...tabPanelProps('ins', tab)} className="ins-panel">
              {tab === 'grants'
                ? <InsurerGrants key={current.insurer_id} insurer={current} catalog={catalog} onChanged={refreshList} />
                : tab === 'people'
                  ? <InsurerPeople key={current.insurer_id} insurer={current} onChanged={refreshList} />
                  : tab === 'displays'
                    ? <InsurerDisplays key={current.insurer_id} insurer={current} />
                    : <InsurerAiReports key={current.insurer_id} insurer={current} />}
            </div>
          </div>
        )}

      {creating && (
        <InsurerFormDrawer keys={createKeys.current} onClose={() => setCreating(false)} onUncertain={refreshList}
          onSaved={created => { setCreating(false); setInsurers(prior => [...(prior ?? []), created]); setSelected(created.insurer_id); setTab('grants'); refreshList() }} />
      )}
      {editing && current && (
        <InsurerFormDrawer editing={current} keys={editKeys.current} onClose={() => setEditing(false)} onUncertain={refreshList}
          onSaved={saved => { setEditing(false); replace(saved); refreshList() }} />
      )}
      {suspending && current && (
        <SuspendInsurerDialog insurer={current} keys={suspendKeys.current} onClose={() => setSuspending(false)} onUncertain={refreshList}
          onSaved={saved => { setSuspending(false); replace(saved); refreshList() }} />
      )}
    </section>
  )
}

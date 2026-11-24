// 大屏幕账号（人员页第二个标签）：办公室大屏用的账号密码账号，不是人。
// 列表 + [新建大屏幕账号] 抽屉 + 每行：改基地 / 重设密码 / 停用·恢复。场长只看到、只能选本基地的。
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Dialog, Drawer, EmptyState, ErrorState, Loading, Pill, Table, TextField, Truncate, type TableColumn } from '../design'
import DoneCard, { DoneFact } from '../organizations/DoneCard'
import { TimeText } from '../timeText'
import ScopePicker, { scopeProblem, type ScopeDraft, type ScopeStation } from './ScopePicker'
import { LOGIN_NAME_RULE, codeOf, SCREEN_PASSWORD_MIN, loginNameProblem, peopleApi, screenError, type ScreenAccount, type ScreenAccountInput } from './people.api'
import './peopleBoard.css'

const STATIONS_DRAFT: ScopeDraft = { mode: 'STATIONS', station_ids: [], unit_ids: [] }
const scopeInput = (draft: ScopeDraft): ScreenAccountInput['scope'] => (draft.mode === 'ALL_COMPANY' ? { mode: 'ALL_COMPANY' } : { mode: 'STATIONS', station_ids: draft.station_ids })
const draftOf = (account: ScreenAccount): ScopeDraft => (account.scope.mode === 'ALL_COMPANY' ? { mode: 'ALL_COMPANY', station_ids: [], unit_ids: [] } : { mode: 'STATIONS', station_ids: [...account.scope.station_ids], unit_ids: [] })

type Action = { kind: 'scope' | 'password' | 'stop' | 'restore'; account: ScreenAccount }

// 窄屏（≤600，手机竖屏）每个账号一张卡片，不出横向滚动；同侧栏的写法，同时听 resize
const narrowQuery = '(max-width: 600px)'
function subscribeNarrow(notify: () => void) {
  window.addEventListener('resize', notify)
  const list = typeof window.matchMedia === 'function' ? window.matchMedia(narrowQuery) : null
  list?.addEventListener?.('change', notify)
  return () => { window.removeEventListener('resize', notify); list?.removeEventListener?.('change', notify) }
}
const narrowNow = () => typeof window.matchMedia === 'function' && window.matchMedia(narrowQuery).matches
const scopeText = (a: ScreenAccount) => a.scope.label || (a.scope.mode === 'ALL_COMPANY' ? '全公司' : `${a.scope.station_ids.length} 个基地`)
const statusPill = (a: ScreenAccount) => (a.status === 'ACTIVE' ? <Pill tone="ok">在用</Pill> : <Pill tone="neutral">已停用</Pill>)
const lastLogin = (a: ScreenAccount) => (a.last_login_at ? <TimeText value={a.last_login_at} /> : <span className="people-muted">从未登录</span>)

export interface ScreenAccountsProps {
  client: FarmClient
  org: string
  /** 场长：只能选本基地、没有“全公司”。 */
  limited: boolean
  /** 这个人能选的基地（场长只传本基地）。 */
  stations: ScopeStation[]
  onNotice: (message: string) => void
}

export default function ScreenAccounts({ client, org, limited, stations, onNotice }: ScreenAccountsProps) {
  const [items, setItems] = useState<ScreenAccount[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [creating, setCreating] = useState(false)
  const [action, setAction] = useState<Action | null>(null)

  const latest = useRef(0)
  const load = useCallback(async () => {
    const mine = ++latest.current // 公司切换或重复读取时，只认最后一次的结果
    setLoadError('')
    try {
      const next = await peopleApi.screenAccounts(client, org)
      if (mine === latest.current) setItems(next)
    } catch (reason) {
      if (mine !== latest.current || (reason instanceof DOMException && reason.name === 'AbortError')) return
      setLoadError(screenError(reason, '大屏幕账号没有读取成功。'))
    }
  }, [client, org])
  useEffect(() => { setItems(null); void load(); return () => { latest.current += 1 } }, [load])

  const narrow = useSyncExternalStore(subscribeNarrow, narrowNow, () => false)
  const actions = (a: ScreenAccount) => a.can_manage ? (
    <span className="screen-actions">
      <Button size="sm" onClick={() => setAction({ kind: 'scope', account: a })}>改基地</Button>
      <Button size="sm" onClick={() => setAction({ kind: 'password', account: a })}>重设密码</Button>
      {a.status === 'ACTIVE' ? <Button size="sm" onClick={() => setAction({ kind: 'stop', account: a })}>停用</Button> : <Button size="sm" onClick={() => setAction({ kind: 'restore', account: a })}>恢复</Button>}
    </span>
  ) : null
  const columns: TableColumn<ScreenAccount>[] = [
    { key: 'name', title: '名称', minWidth: 140, render: a => <Truncate text={a.name} /> },
    { key: 'login', title: '登录账号', minWidth: 130, render: a => <span className="people-mono">{a.login_name}</span> },
    { key: 'scope', title: '能看的基地', minWidth: 150, truncate: true, render: scopeText },
    { key: 'status', title: '状态', width: 88, render: statusPill },
    { key: 'last', title: '最近登录', width: 132, render: lastLogin },
    { key: 'actions', title: '操作', minWidth: 230, render: a => actions(a) ?? <span className="people-muted">—</span> },
  ]
  const cards = (rows: ScreenAccount[]) => (
    <ul className="screen-cards" aria-label="大屏幕账号">
      {rows.map(a => (
        <li key={a.screen_account_id} className="screen-card">
          <div className="screen-card__head"><strong className="screen-card__name">{a.name}</strong>{statusPill(a)}</div>
          <dl className="people-facts">
            <div><dt>登录账号</dt><dd className="people-mono">{a.login_name}</dd></div>
            <div><dt>能看的基地</dt><dd>{scopeText(a)}</dd></div>
            <div><dt>最近登录</dt><dd>{lastLogin(a)}</dd></div>
          </dl>
          {actions(a)}
        </li>
      ))}
    </ul>
  )
  const create = <Button variant="primary" onClick={() => setCreating(true)}>新建大屏幕账号</Button>

  return (
    <section className="board-panel screen-accounts" aria-label="大屏幕账号">
      <div className="screen-accounts__head">
        <p className="people-muted">办公室大屏用的账号，用账号密码登录，只能看大屏。</p>
        {items && items.length > 0 && create}
      </div>
      {loadError ? <ErrorState title="大屏幕账号没有读到" message={loadError} onRetry={() => void load()} />
        : !items ? <Loading label="正在读取大屏幕账号…" />
          : items.length === 0 ? <EmptyState title="还没有大屏幕账号" description="新建一个，给办公室的大屏幕用：填名称、登录账号和密码，选好能看哪些基地，大屏幕上登录即可。" action={create} />
            : narrow ? cards(items) : <Table className="people-table" label="大屏幕账号" columns={columns} rows={items} rowKey="screen_account_id" />}

      {creating && <CreateDrawer client={client} org={org} limited={limited} stations={stations} onClose={() => setCreating(false)} onDone={() => { void load() }} onUncertain={() => { void load() }} />}
      {action?.kind === 'scope' && <ScopeDrawer client={client} org={org} account={action.account} limited={limited} stations={stations} onClose={() => setAction(null)}
        onDone={() => { onNotice(`已保存：${action.account.name} 的基地`); void load() }} />}
      {action?.kind === 'password' && <PasswordDialog client={client} org={org} account={action.account} onClose={() => setAction(null)}
        onDone={() => { onNotice(`已重设密码：${action.account.name}`); void load() }} />}
      {(action?.kind === 'stop' || action?.kind === 'restore') && <StatusDialog client={client} org={org} account={action.account} stop={action.kind === 'stop'} onClose={() => setAction(null)}
        onDone={() => { onNotice(`${action.kind === 'stop' ? '已停用' : '已恢复'}：${action.account.name}`); void load() }} />}
    </section>
  )
}

function CreateDrawer({ client, org, limited, stations, onClose, onDone, onUncertain }: { client: FarmClient; org: string; limited: boolean; stations: ScopeStation[]; onClose: () => void; onDone: () => void; onUncertain: () => void }) {
  const [name, setName] = useState('')
  const [loginName, setLoginName] = useState('')
  const [password, setPassword] = useState('')
  const [scope, setScope] = useState<ScopeDraft>(limited ? STATIONS_DRAFT : { mode: 'ALL_COMPANY', station_ids: [], unit_ids: [] })
  const [errors, setErrors] = useState<{ name?: string; login?: string; password?: string; scope?: string }>({})
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [done, setDone] = useState<{ account: ScreenAccount; password: string } | null>(null)

  async function submit() {
    if (busy) return
    const next = {
      name: !name.trim() ? '请填写名称' : name.trim().length > 40 ? '名称最多 40 个字' : undefined,
      login: loginNameProblem(loginName) || undefined,
      password: password.length < SCREEN_PASSWORD_MIN ? `密码至少 ${SCREEN_PASSWORD_MIN} 位` : undefined,
      scope: scopeProblem(scope) || undefined,
    }
    setErrors(next)
    if (next.name || next.login || next.password || next.scope) return
    setBusy(true); setFormError('')
    try {
      const account = await peopleApi.createScreenAccount(client, org, { name: name.trim(), login_name: loginName, password, scope: scopeInput(scope) })
      setDone({ account, password })
      onDone()
    } catch (reason) {
      const code = codeOf(reason)
      // 回应可能在路上丢了：重读列表，让人看到到底建没建成
      if (code === 'LOGIN_NAME_TAKEN' || /NETWORK_UNAVAILABLE|HTTP_50[234]/.test(code)) {
        onUncertain()
        setFormError(code === 'LOGIN_NAME_TAKEN' ? '这个登录账号已被使用。如果是刚才那次新建，请看列表里是否已建好。' : '网络不稳定，不确定有没有建好，请刷新列表看看是否已建好，没有再点新建。')
      } else setFormError(screenError(reason, '没有新建成功，填写的内容还在，请稍后再点新建。'))
    } finally { setBusy(false) }
  }

  return (
    <Drawer open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} closeOnScrim={!busy} title="新建大屏幕账号" size="md" panelClassName="people-drawer"
      footer={done ? undefined : <>
        <Button onClick={onClose} disabled={busy}>取消</Button>
        <Button variant="primary" onClick={() => void submit()} loading={busy}>{busy ? '正在新建…' : '新建'}</Button>
      </>}>
      {done ? (
        <DoneCard title={`${done.account.name} 已新建`} actions={<Button variant="primary" onClick={onClose}>完成</Button>}>
          <DoneFact label="登录账号"><span className="people-mono">{done.account.login_name}</span></DoneFact>
          <DoneFact label="密码"><span className="people-mono">{done.password}</span></DoneFact>
          <DoneFact label="能看的基地">{done.account.scope.label || '—'}</DoneFact>
          <p className="people-muted">密码只显示这一次，请现在记下或输入到大屏幕上。</p>
        </DoneCard>
      ) : (
        <form className="people-form" noValidate onSubmit={event => { event.preventDefault(); void submit() }}>
          <TextField label="名称" value={name} maxLength={40} placeholder="例如：东平大厅屏" error={errors.name} disabled={busy} onChange={e => setName(e.target.value)} />
          <TextField label="登录账号" value={loginName} maxLength={32} autoComplete="off" autoCapitalize="none" spellCheck={false} hint={LOGIN_NAME_RULE} error={errors.login} disabled={busy}
            onChange={e => setLoginName(e.target.value)} />
          <TextField label="密码" value={password} autoComplete="off" hint={`至少 ${SCREEN_PASSWORD_MIN} 位，新建后只显示这一次`} error={errors.password} disabled={busy} onChange={e => setPassword(e.target.value)} />
          <ScopePicker value={scope} onChange={setScope} role="SCREEN_VIEWER" stations={stations} units={[]} limited={limited} error={errors.scope} disabled={busy} />
          {formError && <p className="board-error" role="alert">{formError}</p>}
        </form>
      )}
    </Drawer>
  )
}

function ScopeDrawer({ client, org, account, limited, stations, onClose, onDone }: { client: FarmClient; org: string; account: ScreenAccount; limited: boolean; stations: ScopeStation[]; onClose: () => void; onDone: () => void }) {
  const [scope, setScope] = useState<ScopeDraft>(() => draftOf(account))
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    const next = scopeProblem(scope)
    setProblem(next)
    if (next || busy) return
    setBusy(true); setError('')
    try { await peopleApi.updateScreenAccount(client, org, account.screen_account_id, { scope: scopeInput(scope) }); onDone(); onClose() }
    catch (reason) { setError(screenError(reason)) } finally { setBusy(false) }
  }
  return (
    <Drawer open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} closeOnScrim={!busy} title={`改基地 · ${account.name}`} size="sm" panelClassName="people-drawer"
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" onClick={() => void save()} loading={busy}>保存</Button></>}>
      <div className="people-form">
        <p className="people-confirm">保存后，这台屏幕会退出登录，需要重新登录。</p>
        <ScopePicker value={scope} onChange={next => { setScope(next); setProblem('') }} role="SCREEN_VIEWER" stations={stations} units={[]} limited={limited} error={problem} disabled={busy} />
        {error && <p className="board-error" role="alert">{error}</p>}
      </div>
    </Drawer>
  )
}

function PasswordDialog({ client, org, account, onClose, onDone }: { client: FarmClient; org: string; account: ScreenAccount; onClose: () => void; onDone: () => void }) {
  const [password, setPassword] = useState('')
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    if (busy) return
    if (password.length < SCREEN_PASSWORD_MIN) { setProblem(`密码至少 ${SCREEN_PASSWORD_MIN} 位`); return }
    setBusy(true); setError('')
    try { await peopleApi.resetScreenPassword(client, org, account.screen_account_id, password); onDone(); onClose() }
    catch (reason) { setError(screenError(reason)) } finally { setBusy(false) }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={`重设密码 · ${account.name}`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="danger" onClick={() => void save()} loading={busy}>重设密码</Button></>}>
      <p className="people-confirm">这台屏幕会退出登录，要用新密码重新登录。</p>
      <TextField label="新密码" value={password} autoComplete="off" hint={`至少 ${SCREEN_PASSWORD_MIN} 位`} error={problem || undefined} disabled={busy}
        onChange={e => { setPassword(e.target.value); setProblem('') }} />
      {error && <p className="board-error" role="alert">{error}</p>}
    </Dialog>
  )
}

function StatusDialog({ client, org, account, stop, onClose, onDone }: { client: FarmClient; org: string; account: ScreenAccount; stop: boolean; onClose: () => void; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run() {
    if (busy) return
    setBusy(true); setError('')
    try { await peopleApi.updateScreenAccount(client, org, account.screen_account_id, { status: stop ? 'SUSPENDED' : 'ACTIVE' }); onDone(); onClose() }
    catch (reason) { setError(screenError(reason)) } finally { setBusy(false) }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} role="alertdialog" closeDisabled={busy} title={`${stop ? '停用' : '恢复'} ${account.name}？`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant={stop ? 'danger' : 'primary'} loading={busy} onClick={() => void run()}>{stop ? '停用' : '恢复'}</Button></>}>
      <p className="people-confirm">{stop ? '停用后这台屏幕会退出登录，不能再登录，以后可以恢复。' : '恢复后这台屏幕可以重新用账号密码登录。'}</p>
      {error && <p className="board-error" role="alert">{error}</p>}
    </Dialog>
  )
}

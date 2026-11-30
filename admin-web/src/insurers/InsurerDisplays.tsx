// 大屏幕账号标签（第 5 期）：保险公司办公室长期挂着的屏幕用的账号密码账号，不是人。
// 列表（窄屏卡片）+ [新建大屏幕账号] 抽屉（建好后只显示一次密码）+ 每行：改名 / 重设密码 / 停用·恢复。
// 写法参照 peopleBoard/ScreenAccounts.tsx；请求走 insurers.api 的传输层：带幂等键，结果不确定时同一个键重试。
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Button, Dialog, Drawer, EmptyState, ErrorState, Loading, Pill, Table, TextField, Truncate, type TableColumn } from '../design'
import { TimeText } from '../timeText'
import { insurerErrorText, insurerErrorUncertain, insurersApi, newKey, type DisplayAccount, type Insurer } from './insurers.api'
import { DISPLAY_LOGIN_RULE, DISPLAY_PASSWORD_MIN, createCommandKeys, displayLoginProblem, displayPasswordProblem, secretFingerprint } from './model'

type CommandKeys = ReturnType<typeof createCommandKeys>
type Action = { kind: 'rename' | 'password' | 'stop'; account: DisplayAccount }

// 窄屏（≤600，手机竖屏）每个账号一张卡片，不出横向滚动；同 ScreenAccounts 的写法
const narrowQuery = '(max-width: 600px)'
function subscribeNarrow(notify: () => void) {
  window.addEventListener('resize', notify)
  const list = typeof window.matchMedia === 'function' ? window.matchMedia(narrowQuery) : null
  list?.addEventListener?.('change', notify)
  return () => { window.removeEventListener('resize', notify); list?.removeEventListener?.('change', notify) }
}
const narrowNow = () => typeof window.matchMedia === 'function' && window.matchMedia(narrowQuery).matches

/** 保险公司停用时，账号本身仍是“在用”，但背后的登录账号已停，界面写“暂不能登录”。 */
const statusPill = (a: DisplayAccount, insurerOff: boolean) => (a.status !== 'ACTIVE' ? <Pill tone="neutral">已停用</Pill>
  : insurerOff ? <Pill tone="warn">暂不能登录</Pill> : <Pill tone="ok">正常</Pill>)
const lastLogin = (a: DisplayAccount) => (a.last_login_at ? <TimeText value={a.last_login_at} /> : <span className="ins-muted">还没登录过</span>)

/** 跑一次写操作：成功或明确失败后换新键；结果不确定时保留原键，下次点同样内容沿用。 */
async function runWrite<T>(keys: CommandKeys, slot: string, body: unknown, send: (key: string) => Promise<T>): Promise<T> {
  const key = keys.keyFor(slot, body)
  try {
    const result = await send(key)
    keys.settle(slot)
    return result
  } catch (reason) {
    if (!insurerErrorUncertain(reason)) keys.settle(slot)
    throw reason
  }
}

export default function InsurerDisplays({ insurer }: { insurer: Insurer }) {
  const [items, setItems] = useState<DisplayAccount[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [tick, setTick] = useState(0)
  const [creating, setCreating] = useState(false)
  const [action, setAction] = useState<Action | null>(null)
  const [rowBusy, setRowBusy] = useState<string | null>(null)
  const [rowError, setRowError] = useState('')
  const [notice, setNotice] = useState('')
  const keys = useRef(createCommandKeys(newKey))
  const insurerOff = insurer.status === 'SUSPENDED'

  useEffect(() => {
    let alive = true
    setLoadError('')
    insurersApi.displays(insurer.insurer_id)
      .then(list => { if (alive) setItems(list) })
      .catch(reason => { if (alive) setLoadError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [insurer.insurer_id, tick])

  const merge = (saved: DisplayAccount) => setItems(prior => {
    if (!prior) return [saved]
    return prior.some(item => item.display_account_id === saved.display_account_id)
      ? prior.map(item => item.display_account_id === saved.display_account_id ? saved : item)
      : [...prior, saved]
  })

  // 恢复不用确认；停用走确认框
  async function restore(account: DisplayAccount) {
    if (rowBusy) return
    setRowBusy(account.display_account_id); setRowError(''); setNotice('')
    try {
      const saved = await runWrite(keys.current, `status:${account.display_account_id}`, { status: 'ACTIVE', v: account.version },
        key => insurersApi.updateDisplay(insurer.insurer_id, account.display_account_id, { status: 'ACTIVE' }, account.version, key))
      merge(saved)
      setNotice(`已恢复：${saved.name}。这台屏幕可以重新用账号密码登录。`)
    } catch (reason) {
      setRowError(`${account.name}：${insurerErrorText(reason)}`)
    } finally {
      setRowBusy(null)
    }
  }

  const actions = (a: DisplayAccount) => (
    <span className="ins-row-acts">
      <Button size="sm" disabled={Boolean(rowBusy)} onClick={() => { setNotice(''); setAction({ kind: 'rename', account: a }) }} aria-label={`改${a.name}的名称`}>改名</Button>
      <Button size="sm" disabled={Boolean(rowBusy)} onClick={() => { setNotice(''); setAction({ kind: 'password', account: a }) }} aria-label={`重设${a.name}的密码`}>重设密码</Button>
      {a.status === 'ACTIVE'
        ? <Button size="sm" variant="danger" disabled={Boolean(rowBusy)} onClick={() => { setNotice(''); setAction({ kind: 'stop', account: a }) }} aria-label={`停用${a.name}`}>停用</Button>
        : <Button size="sm" loading={rowBusy === a.display_account_id} disabled={Boolean(rowBusy)} onClick={() => void restore(a)} aria-label={`恢复${a.name}`}>恢复</Button>}
    </span>
  )
  const columns: TableColumn<DisplayAccount>[] = [
    { key: 'name', title: '名称', minWidth: 140, render: a => <Truncate text={a.name} /> },
    { key: 'login', title: '登录账号', minWidth: 130, render: a => <span className="ins-mono">{a.login_name}</span> },
    { key: 'status', title: '状态', width: 104, render: a => statusPill(a, insurerOff) },
    { key: 'last', title: '最近登录', width: 140, render: lastLogin },
    { key: 'actions', title: '操作', minWidth: 240, render: actions },
  ]
  const narrow = useSyncExternalStore(subscribeNarrow, narrowNow, () => false)
  const cards = (rows: DisplayAccount[]) => (
    <ul className="ins-display-cards" aria-label="大屏幕账号">
      {rows.map(a => (
        <li key={a.display_account_id} className="ins-display-card">
          <div className="ins-display-card__head"><strong className="ins-display-card__name">{a.name}</strong>{statusPill(a, insurerOff)}</div>
          <dl className="ins-facts">
            <div><dt>登录账号</dt><dd className="ins-mono">{a.login_name}</dd></div>
            <div><dt>最近登录</dt><dd>{lastLogin(a)}</dd></div>
          </dl>
          {actions(a)}
        </li>
      ))}
    </ul>
  )
  const create = <Button variant="primary" onClick={() => { setNotice(''); setCreating(true) }}>新建大屏幕账号</Button>

  return (
    <div className="ins-tab">
      <div className="ins-bar">
        <p className="ins-muted">大屏幕账号用于办公室长期挂着的屏幕，用账号密码登录，看到的和这家保险公司的人一样。登录后一直保持登录（10 年）；只有重设密码、停用这个账号、停用这家保险公司时才会退出。屏幕页面开着就会自动续上登录，关着超过 400 天才要重新输入密码。</p>
        {items && items.length > 0 && create}
      </div>
      {insurerOff && <p className="ins-warn" role="status">保险公司已停用，这些大屏幕账号现在都不能登录。</p>}
      {loadError ? <ErrorState message={loadError} onRetry={() => setTick(value => value + 1)} retryLabel="重新读取" />
        : !items ? <Loading label="正在读取大屏幕账号…" />
          : items.length === 0 ? <EmptyState title="还没有大屏幕账号" description="新建一个，给办公室的屏幕用：填名称、登录账号和密码，屏幕上登录即可。" action={create} />
            : narrow ? cards(items) : <Table label="大屏幕账号" columns={columns} rows={items} rowKey="display_account_id" />}
      {rowError && <p className="ins-error" role="alert">{rowError}</p>}
      {notice && <p className="ins-notice" role="status">{notice}</p>}

      {creating && <CreateDisplayDrawer insurer={insurer} keys={keys.current} onClose={() => setCreating(false)} onCreated={merge} onUncertain={() => setTick(value => value + 1)} />}
      {action?.kind === 'rename' && <RenameDialog insurer={insurer} account={action.account} keys={keys.current} onClose={() => setAction(null)}
        onDone={saved => { merge(saved); setNotice(`已改名：${saved.name}`) }} />}
      {action?.kind === 'password' && <PasswordDialog insurer={insurer} account={action.account} keys={keys.current} onClose={() => setAction(null)}
        onDone={saved => { merge(saved); setNotice(`已重设密码：${saved.name}。这台屏幕要用新密码重新登录。`) }} />}
      {action?.kind === 'stop' && <StopDialog insurer={insurer} account={action.account} keys={keys.current} onClose={() => setAction(null)}
        onDone={saved => { merge(saved); setNotice(`已停用：${saved.name}`) }} />}
    </div>
  )
}

interface WriteProps { insurer: Insurer; keys: CommandKeys; onClose: () => void }

function CreateDisplayDrawer({ insurer, keys, onClose, onCreated, onUncertain }: WriteProps & { onCreated: (saved: DisplayAccount) => void; onUncertain: () => void }) {
  const [name, setName] = useState('')
  const [loginName, setLoginName] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<{ name?: string; login?: string; password?: string }>({})
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  // 建好后只在这里显示一次密码；关掉抽屉就没了
  const [done, setDone] = useState<{ account: DisplayAccount; password: string } | null>(null)

  async function submit() {
    if (busy) return
    const body = { name: name.trim(), login_name: loginName, password }
    const next = {
      name: !body.name ? '请填写名称' : body.name.length > 32 ? '名称最多 32 个字' : undefined,
      login: displayLoginProblem(loginName) || undefined,
      password: displayPasswordProblem(password) || undefined,
    }
    setErrors(next)
    if (next.name || next.login || next.password) return
    setBusy(true); setFormError('')
    try {
      const account = await runWrite(keys, 'create', { ...body, password: secretFingerprint(password) }, key => insurersApi.createDisplay(insurer.insurer_id, body, key))
      setDone({ account, password })
      onCreated(account)
    } catch (reason) {
      if (insurerErrorUncertain(reason)) onUncertain()
      setFormError(insurerErrorText(reason))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Drawer open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} closeOnScrim={!busy && !done} title="新建大屏幕账号" size="md"
      footer={done ? <Button variant="primary" onClick={onClose}>完成</Button> : <>
        {formError && <p className="ins-error" role="alert">{formError}</p>}
        <Button onClick={onClose} disabled={busy}>取消</Button>
        <Button variant="primary" onClick={() => void submit()} loading={busy}>新建</Button>
      </>}>
      {done ? (
        <section className="ins-done" role="status" aria-label={`${done.account.name} 已新建`}>
          <h3 className="ins-done__title">{done.account.name} 已新建</h3>
          <dl className="ins-facts">
            <div><dt>登录账号</dt><dd className="ins-mono">{done.account.login_name}</dd></div>
            <div><dt>密码</dt><dd className="ins-mono">{done.password}</dd></div>
          </dl>
          <p className="ins-warn">请记下来，之后看不到密码。</p>
        </section>
      ) : (
        <form className="ins-form" noValidate onSubmit={event => { event.preventDefault(); void submit() }}>
          <TextField label="名称" value={name} maxLength={32} placeholder="例如：理赔中心大屏" error={errors.name} disabled={busy}
            onChange={e => { setName(e.target.value); setFormError('') }} />
          <TextField label="登录账号" value={loginName} maxLength={32} autoComplete="off" autoCapitalize="none" spellCheck={false} hint={`${DISPLAY_LOGIN_RULE}，不能以 sms_ 或 released_ 开头`}
            error={errors.login} disabled={busy} onChange={e => { setLoginName(e.target.value); setFormError('') }} />
          <TextField label="密码" value={password} maxLength={1024} autoComplete="off" spellCheck={false} hint={`至少 ${DISPLAY_PASSWORD_MIN} 位，不能有空格；新建后只显示这一次`}
            error={errors.password} disabled={busy} onChange={e => { setPassword(e.target.value); setFormError('') }} />
        </form>
      )}
    </Drawer>
  )
}

function RenameDialog({ insurer, account, keys, onClose, onDone }: WriteProps & { account: DisplayAccount; onDone: (saved: DisplayAccount) => void }) {
  const [name, setName] = useState(account.name)
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    if (busy) return
    const next = name.trim()
    if (!next) { setProblem('请填写名称'); return }
    setBusy(true); setError('')
    try {
      const saved = await runWrite(keys, `rename:${account.display_account_id}`, { name: next, v: account.version },
        key => insurersApi.updateDisplay(insurer.insurer_id, account.display_account_id, { name: next }, account.version, key))
      onDone(saved); onClose()
    } catch (reason) { setError(insurerErrorText(reason)) } finally { setBusy(false) }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={`改名 · ${account.name}`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" onClick={() => void save()} loading={busy}>保存</Button></>}>
      <p className="ins-muted">只改名称，这台屏幕不会退出登录。</p>
      <TextField label="新名称" value={name} maxLength={32} error={problem || undefined} disabled={busy} onChange={e => { setName(e.target.value); setProblem('') }} />
      {error && <p className="ins-error" role="alert">{error}</p>}
    </Dialog>
  )
}

function PasswordDialog({ insurer, account, keys, onClose, onDone }: WriteProps & { account: DisplayAccount; onDone: (saved: DisplayAccount) => void }) {
  const [password, setPassword] = useState('')
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    if (busy) return
    const next = displayPasswordProblem(password)
    if (next) { setProblem(next); return }
    setBusy(true); setError('')
    try {
      const saved = await runWrite(keys, `password:${account.display_account_id}`, { password: secretFingerprint(password) },
        key => insurersApi.setDisplayPassword(insurer.insurer_id, account.display_account_id, password, key))
      onDone(saved); onClose()
    } catch (reason) { setError(insurerErrorText(reason)) } finally { setBusy(false) }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={`重设密码 · ${account.name}`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="danger" onClick={() => void save()} loading={busy}>重设密码</Button></>}>
      <p className="ins-warn">这台屏幕会退出登录，要用新密码重新登录。</p>
      <TextField label="新密码" value={password} maxLength={1024} autoComplete="off" spellCheck={false} hint={`至少 ${DISPLAY_PASSWORD_MIN} 位，不能有空格`} error={problem || undefined} disabled={busy}
        onChange={e => { setPassword(e.target.value); setProblem('') }} />
      {error && <p className="ins-error" role="alert">{error}</p>}
    </Dialog>
  )
}

function StopDialog({ insurer, account, keys, onClose, onDone }: WriteProps & { account: DisplayAccount; onDone: (saved: DisplayAccount) => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run() {
    if (busy) return
    setBusy(true); setError('')
    try {
      const saved = await runWrite(keys, `status:${account.display_account_id}`, { status: 'SUSPENDED', v: account.version },
        key => insurersApi.updateDisplay(insurer.insurer_id, account.display_account_id, { status: 'SUSPENDED' }, account.version, key))
      onDone(saved); onClose()
    } catch (reason) { setError(insurerErrorText(reason)) } finally { setBusy(false) }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} role="alertdialog" closeDisabled={busy} title={`停用 ${account.name}？`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="danger" loading={busy} onClick={() => void run()}>确认停用</Button></>}>
      <p className="ins-muted">停用后这台屏幕会马上退出登录，不能再登录，以后可以恢复。</p>
      {error && <p className="ins-error" role="alert">{error}</p>}
    </Dialog>
  )
}

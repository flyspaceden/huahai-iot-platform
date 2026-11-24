// 我的账号：一页卡片——姓名、手机号、登录密码、最近登录记录、退出其他电脑。
// 密码对话框由顶栏持有（避免循环引用），这里只负责触发；手机号更换复用 PhoneChange。
import { useCallback, useEffect, useState } from 'react'
import { adminApi } from '../api'
import PhoneChange from '../PhoneChange'
import { Button, Card, Dialog, EmptyState, ErrorState, Loading, Pill } from '../design'
import { SESSION_ENDED_EVENT, sessionEnded } from '../governanceShared'
import { uiError } from '../uiError'
import type { LoginRecord } from '../types'
import './account.css'

const METHOD_LABELS: Record<LoginRecord['method'], string> = { QR: '扫码', SMS: '短信', PASSWORD: '密码' }

export function loginTime(at: string) {
  return Number.isFinite(Date.parse(at))
    ? new Date(at).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
    : '时间未确认'
}

export default function MyAccount({ name, platformAdmin, passwordSettable, onPassword }: {
  name: string
  /** 平台超级管理员没有手机号，不显示手机号一行。 */
  platformAdmin: boolean
  passwordSettable: boolean
  /** 打开“设置登录密码 / 修改密码”对话框。 */
  onPassword: () => void
}) {
  const [phone, setPhone] = useState<string | null>(null)
  const [items, setItems] = useState<LoginRecord[] | null>(null)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState('')
  const [revokeError, setRevokeError] = useState('')

  const endSession = (reason: unknown) => { if (sessionEnded(reason)) { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); return true } return false }
  const load = useCallback(async (signal?: AbortSignal) => {
    setError('')
    try { setItems(await adminApi.listLogins(signal)) }
    catch (reason) {
      if (signal?.aborted || endSession(reason)) return
      setError(uiError(reason, '登录记录读取失败，请重试。'))
    }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  // 手机号（脱敏）来自 /me 的 phone_masked（“+86139****5504”），界面同人员页去掉 +86；读不到就只显示“更换”
  useEffect(() => {
    let active = true
    void adminApi.read<{ phone_masked?: string | null }>('/me').then(me => { if (active && typeof me?.phone_masked === 'string') setPhone(me.phone_masked.replace(/^\+86/, '')) }).catch(() => {})
    return () => { active = false }
  }, [])

  const revoke = async () => {
    if (busy) return
    setBusy(true); setRevokeError('')
    try {
      const count = await adminApi.revokeOtherSessions()
      setConfirming(false)
      setResult(count > 0 ? `已退出其他 ${count} 台电脑` : '没有其他在线的电脑')
      await load()
    } catch (reason) {
      if (endSession(reason)) return
      setRevokeError(uiError(reason, '退出未完成，请重试。'))
    } finally { setBusy(false) }
  }

  return <div className="account-page">
    <Card className="account-card">
      <dl className="account-rows">
        <div className="account-row"><dt>姓名</dt><dd className="account-value">{name}</dd></div>
        {(!platformAdmin || phone) && <div className="account-row"><dt>手机号</dt><dd className="account-action">{phone && <span className="account-value">{phone}</span>}<PhoneChange /></dd></div>}
        <div className="account-row"><dt>登录密码</dt><dd className="account-action"><Button variant="secondary" size="sm" onClick={onPassword}>{passwordSettable ? '设置新密码' : '修改'}</Button></dd></div>
      </dl>
    </Card>
    <Card className="account-card" title="最近登录记录" description="最近 30 天，最多显示 20 条"
      actions={<Button variant="danger" size="sm" onClick={() => { setRevokeError(''); setConfirming(true) }}>退出其他电脑</Button>}>
      {result && <p className="account-result" role="status">{result}</p>}
      {items === null && !error ? <Loading label="正在读取登录记录" />
        : error ? <ErrorState compact title="登录记录读取失败" message={error} onRetry={() => { void load() }} />
        : items!.length === 0 ? <EmptyState compact title="最近 30 天没有登录记录" />
        : <ul className="account-logins">{items!.map(item => <li key={item.id} className="account-login">
          <span className="account-login__time">{loginTime(item.occurredAt)}</span>
          <span className="account-login__meta">{[METHOD_LABELS[item.method], item.deviceLabel, item.ipMasked].filter(Boolean).join(' · ')}</span>
          <span className="account-login__tags">
            {item.isCurrent && <Pill tone="ok">本机</Pill>}
            {item.isNewDevice && <Pill tone="warn">新电脑</Pill>}
            {!item.active && <Pill tone="neutral">已退出</Pill>}
          </span>
        </li>)}</ul>}
    </Card>
    <Dialog open={confirming} onClose={() => { if (!busy) setConfirming(false) }} title="退出其他电脑" role="alertdialog" closeDisabled={busy}
      footer={<><Button onClick={() => setConfirming(false)} disabled={busy}>取消</Button><Button variant="danger" loading={busy} onClick={() => { void revoke() }}>确认退出</Button></>}>
      <p>其他电脑会立即退出登录，当前这台不受影响。</p>
      {revokeError && <p className="form-error" role="alert">{revokeError}</p>}
    </Dialog>
  </div>
}

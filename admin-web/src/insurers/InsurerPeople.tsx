import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Button, ErrorState, Loading, Pill, Table, TextField, type TableColumn } from '../design'
import { insurerErrorText, insurerErrorUncertain, insurersApi, newKey, type Insurer, type Member } from './insurers.api'
import { createCommandKeys, phoneText } from './model'

/** 人员标签：名单（姓名、手机号、状态）、添加、改姓名、停用 / 恢复、解除微信绑定（点两次）。加好以后这个人用手机号登录小程序就能看。 */
export default function InsurerPeople({ insurer, onChanged }: { insurer: Insurer; onChanged?: () => void }) {
  const [members, setMembers] = useState<Member[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [tick, setTick] = useState(0)
  const [name, setName] = useState('')
  const [phone, setPhone] = useState('')
  const [addError, setAddError] = useState('')
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState<{ id: string; name: string } | null>(null)
  const [rowBusy, setRowBusy] = useState<string | null>(null)
  const [rowError, setRowError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirmUnbind, setConfirmUnbind] = useState<string | null>(null)
  const keys = useRef(createCommandKeys(newKey))

  useEffect(() => {
    let alive = true
    setLoadError('')
    insurersApi.members(insurer.insurer_id)
      .then(list => { if (alive) setMembers(list) })
      .catch(reason => { if (alive) setLoadError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [insurer.insurer_id, tick])

  const merge = (saved: Member) => setMembers(prior => {
    if (!prior) return prior
    return prior.some(item => item.insurer_member_id === saved.insurer_member_id) ? prior.map(item => item.insurer_member_id === saved.insurer_member_id ? saved : item) : [...prior, saved]
  })

  async function add(event: FormEvent) {
    event.preventDefault()
    if (adding) return
    const display = name.trim(), digits = phone.replace(/\D/g, '')
    setNotice('')
    if (!display) { setAddError('请填姓名。'); return }
    if (!/^1\d{10}$/.test(digits)) { setAddError('手机号要 11 位。'); return }
    const body = { display_name: display, phone: digits }
    const key = keys.current.keyFor('add', body)
    setAdding(true); setAddError('')
    try {
      const saved = await insurersApi.addMember(insurer.insurer_id, body, key)
      keys.current.settle('add')
      merge(saved)
      setName(''); setPhone('')
      setNotice(`已添加${saved.display_name}。这个人用手机号登录小程序就能看。`)
      onChanged?.()
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.current.settle('add')
      setAddError(insurerErrorText(reason))
    } finally {
      setAdding(false)
    }
  }

  async function patch(member: Member, change: { display_name?: string; status?: Member['status'] }) {
    if (rowBusy) return
    const slot = `member:${member.insurer_member_id}`
    const key = keys.current.keyFor(slot, change)
    setRowBusy(member.insurer_member_id); setRowError(''); setNotice('')
    try {
      const saved = await insurersApi.updateMember(insurer.insurer_id, member.insurer_member_id, change, key)
      keys.current.settle(slot)
      merge(saved)
      setEditing(null)
      if (change.status) onChanged?.()
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.current.settle(slot)
      setRowError(`${member.display_name}：${insurerErrorText(reason)}`)
    } finally {
      setRowBusy(null)
    }
  }

  async function unbind(member: Member) {
    if (rowBusy) return
    const slot = `unbind:${member.insurer_member_id}`
    const key = keys.current.keyFor(slot, {})
    setRowBusy(member.insurer_member_id); setRowError(''); setNotice('')
    try {
      const saved = await insurersApi.unbindWechat(insurer.insurer_id, member.insurer_member_id, key)
      keys.current.settle(slot)
      merge(saved)
      setConfirmUnbind(null)
      setNotice(`已解除${saved.display_name}的微信绑定。下次要重新用手机号登录小程序。`)
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.current.settle(slot)
      setRowError(`${member.display_name}：${insurerErrorText(reason)}`)
    } finally {
      setRowBusy(null)
    }
  }

  const columns: TableColumn<Member>[] = [
    {
      key: 'display_name', title: '姓名', minWidth: 160,
      render: member => editing?.id === member.insurer_member_id
        ? <TextField label={`${member.display_name}的新姓名`} value={editing.name} maxLength={32} onChange={event => setEditing({ id: member.insurer_member_id, name: event.target.value })} />
        : member.display_name,
    },
    { key: 'phone', title: '手机号', minWidth: 140, render: member => <span className="ins-num">{phoneText(member.phone)}</span> },
    {
      key: 'status', title: '状态', minWidth: 120,
      render: member => member.status === 'SUSPENDED' ? <Pill tone="neutral">已停用</Pill> : member.wechat_bound ? <Pill tone="ok">已登录</Pill> : <Pill tone="neutral">还没登录过</Pill>,
    },
    {
      key: 'alert_push', title: '预警提醒', minWidth: 140,
      render: member => !member.alert_push ? <Pill tone="neutral">已关闭</Pill> : member.oa_bound ? <Pill tone="ok">开 · 已绑服务号</Pill> : <Pill tone="neutral">开 · 未绑服务号</Pill>,
    },
    {
      key: 'actions', title: '操作', width: 320,
      render: member => {
        const busy = rowBusy === member.insurer_member_id
        if (editing?.id === member.insurer_member_id) {
          return (
            <div className="ins-row-acts">
              <Button size="sm" variant="primary" loading={busy} disabled={!editing.name.trim()} onClick={() => void patch(member, { display_name: editing.name.trim() })}>保存</Button>
              <Button size="sm" disabled={busy} onClick={() => setEditing(null)}>取消</Button>
            </div>
          )
        }
        if (confirmUnbind === member.insurer_member_id) {
          return (
            <div className="ins-row-acts">
              <span className="ins-muted">解除后要重新登录才能看。</span>
              <Button size="sm" variant="danger" loading={busy} onClick={() => void unbind(member)}>确认解除</Button>
              <Button size="sm" disabled={busy} onClick={() => setConfirmUnbind(null)}>不解除</Button>
            </div>
          )
        }
        return (
          <div className="ins-row-acts">
            <Button size="sm" disabled={Boolean(rowBusy)} onClick={() => setEditing({ id: member.insurer_member_id, name: member.display_name })} aria-label={`改${member.display_name}的姓名`}>改姓名</Button>
            {member.status === 'ACTIVE'
              ? <Button size="sm" variant="danger" loading={busy} disabled={Boolean(rowBusy)} onClick={() => void patch(member, { status: 'SUSPENDED' })} aria-label={`停用${member.display_name}`}>停用</Button>
              : <Button size="sm" loading={busy} disabled={Boolean(rowBusy)} onClick={() => void patch(member, { status: 'ACTIVE' })} aria-label={`恢复${member.display_name}`}>恢复</Button>}
            {member.status === 'ACTIVE' && member.wechat_bound
              && <Button size="sm" disabled={Boolean(rowBusy)} onClick={() => { setRowError(''); setConfirmUnbind(member.insurer_member_id) }} aria-label={`解除${member.display_name}的微信绑定`}>解除微信绑定</Button>}
          </div>
        )
      },
    },
  ]

  return (
    <div className="ins-tab">
      {loadError
        ? <ErrorState message={loadError} onRetry={() => setTick(value => value + 1)} retryLabel="重新读取" />
        : !members
          ? <Loading label="正在读取人员…" />
          : <Table columns={columns} rows={members} rowKey="insurer_member_id" label="保险公司人员" emptyText="还没有人员。在下面添加。" />}
      {rowError && <p className="ins-error" role="alert">{rowError}</p>}
      <form className="ins-add" onSubmit={event => void add(event)} aria-label="添加人员">
        <TextField label="姓名" value={name} maxLength={32} placeholder="例如 王经理" onChange={event => { setName(event.target.value); setAddError('') }} />
        <TextField label="手机号" value={phone} inputMode="numeric" maxLength={13} placeholder="11 位手机号" onChange={event => { setPhone(event.target.value); setAddError('') }} />
        <Button type="submit" variant="primary" loading={adding}>添加</Button>
      </form>
      {addError && <p className="ins-error" role="alert">{addError}</p>}
      {notice && <p className="ins-notice" role="status">{notice}</p>}
      <p className="ins-muted">加好以后，这个人用手机号登录小程序就能看。停用后马上看不到。</p>
    </div>
  )
}

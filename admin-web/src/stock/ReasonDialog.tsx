// 作废、报损、报废这类要写原因的操作共用的弹窗。
import { useState } from 'react'
import { Button, Dialog, TextField } from '../design'
import { TRY_AGAIN, useCommand } from '../useCommand'
import { LIMITS } from './match'

/** onConflict：别人刚改过时重读，下次用新的版本号。 */
export function ReasonDialog<T>({ title, submitLabel, danger, send, onConflict, onClose, onDone }: { title: string; submitLabel: string; danger?: boolean; send: (reason: string, key: string) => Promise<T>; onConflict: () => Promise<unknown>; onClose: () => void; onDone: (saved: T) => void }) {
  const [reason, setReason] = useState(''), text = reason.trim()
  const { run, busy, uncertain, error } = useCommand<T>(key => send(text, key), async () => { await onConflict(); return undefined }, TRY_AGAIN)
  const submit = async () => { if (!text) return; const saved = await run(); if (saved !== undefined) onDone(saved) }
  return <Dialog open role="alertdialog" title={title} onClose={onClose} closeDisabled={busy || uncertain}
    footer={<><Button disabled={busy || uncertain} onClick={onClose}>取消</Button><Button variant={danger ? 'danger' : 'primary'} loading={busy} disabled={!text} onClick={() => { void submit() }}>{submitLabel}</Button></>}>
    <TextField label="原因" required maxLength={LIMITS.reason} disabled={busy || uncertain} value={reason} onChange={event => setReason(event.target.value)} />
    {error && <p role="alert" className="stock-error">{error}</p>}
  </Dialog>
}

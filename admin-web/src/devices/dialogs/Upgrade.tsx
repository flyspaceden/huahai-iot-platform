// 升级到这种盒子最新的程序，或换回上一版。盒子自己执行，这里每 10 秒看一次做到哪。
import { useEffect, useState } from 'react'
import { usePondApi } from '../../AdminPondContext'
import { Button } from '../../design'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import { newer } from '../../versions'
import { APP_SETTLED, appStatus } from '../box/BoxCards'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, explained, InBoxPond, Reading, useLoaded } from './shared'
import { readProgram, statePath, UPGRADE_TEXT, type AppState } from './useProgram'

export const UpgradeDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><Upgrade {...props} /></InBoxPond>

/** 退回过一次以后，“上一版”可能比现在的新，照实际方向说。 */
const direction = (to: string, from: string | null) => `${from && newer(to, from) ? '升到' : '退回到'} ${to}`

function Upgrade({ detail: { box }, onClose, onDone }: BoxDialogProps) {
  const api = usePondApi(), path = statePath(box.gateway_id)
  const loaded = useLoaded(() => readProgram(api, box.gateway_id), [box.gateway_id])
  const [polled, setPolled] = useState<AppState | null>(null), [goBack, setGoBack] = useState(false)
  const { run, busy, uncertain, error } = useCommand<true>(undefined, undefined, TRY_AGAIN)
  const state = polled ?? loaded.data?.state, latest = loaded.data?.latest, ready = state !== undefined
  useEffect(() => {
    if (!ready || busy || uncertain) return
    const timer = window.setInterval(() => { api.read<AppState>(path).then(setPolled, () => undefined) }, 10_000)
    return () => window.clearInterval(timer)
  }, [ready, busy, uncertain, path])

  if (!state) return <DialogForm title="升级程序" description={box.name} onClose={onClose}><Reading {...loaded} /></DialogForm>
  const working = !APP_SETTLED.includes(state.status), able = state.capability_ready && !working
  const status = appStatus(state.status, box.state === 'OFFLINE')
  const target = goBack ? state.previous_version : able && latest && (!state.active_version || newer(latest, state.active_version)) ? latest : null
  const back = state.previous_version ? direction(state.previous_version, state.active_version) : ''
  const submit = async () => {
    const sent = await run(key => explained((goBack
      ? api.mutate(`/gateway-app-deployments/${state.deployment_id}/rollback`, 'POST', { expected_version: state.deployment_version }, { idempotencyKey: key })
      : api.mutate('/gateway-app-deployments', 'POST', { gateway_id: box.gateway_id, release_version: target, expected_version: state.deployment_version }, { idempotencyKey: key })).then(() => true as const), UPGRADE_TEXT),
    async () => { setPolled(await api.read<AppState>(path)); return undefined })
    if (sent) onDone(`开始${goBack ? back : `升级到 ${target}`}，${box.state === 'OFFLINE' ? '盒子联网后自己做完' : '约 3 分钟'}`)
  }
  return <DialogForm title={goBack ? back : '升级程序'} description={box.name} submitLabel={target ? goBack ? back : '开始升级' : undefined} busy={busy} uncertain={uncertain} error={error}
    actions={!goBack && able && back && state.previous_version !== target && state.deployment_id && <Button variant="text" disabled={busy || uncertain} onClick={() => setGoBack(true)}>{back}</Button>}
    onSubmit={() => { void submit() }} onClose={onClose}>
    <p className="device-dialog-version">{state.active_version ?? '版本未知'}{target && ` → ${target}`}</p>
    {status && <p role="status">{status}{working && state.desired_version && `（${state.desired_version}）`}</p>}
    {target ? <p>会短暂停止读数，完成后自动恢复。{!goBack && state.active_version && `不成功会自动退回 ${state.active_version}。`}</p>
      : !working && (!state.capability_ready ? <p>这台盒子还不能远程升级，请联系平台。</p> : latest ? <p>已经是最新版本。</p> : <p>这种盒子还没有新程序。</p>)}
  </DialogForm>
}

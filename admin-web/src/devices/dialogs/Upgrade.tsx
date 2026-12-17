// 升级到这种盒子最新的程序，或退回上一版。盒子自己执行，这里每 10 秒看一次做到哪。
import { useEffect, useState } from 'react'
import { adminApi } from '../../api'
import { usePondApi } from '../../AdminPondContext'
import { Button } from '../../design'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, explained, InBoxPond, Reading, useLoaded } from './shared'

export const UpgradeDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><Upgrade {...props} /></InBoxPond>

type Release = { version: string; target_hardware: string }
type AppState = { deployment_version: number; deployment_id: string | null; status: string; active_version: string | null; previous_version: string | null; desired_version: string | null; capability_ready: boolean; hardware: string | null }
const STATUS: Record<string, string> = {
  PENDING_RELEASE: '等待设备联网', OFFERED: '已下发升级目标', RECEIVED: '设备已接收', DOWNLOADING: '正在下载', VERIFIED: '程序包校验通过', REBOOT_PENDING: '等待重启试运行', TRIAL_BOOT: '正在试运行',
  HEALTHY: '设备报告本地运行健康', DOWNLOAD_FAILED: '下载失败', VERIFY_FAILED: '校验失败', BOOT_FAILED: '启动失败', ROLLED_BACK: '已回退', RECOVERY_REQUIRED: '需要现场恢复',
}
/** 停在这些状态才能再发：别的都是正在做。 */
const SETTLED = ['EMPTY', 'HEALTHY', 'DOWNLOAD_FAILED', 'VERIFY_FAILED', 'BOOT_FAILED', 'ROLLED_BACK', 'RECOVERY_REQUIRED']
const TEXT: Record<string, string> = {
  APP_RELEASE_NOT_COMPATIBLE: '这个版本不适合这台盒子。', APP_RELEASE_DEPLOYMENT_CONFLICT: '盒子正在升级，请稍后再看。', NO_PREVIOUS_HEALTHY_RELEASE: '没有能退回的上一版。',
}
const compare = (a: string, b: string) => a.localeCompare(b, 'en', { numeric: true })

function Upgrade({ detail: { box }, onClose, onDone }: BoxDialogProps) {
  const api = usePondApi(), path = `/gateways/${encodeURIComponent(box.gateway_id)}/application-state`
  const loaded = useLoaded(async () => {
    const [state, releases] = await Promise.all([api.read<AppState>(path), adminApi.read<Release[]>('/gateway-app-releases')])
    return { state, latest: releases.filter(release => release.target_hardware === state.hardware).map(release => release.version).sort(compare).at(-1) }
  }, [box.gateway_id])
  const [newer, setNewer] = useState<AppState | null>(null), [goBack, setGoBack] = useState(false)
  const { run, busy, uncertain, error } = useCommand<true>(undefined, undefined, TRY_AGAIN)
  const state = newer ?? loaded.data?.state, latest = loaded.data?.latest, ready = state !== undefined
  useEffect(() => {
    if (!ready || busy || uncertain) return
    const timer = window.setInterval(() => { api.read<AppState>(path).then(setNewer, () => undefined) }, 10_000)
    return () => window.clearInterval(timer)
  }, [ready, busy, uncertain, path])

  if (!state) return <DialogForm title="升级程序" description={box.name} onClose={onClose}><Reading {...loaded} /></DialogForm>
  const working = !SETTLED.includes(state.status), able = state.capability_ready && !working
  const target = goBack ? state.previous_version : able && latest && (!state.active_version || compare(latest, state.active_version) > 0) ? latest : null
  const submit = async () => {
    const sent = await run(key => explained((goBack
      ? api.mutate(`/gateway-app-deployments/${state.deployment_id}/rollback`, 'POST', { expected_version: state.deployment_version }, { idempotencyKey: key })
      : api.mutate('/gateway-app-deployments', 'POST', { gateway_id: box.gateway_id, release_version: target, expected_version: state.deployment_version }, { idempotencyKey: key })).then(() => true as const), TEXT),
    async () => { setNewer(await api.read<AppState>(path)); return undefined })
    if (sent) onDone(`${goBack ? '开始退回' : '开始升级到'} ${target}，盒子联网后自己做完`)
  }
  return <DialogForm title={goBack ? '退回上一版' : '升级程序'} description={box.name} submitLabel={target ? goBack ? '退回' : '开始升级' : undefined} busy={busy} uncertain={uncertain} error={error}
    actions={!goBack && able && state.previous_version && state.deployment_id && <Button variant="text" disabled={busy || uncertain} onClick={() => setGoBack(true)}>退回上一版</Button>}
    onSubmit={() => { void submit() }} onClose={onClose}>
    <p className="device-dialog-version">{state.active_version ?? '版本未知'}{target && ` → ${target}`}</p>
    {STATUS[state.status] && state.status !== 'HEALTHY' && <p role="status">{STATUS[state.status]}{working && state.desired_version && `（${state.desired_version}）`}</p>}
    {target ? <p>会短暂停止读数，完成后自动恢复。{!goBack && state.active_version && `不成功会自动退回 ${state.active_version}。`}</p>
      : !working && (!state.capability_ready ? <p>这台盒子还不能远程升级，请联系平台。</p> : latest ? <p>已经是最新版本。</p> : <p>这种盒子还没有新程序。</p>)}
  </DialogForm>
}

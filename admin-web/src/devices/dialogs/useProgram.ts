// 盒子的程序：现在哪一版、有没有更新的，以及插 USB 换程序要在后台做的两件事（取文件、登记升级）。
import { useContext } from 'react'
import { adminApi } from '../../api'
import { usePondApi } from '../../AdminPondContext'
import { PROGRAM_HARDWARE, type AppRelease } from '../../boxProgram'
import type { GatewaySerial } from '../../gatewaySerial'
import { PermissionContext } from '../../PermissionContext'
import { reasonOf, TRY_AGAIN, useCommand } from '../../useCommand'
import { newer } from '../../versions'
import { APP_SETTLED } from '../box/BoxCards'
import { canDo, devicesApi, type BoxDetail } from '../devices.api'
import { explained, useLoaded } from './shared'

type Release = { version: string; target_hardware: string }
export type AppState = { deployment_version: number; deployment_id: string | null; status: string; active_version: string | null; previous_version: string | null; desired_version: string | null; capability_ready: boolean; hardware: string | null }
export const UPGRADE_TEXT: Record<string, string> = {
  APP_RELEASE_NOT_COMPATIBLE: '这个版本不适合这台盒子。', APP_RELEASE_DEPLOYMENT_CONFLICT: '盒子正在升级，请稍后再看。', NO_PREVIOUS_HEALTHY_RELEASE: '没有能退回的上一版。',
}
/** 插 USB 换程序时，后端只在盒子离线满 6 小时才顶掉卡住的升级。 */
const USB_TEXT = { ...UPGRADE_TEXT, APP_RELEASE_DEPLOYMENT_CONFLICT: '盒子 6 小时内还联系过平台，正在远程升级。等它升完，或离线满 6 小时再换' }
export const statePath = (gatewayId: string) => `/gateways/${encodeURIComponent(gatewayId)}/application-state`

export const NO_PROGRAM = '要先换程序才能用 4G，现在没有可换的新程序。'

export async function readProgram(api: ReturnType<typeof usePondApi>, gatewayId: string) {
  const [state, releases, bundles] = await Promise.all([api.read<AppState>(statePath(gatewayId)), adminApi.read<Release[]>('/gateway-app-releases'), devicesApi.installBundles()])
  // 最新是哪一版由后端标；登记过程序的才发得出去
  const version = bundles.find(bundle => bundle.latest && bundle.hardware === state.hardware)?.version
  return { state, latest: releases.some(release => release.target_hardware === state.hardware && release.version === version) ? version : undefined }
}

/** on 为 false 时不读。target：能换的新程序，没有就是 undefined。 */
export function useProgram(org: string, detail: BoxDetail, on: boolean) {
  const api = usePondApi(), functions = useContext(PermissionContext), id = detail.box.gateway_id
  const allowed = canDo({ functions, farm: new Set() }, org, 'REPLACE_PROGRAM'), wanted = on && allowed && !!detail.unit
  const loaded = useLoaded(async () => wanted ? readProgram(api, id) : null, [id, wanted])
  const command = useCommand<true>(undefined, undefined, TRY_AGAIN)
  const state = loaded.data?.state, latest = loaded.data?.latest
  const target = state?.hardware === PROGRAM_HARDWARE && latest && (!state.active_version || newer(latest, state.active_version)) ? latest : undefined

  /** 取程序文件，看盒子里现在是哪一版；换不了就抛原因。 */
  const look = async (box: GatewaySerial, version: string) => {
    if (!state?.capability_ready) throw new Error('这台盒子还不能换程序，请联系平台。')
    const release = await adminApi.read<AppRelease>(`/gateway-app-releases/${encodeURIComponent(version)}?files=true`)
    return { release, ...await box.programState(release) }
  }
  /** 登记一次升级，后台显示的版本才对得上；已经登记过同一版就直接往下做。没登记上返回 undefined，原因在 command.error。 */
  const register = async (version: string) => {
    let fresh = await api.read<AppState>(statePath(id)), again = false
    const already = () => fresh.desired_version === version && !APP_SETTLED.includes(fresh.status)
    if (!command.uncertain && already()) return true
    const reread = async () => { fresh = await api.read<AppState>(statePath(id)); return already() ? true as const : undefined }
    const send = () => {
      // 同一个编号重发时内容不能变；replace_pending：盒子离线时顶掉卡住的升级，能不能顶由后端判断
      const body = { gateway_id: id, release_version: version, expected_version: fresh.deployment_version, replace_pending: true }
      const post = (key: string) => api.mutate('/gateway-app-deployments', 'POST', body, { idempotencyKey: key }).then(() => true as const)
      return command.run(key => explained(post(key).catch((reason: unknown) => {
        if (reasonOf(reason) === 'SERIALIZATION_CONFLICT') return post(key)
        throw reason
      }).catch(async (reason: unknown) => {
        const code = reasonOf(reason)
        if (code === 'APP_RELEASE_DEPLOYMENT_CONFLICT' && await reread().catch(() => undefined)) return true as const
        if (code === 'IDEMPOTENCY_CONFLICT') again = true
        throw reason
      }), USB_TEXT), async () => { const done = await reread(); again = !done; return done })
    }
    // 版本变了、编号撞了：盒子还插着，换个编号自动再来，最多两次
    let sent = await send()
    for (let turn = 0; !sent && again && turn < 2; turn++) { again = false; sent = await send() }
    return sent
  }
  return { ...loaded, loading: wanted && !loaded.data && !loaded.failed, allowed, state, latest, target, look, register, uncertain: command.uncertain, busy: command.busy, error: command.error }
}
/** 装好以后说的话：盒子报上来之前不算换好。 */
export const programDone = (version: string) => `新程序已装好，盒子正在重启，可能会再重启一次。10 分钟内别断电，程序变成 ${version} 才算换好。一直没上线，就再插 USB 点一次`

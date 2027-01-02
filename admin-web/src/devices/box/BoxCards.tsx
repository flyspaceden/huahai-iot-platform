// 盒子页的位置、设置、记录三张卡片。
import { useEffect, useState } from 'react'
import type { FarmClient } from '../../api/farm'
import { inUseByOld, isWritten, networkLine, type BoxNetwork, type Written } from '../../boxNetwork'
import { wifiName } from '../../boxWifi'
import { useUnsavedGuard } from '../../companySelection'
import { Button } from '../../design'
import { reasonOf, useCommand } from '../../useCommand'
import { newer } from '../../versions'
import { devicesApi, type BoxDetail, type BoxState, type DeviceAction, type InstallBundle } from '../devices.api'
import { Line, when } from './Line'

export type BoxDialog = 'move' | 'replace' | 'retire' | 'rename' | 'wifi' | 'network' | 'camera' | 'upgrade' | 'program' | 'busParams' | 'report'
type Props = {
  detail: BoxDetail
  can: (action: DeviceAction) => boolean
  onDialog: (dialog: BoxDialog) => void
}

export function BoxPlace({ detail, can, onDialog }: Props) {
  const { box, station } = detail, idle = !box.installed
  // 还在装的先装完；看不到设备版本的人（按塘成员）提交不了
  const free = box.state !== 'INSTALLING' && box.expected !== null
  const where = idle ? (box.state === 'SCRAPPED' ? '已报废' : '没装') : box.place === 'STATION' ? station.name : [box.unit_name, station.name].filter(Boolean).join('，')
  const move = idle ? can('INSTALL') : can('MOVE_BOX')
  const replace = free && !idle && !box.replacement_id && can('REPLACE_BOX'), retire = free && box.can_retire && can('RETIRE_BOX')
  return <section className="box-card" aria-label="位置">
    <h2>位置</h2>
    <div className="box-lines"><Line name="装在" action={free && box.can_move && move && <Button variant="text" size="sm" onClick={() => onDialog('move')}>{idle ? '装到塘或地块' : '换地方'}</Button>}>{where}</Line></div>
    {(replace || retire) && <div className="box-actions">
      {replace && <Button size="sm" onClick={() => onDialog('replace')}>换一台新盒子</Button>}
      {retire && <Button size="sm" onClick={() => onDialog('retire')}>{idle ? '报废' : '拆回或报废'}</Button>}
    </div>}
  </section>
}

const UPGRADING = '正在升级，约 3 分钟'
/** 照实说升级到哪一步；正常时不说。升级弹窗也用这张。 */
export const APP_STATUS: Record<string, string> = {
  PENDING_RELEASE: '等盒子联网后升级', OFFERED: UPGRADING, RECEIVED: UPGRADING, DOWNLOADING: UPGRADING, VERIFIED: UPGRADING, REBOOT_PENDING: UPGRADING, TRIAL_BOOT: UPGRADING,
  DOWNLOAD_FAILED: '升级没成功', VERIFY_FAILED: '升级没成功', BOOT_FAILED: '升级没成功', ROLLED_BACK: '升级没成功，已自动退回', RECOVERY_REQUIRED: '要到现场恢复',
}
/** 平台收到盒子的结果前一直记“等升级”：盒子在线时其实已经在下载，照实说正在升级。 */
export const appStatus = (status: string, box: BoxState) => status === 'PENDING_RELEASE' && reachable(box) ? APP_STATUS.OFFERED : APP_STATUS[status]
/** 读数晚了就可能已经断网，失联 6 小时后才算离线。 */
export const reachable = (box: BoxState) => !['DELAYED', 'OFFLINE', ...IDLE].includes(box)
/** 停在这些状态才算做完，也才能再发；别的都是正在做。 */
export const APP_SETTLED = ['EMPTY', 'HEALTHY', 'DOWNLOAD_FAILED', 'VERIFY_FAILED', 'BOOT_FAILED', 'ROLLED_BACK', 'RECOVERY_REQUIRED']
/** 同型号最新的程序，比盒子上的新才返回。读不出来时不提示升级，不影响这一页。 */
export function useUpgrade(detail: BoxDetail, allowed: boolean): string {
  const [bundles, setBundles] = useState<InstallBundle[]>([])
  useEffect(() => {
    if (!allowed) return
    let live = true
    devicesApi.installBundles().then(value => { if (live) setBundles(value) }).catch(() => {})
    return () => { live = false }
  }, [allowed])
  const { hardware, app } = detail.settings
  const latest = bundles.find(item => item.latest && item.hardware === hardware?.code)?.version
  return allowed && latest && newer(latest, app?.active_version ?? null) ? latest : ''
}

/** 平台不让连、或没在用的盒子：不会来取设置，报告也是旧的。 */
const IDLE: BoxState[] = ['ACCESS_STOPPED', 'NOT_INSTALLED', 'SCRAPPED']
const unsettled = (network: BoxNetwork) => network.desired?.status === 'PENDING' || network.desired?.status === 'FETCHED'
/** 存了新的联网方式，盒子很快会给结果；离线、停了接入、等人插 USB 的等不到，刚用 USB 写好的等得到。 */
export const networkWaiting = ({ box, settings: { network, wifi_ssid_hex } }: BoxDetail, written?: Written | null) => !!network && unsettled(network) && !inUseByOld(network, wifi_ssid_hex) && !IDLE.includes(box.state)
  && (isWritten(network, written) && !written!.late || network.support === 'READY' && network.desired?.via !== 'USB' && box.state !== 'OFFLINE')

const RETRY_REFUSED: Record<string, string> = { NETWORK_RETRY_UNAVAILABLE: '现在不能再试，请重新填写后保存', NETWORK_SWITCH_UNSUPPORTED: '这台盒子的程序还不支持，请先升级或用 USB 改' }
type Saving = { client: FarmClient; org: string; onSaved: (message: string, result?: { pending: boolean }) => void }
function NetworkValue({ client, org, detail, network, canRetry, written, onSaved }: Saving & { detail: BoxDetail; network: BoxNetwork; canRetry: boolean; written?: Written | null }) {
  const { run, busy, uncertain, error } = useCommand<BoxNetwork | string>(key => devicesApi.retryNetwork(client, org, detail.box.gateway_id, key).catch((reason: unknown) => {
    // 被拒说明页面上的状态旧了：当成有结果，好让盒子页重读
    const text = RETRY_REFUSED[reasonOf(reason)]
    if (text) return text
    throw reason
  }))
  useUnsavedGuard(busy || uncertain)
  const idle = IDLE.includes(detail.box.state)
  const { main, sub, tone } = networkLine(idle && unsettled(network) ? { ...network, desired: null } : network, !idle && detail.box.state !== 'OFFLINE', written)
  const retry = async () => {
    const result = await run()
    if (typeof result === 'string') onSaved(result, { pending: true })
    else if (result) onSaved('已让盒子再试一次')
  }
  return <>
    <span className="box-network" data-tone={tone}>{main}</span>
    {sub && <span className="box-network devices-muted">{sub}</span>}
    {canRetry && network.desired?.can_retry && <Button size="sm" loading={busy} onClick={() => { void retry() }}>再试一次</Button>}
    {error && <p role="alert" className="box-error">{error}</p>}
  </>
}

export function BoxSettings({ client, org, detail, can, upgrade, placed = false, written, onDialog, onSaved }: Props & Saving & { upgrade: string; placed?: boolean; written?: Written | null }) {
  const { box, settings: { hardware, app, wifi_ssid_hex } } = detail
  const network = detail.settings.network?.support === 'READY' ? detail.settings.network : null, ed2 = hardware?.code === 'ED2-V1'
  // 程序太旧的 ED2：能改联网方式的人也从这里进，要用 4G 时弹窗会带着先换程序
  const old = ed2 && detail.settings.network?.support === 'UNSUPPORTED' && can('CHANGE_NETWORK') ? detail.settings.network : null
  const edit = (dialog: BoxDialog, name: string) => <Button variant="text" size="sm" aria-label={`改${name}`} onClick={() => onDialog(dialog)}>改</Button>
  const status = app && appStatus(app.status, box.state), busy = !!app && !APP_SETTLED.includes(app.status)
  const wifi = wifiName(wifi_ssid_hex)
  return <section className="box-card" aria-label="设置">
    <h2>设置</h2>
    <div className="box-lines">
      <Line name="名称" action={can('RENAME') && edit('rename', '名称')}>{box.name}</Line>
      {network && <Line name="联网方式" action={can('CHANGE_NETWORK') && edit('network', '联网方式')}><NetworkValue client={client} org={org} detail={detail} network={network} canRetry={can('CHANGE_NETWORK')} written={written} onSaved={onSaved} /></Line>}
      {!network && hardware?.network_mode === 'LTE' && <Line name="网络">4G</Line>}
      {/* WiFi 名称能打开盒子页的人都能看；“改”只给有权限的人。没名称又不能改时不显示空的一行 */}
      {old && <Line name="联网方式" action={edit('network', '联网方式')}>{unsettled(old) && !inUseByOld(old, wifi_ssid_hex) ? networkLine(old, false, written).main : wifi ? `WiFi：${wifi}` : 'WiFi'}</Line>}
      {!network && !old && hardware?.network_mode === 'WIFI' && (wifi || can('CHANGE_WIFI')) && <Line name="WiFi" action={can('CHANGE_WIFI') && edit('wifi', ' WiFi')}>{wifi}</Line>}
      {/* 相机设置经 USB 写进盒子，只有 ED2 带相机模块 */}
      {ed2 && can('CHANGE_WIFI') && <Line name="相机设置" action={edit('camera', '相机设置')}>{''}</Line>}
      <Line name="程序" action={<div className="box-line__actions">
        {upgrade && !busy && <Button variant="text" size="sm" onClick={() => onDialog('upgrade')}>升级到 {upgrade}</Button>}
        {ed2 && placed && can('REPLACE_PROGRAM') && <Button variant="text" size="sm" aria-label="用 USB 换程序" onClick={() => onDialog('program')}>用 USB 换</Button>}
      </div>}>{app?.active_version ?? '—'}{status && <span className="box-network" data-tone={busy ? 'wait' : 'bad'}>{status}</span>}</Line>
      <Line name="型号">{hardware?.display_name ?? '—'}</Line>
    </div>
  </section>
}

const FIRST = 10
export function BoxRecords({ detail, onCheck }: { detail: BoxDetail; onCheck?: () => void }) {
  const [all, setAll] = useState(false)
  const rows = all ? detail.records : detail.records.slice(0, FIRST)
  return <section className="box-card" aria-label="记录">
    <header><h2>记录</h2>{onCheck && <Button variant="text" size="sm" onClick={onCheck}>核对</Button>}</header>
    {rows.length ? <ul className="box-log">{rows.map((row, index) => <li key={`${row.at}:${index}`}><time className="ds-num devices-muted" dateTime={row.at}>{when(row.at)}</time><span>{row.text}</span>{row.actor_name && <span className="devices-muted">{row.actor_name}</span>}</li>)}</ul> : <p className="box-empty">还没有记录</p>}
    {detail.records.length > FIRST && !all && <div className="box-actions"><Button variant="text" size="sm" onClick={() => setAll(true)}>看更早的</Button></div>}
  </section>
}

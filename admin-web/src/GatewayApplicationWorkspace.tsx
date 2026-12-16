import { uiError } from './uiError'
import { useAdminPond,usePondApi,pondAccessEnded } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { Gateway, Station } from './types'
import './sensor-configuration.css'
import { Button, PageHeader, Select } from './design'

type Release = { version: string; target_hardware: string; package_sha256: string; registered_at: string }
type AppState = { deployment_version: number; deployment_id: string | null; status: string; active_version: string | null; previous_version: string | null; desired_version: string | null; local_health: string; cloud_confirmation: boolean | null; capability_ready: boolean; hardware: string | null; vendor_firmware: string | null; launcher_version: string | null }
const names: Record<string, string> = { EMPTY: '未登记应用状态', PENDING_RELEASE: '等待设备联网', OFFERED: '已下发升级目标', RECEIVED: '设备已接收', DOWNLOADING: '正在下载', VERIFIED: '程序包校验通过', REBOOT_PENDING: '等待重启试运行', TRIAL_BOOT: '正在试运行', HEALTHY: '设备报告本地运行健康', DOWNLOAD_FAILED: '下载失败', VERIFY_FAILED: '校验失败', BOOT_FAILED: '启动失败', ROLLED_BACK: '已回退', RECOVERY_REQUIRED: '需要现场恢复' }
const terminal = new Set(['EMPTY','HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED'])

export default function GatewayApplicationWorkspace(props:Parameters<typeof GatewayApplicationWorkspaceContent>[0]) { const pond=useAdminPond();if(adminApi.mode==='api'&&!pond?.unit)return <p className="boundary-note">请先选择塘口</p>;return <GatewayApplicationWorkspaceContent key={pond?.scopeKey??props.station?.id??'none'} {...props}/> }
function GatewayApplicationWorkspaceContent({ station, gateways, roles }: { station?: Station; gateways: Gateway[]; roles: string[] }) {
  const pondApi=usePondApi()
  const [gatewayId, setGatewayId] = useState('')
  const [releases, setReleases] = useState<Release[]>([])
  const [state, setState] = useState<AppState | null>(null)
  const [selected, setSelected] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [refresh, setRefresh] = useState(0)
  const generation = useRef(0)
  const locked = useRef(false)
  const nonce = useRef(crypto.randomUUID())
  const permission = usePermissionCheck()
  const canEdit = adminApi.mode === 'api' && pondApi.context?.canWrite===true && permission('/gateway-app-deployments', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r)))
  useEffect(() => { generation.current++; setGatewayId(''); setState(null); setConfirmed(false); setSelected(''); setNotice(''); setError('') }, [station?.id])
  useEffect(() => {
    const scope = ++generation.current; let active = true
    setError('')
    if (!gatewayId || adminApi.mode !== 'api') return
    const load = async () => {
      try {
        const [available, status] = await Promise.all([adminApi.read<Release[]>('/gateway-app-releases'), pondApi.read<AppState>(`/gateways/${gatewayId}/application-state`)])
        if (active && scope === generation.current) { setReleases(available); setState(status); setError('') }
      } catch(e) { if (active && scope === generation.current) {setError('应用升级服务未就绪或暂不可用；没有发起升级。');if(pondAccessEnded(e)){setState(null);setSelected('');setConfirmed(false)}} }
    }
    void load(); const timer = window.setInterval(() => { void load() }, 10000)
    return () => { active = false; clearInterval(timer) }
  }, [gatewayId, refresh])
  useEffect(() => { setConfirmed(false); nonce.current = crypto.randomUUID() }, [state?.deployment_version])
  // 只给这台盒子型号的版本；盒子型号还没核验时照旧全列
  const offered = state?.hardware ? releases.filter(release => release.target_hardware === state.hardware) : releases
  const chosen = offered.some(release => release.version === selected) ? selected : ''
  const submit = async (rollback = false) => {
    if (!state || !canEdit || !confirmed || locked.current) return
    locked.current = true; setBusy(true); setError(''); const scope = generation.current
    try {
      if (rollback) await pondApi.mutate(`/gateway-app-deployments/${state.deployment_id}/rollback`, 'POST', { expected_version: state.deployment_version }, { idempotencyKey: nonce.current + '-rollback' })
      else await pondApi.mutate('/gateway-app-deployments', 'POST', { gateway_id: gatewayId, release_version: chosen, expected_version: state.deployment_version }, { idempotencyKey: nonce.current })
      if (scope === generation.current) { setConfirmed(false); setNotice('升级目标已登记，等待设备执行；这不代表程序已升级成功。'); setRefresh(v => v + 1) }
    } catch (reason) {
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
      if (scope === generation.current) setError(/VERSION|CONFLICT/.test(code) ? '应用目标已变化，请刷新核对。' : uiError(reason, '未能确认升级请求结果，可使用相同按钮重试。'))
    } finally { locked.current = false; setBusy(false) }
  }
  return <section className="page-section collection-workspace"><PageHeader title="采集程序升级" description="只选择已登记的测试版本，不上传任意 Python 文件，不刷写厂商底层固件。" actions={<Button disabled={busy} onClick={() => setRefresh(v => v + 1)}>刷新升级状态</Button>} />
    <Select fieldClassName="collection-gateway" label="采集盒子" disabled={busy} value={gatewayId} onChange={e => { setGatewayId(e.target.value); setState(null); setSelected(''); setConfirmed(false); setNotice('') }} placeholder="请选择当前塘口的盒子" options={gateways.filter(g => g.id && g.stationCode === station?.code).map(g => ({ value: g.id!, label: g.name || g.code }))} />
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status" className="success-copy">{notice}</p>}
    {state && <><div className="collection-state"><div><span>当前已报告应用</span><strong>{state.active_version ?? '尚未确认'}</strong></div><div><span>目标应用</span><strong>{state.desired_version ?? '未选择'}</strong></div><div><span>执行状态</span><strong>{names[state.status] ?? '状态待核对'}</strong></div></div>
      <p>云端连接确认：{state.cloud_confirmation === true ? '设备已回报确认' : '尚未确认'}。本地健康与云端确认分开记录。</p>
      {!state.capability_ready && <p className="boundary-note">尚未登记这台盒子的升级兼容性。需先完成通用启动器首次安装、固件与存储核验；不能直接给旧程序下发升级包。</p>}
      <p>硬件：{state.hardware ?? '待核验'}；厂商固件：{state.vendor_firmware ?? '待核验'}；启动器：{state.launcher_version ?? '待核验'}。</p>
      <Select label="已登记程序版本" disabled={busy || !canEdit || !state.capability_ready} value={chosen} onChange={e => { setSelected(e.target.value); setConfirmed(false); nonce.current = crypto.randomUUID() }} placeholder="请选择版本" options={offered.map(release => ({ value: release.version, label: `${release.version} · ${release.target_hardware}` }))} />
      {!offered.length && <p>{releases.length ? '还没有适合这台盒子型号的程序包。' : '还没有通过发布端登记的程序包。当前不会自动升级。'}</p>}
      <label className="confirm-line"><input type="checkbox" checked={confirmed} disabled={busy || !canEdit || !state.capability_ready || !terminal.has(state.status)} onChange={e => setConfirmed(e.target.checked)} />已核对目标盒子，理解切换应用会短暂中断采集，但不删除队列和历史。</label>
      <div className="mutation-footer"><Button variant="primary" disabled={busy || !canEdit || !confirmed || !chosen || !state.capability_ready || !terminal.has(state.status)} onClick={() => { void submit() }}>升级采集程序</Button><Button disabled={busy || !canEdit || !confirmed || !state.previous_version || !state.deployment_id || !terminal.has(state.status)} onClick={() => { void submit(true) }}>回退上一健康版本</Button></div>
      <p className="help">上一健康版本：{state.previous_version ?? '尚未建立回退记录'}。物理断电、底层固件或存储损坏仍可能需要现场恢复。</p>
    </>}
  </section>
}

import { timeZoneLabel } from './timeZoneLabel'
import {useAdminPond,usePondApi} from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useState } from 'react'
import { adminApi } from './api'
import type { Sensor } from './types'
import './asset-workspace.css'

type Calibration = {
  calibration_id: string; version_label: string; calibrated_by: string; calibrated_at: string;
  valid_from: string; due_at: string | null; quality_status: string; calibration_purpose: string;
  revoked_at: string | null; parameters: Record<string, unknown>; source_type?: string;
}
type Parameter = { key: string; type: 'number' | 'string' | 'boolean'; value: string }
const quality: Record<string, string> = { VERIFIED: '已验证', UNVERIFIED: '未验证', REJECTED: '已拒绝' }
const purposes: Record<string, string> = { SENSOR_MEASUREMENT: '传感器测量标定', FEEDER_DURATION_TO_KG: '投喂设备时长与重量标定' }
const sources: Record<string, string> = { LAB: '实验室', MANUAL: '人工登记', LEGACY_IMPORT: '历史导入', TEST_GENERATOR: '测试生成数据' }
const dateText = (value: string | null) => {
  if (!value) return '未记录'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '时间待核验' : date.toLocaleString('zh-CN')
}
const displayValue = (value: unknown) => typeof value === 'boolean' ? value ? '是' : '否' : ['string', 'number'].includes(typeof value) ? String(value) : '复合参数，请由技术人员核对原始记录'
export function CalibrationWorkspace(props: { sensor: Sensor; roles: string[]; onRefresh: () => void }) {
  const pond=useAdminPond();if(adminApi.mode==='api'&&!pond?.unit)return <p>请先选择塘口</p>;return <CalibrationContent key={(pond?.scopeKey??'')+props.sensor.code} {...props} />
}
function CalibrationContent({ sensor, roles, onRefresh }: { sensor: Sensor; roles: string[]; onRefresh: () => void }) {
  const pondApi=usePondApi()
  const [history, setHistory] = useState<Calibration[]>([])
  const [historyError, setHistoryError] = useState('')
  const [loading, setLoading] = useState(false)
  const [reload, setReload] = useState(0)
  const [versionLabel] = useState(() => `draft-${crypto.randomUUID()}`)
  const [operator, setOperator] = useState('')
  const [calibratedAt, setCalibratedAt] = useState('')
  const [validFrom, setValidFrom] = useState('')
  const [dueAt, setDueAt] = useState('')
  const [purpose, setPurpose] = useState('SENSOR_MEASUREMENT')
  const [status, setStatus] = useState('UNVERIFIED')
  const [parameters, setParameters] = useState<Parameter[]>([{ key: '', type: 'number', value: '' }])
  const [error, setError] = useState('')
  const [checked, setChecked] = useState(false)
  const permission = usePermissionCheck()
  const canPrepare = pondApi.context?.canWrite===true && permission(`/sensors/${sensor.code}/calibrations`, 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(r)))
  useEffect(() => {
    let active = true
    setHistory([]); setHistoryError('')
    if (adminApi.mode !== 'api') { setHistoryError('当前不是实际管理接口模式，不能读取真实标定档案。'); return }
    setLoading(true)
    pondApi.read<Calibration[]>(`/sensors/${encodeURIComponent(sensor.code)}/calibrations?limit=50`).then(rows => {
      if (!active) return
      if (!Array.isArray(rows)) throw new Error('invalid history')
      setHistory(rows)
    }).catch(e => {
      if (!active) return
      const code = e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
      if (/AUTH_SESSION|AUTH_REQUIRED/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); setHistoryError('登录已失效，请重新登录。') }
      else setHistoryError('暂时无法读取标定历史，请核对权限或刷新。不能将读取失败视作没有记录。')
    }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [sensor.code, reload])
  const updateParameter = (index: number, patch: Partial<Parameter>) => { setChecked(false); setParameters(rows => rows.map((row, i) => i === index ? { ...row, ...patch } : row)) }
  const validate = (event: React.FormEvent) => {
    event.preventDefault(); setError(''); setChecked(false)
    if (!operator.trim() || !calibratedAt || !validFrom) { setError('请填写实际标定人员、标定时间与生效时间。'); return }
    const calibrated = new Date(calibratedAt).getTime(), start = new Date(validFrom).getTime(), end = dueAt ? new Date(dueAt).getTime() : undefined
    if (!Number.isFinite(calibrated) || !Number.isFinite(start) || start < calibrated || (end !== undefined && (!Number.isFinite(end) || end <= start))) { setError('生效时间不能早于标定时间，到期时间必须晚于生效时间。'); return }
    const keys = new Set<string>()
    for (const row of parameters) {
      const key = row.key.trim(), value = row.value.trim()
      if (!key || !value) { setError('每个参数都需要填写名称和实际值；无须的行请删除。'); return }
      if (keys.has(key) || ['__proto__', 'constructor', 'prototype'].includes(key)) { setError('参数名称重复或不可用，请核对。'); return }
      if (row.type === 'number' && !Number.isFinite(Number(value))) { setError('数值参数必须是有限数值。'); return }
      if (row.type === 'boolean' && !['true', 'false'].includes(value)) { setError('请选择是或否。'); return }
      keys.add(key)
    }
    setChecked(true)
  }
  return <section className="asset-workspace">
    <h2>{sensor.metric}标定资料</h2><p>{sensor.code}。标定用于记录实际测量校准，不代表设备已联网。</p>
    <h3>已登记的标定历史</h3>
    <p>只展示本次读取的最多 50 条记录，不代表完整历史总数。时间按电脑时区显示。</p>
    <button className="secondary" disabled={loading} onClick={() => { setReload(n => n + 1); onRefresh() }}>刷新标定历史</button>
    {loading && <p role="status">正在读取历史…</p>}{historyError && <p role="alert">{historyError}</p>}
    {!loading && !historyError && !history.length && <p>当前未读取到标定记录。</p>}
    <div className="table-frame"><table><thead><tr><th>版本</th><th>实际标定人员</th><th>标定时间</th><th>有效期</th><th>用途与质量</th><th>原始参数</th></tr></thead><tbody>{history.map(row => <tr key={row.calibration_id}><td>{row.version_label}</td><td>{row.calibrated_by}</td><td>{dateText(row.calibrated_at)}</td><td>{dateText(row.valid_from)} 至 {dateText(row.due_at)}</td><td>{purposes[row.calibration_purpose] ?? '用途待核验'}；{quality[row.quality_status] ?? '质量待核验'}{row.revoked_at ? '（已撤销）' : ''}<p>来源：{sources[row.source_type ?? ''] ?? '未记录'}</p></td><td>{Object.entries(row.parameters ?? {}).map(([key, value]) => <p key={key}>{key}：{displayValue(value)}</p>)}</td></tr>)}</tbody></table></div>
    <h3>准备新标定资料</h3>
    <p className="boundary-note">尚缺可信证据归档与关联能力，暂不能正式提交标定。已有记录的“已验证”不证明新材料有效；本地文件摘要也不等于上传或存证。</p>
    {!canPrepare ? <p>仅平台管理员、组织管理员可准备新标定资料。</p> : <form onSubmit={validate} onChange={() => setChecked(false)}>
      <p>草稿仅保存在当前页面内存，关闭或切换传感器后会丢失；没有写入数据库。</p>
      <p>资料草稿标识：{versionLabel}（不代表完成标定）</p>
      <div className="mutation-grid"><label>实际标定人员<input required maxLength={256} value={operator} onChange={e => setOperator(e.target.value)} /></label><label>标定用途<select value={purpose} onChange={e => setPurpose(e.target.value)}>{Object.entries(purposes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label>实际标定时间<input required type="datetime-local" value={calibratedAt} onChange={e => setCalibratedAt(e.target.value)} /></label><label>生效时间<input required type="datetime-local" value={validFrom} onChange={e => setValidFrom(e.target.value)} /></label><label>到期时间（选填）<input type="datetime-local" value={dueAt} onChange={e => setDueAt(e.target.value)} /></label><label>材料质量状态<select value={status} onChange={e => setStatus(e.target.value)}><option value="UNVERIFIED">未验证</option><option value="REJECTED">已拒绝</option></select></label></div>
      <p>使用电脑时区：{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}。不预填当前登录人或当前时间作为实际标定事实。</p>
      <h4>实际标定参数</h4><p>按厂家或实验室实际资料填写名称、类型和值；系统不预设换算规则，不会自动应用这些草稿参数。</p>
      {parameters.map((row, i) => <div className="mutation-grid" key={i}><label>参数名称 {i + 1}<input maxLength={128} value={row.key} onChange={e => updateParameter(i, { key: e.target.value })} /></label><label>参数类型 {i + 1}<select value={row.type} onChange={e => updateParameter(i, { type: e.target.value as Parameter['type'], value: '' })}><option value="number">数值</option><option value="string">文本</option><option value="boolean">是或否</option></select></label><label>参数值 {i + 1}{row.type === 'boolean' ? <select value={row.value} onChange={e => updateParameter(i, { value: e.target.value })}><option value="">请选择</option><option value="true">是</option><option value="false">否</option></select> : <input maxLength={512} value={row.value} onChange={e => updateParameter(i, { value: e.target.value })} />}</label><button className="secondary" type="button" onClick={() => { setChecked(false); setParameters(rows => rows.filter((_, n) => n !== i)) }}>删除参数 {i + 1}</button></div>)}
      <button className="secondary" type="button" disabled={parameters.length >= 30} onClick={() => { setChecked(false); setParameters(rows => [...rows, { key: '', type: 'number', value: '' }]) }}>添加参数</button>
      {error && <p role="alert">{error}</p>}{checked && <p role="status">资料格式核对通过，仅当前页面草稿；尚未验证材料真实性、归档或提交审批。</p>}
      <div className="drawer-actions"><button className="secondary" type="submit">核对资料格式</button><button className="primary" type="button" disabled title="须先完成可信证据归档与关联">正式提交（证据服务待接入）</button></div>
    </form>}
  </section>
}

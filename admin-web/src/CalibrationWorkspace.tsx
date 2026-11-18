import Identifier from './Identifier'
import { timeZoneLabel } from './timeZoneLabel'
import {useAdminPond,usePondApi} from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import { adminPageHref } from './AdminSidebar'
import { fileBase64 } from './SensorDocumentUploader'
import type { Sensor } from './types'
import './asset-workspace.css'

type Calibration = {
  calibration_id: string; version_label: string; calibrated_by: string; calibrated_at: string;
  valid_from: string; due_at: string | null; quality_status: string; calibration_purpose: string;
  revoked_at: string | null; parameters: Record<string, unknown>; source_type?: string;
}
type Target = { channel_instance_id: string; channel_id: string; point_name?: string }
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
  const [targets, setTargets] = useState<Target[]>([])
  const [targetError, setTargetError] = useState(false)
  const [channel, setChannel] = useState('')
  const [original, setOriginal] = useState<File | null>(null)
  const [source, setSource] = useState('MANUAL')
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState(false)
  const lock = useRef(false)
  const retry = useRef<{ signature: string; key: string } | null>(null)
  const path = `/sensors/${encodeURIComponent(sensor.code)}`
  const bound = targets.length > 0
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
  useEffect(() => {
    if (adminApi.mode !== 'api' || !canPrepare) return
    let active = true
    setTargetError(false)
    void pondApi.read<Target[]>(path + '/calibration-targets').then(rows => {
      if (!active) return
      const usable = Array.isArray(rows) ? rows.filter(row => row.channel_instance_id && row.channel_id) : []
      setTargets(usable)
      setChannel(usable.length === 1 ? usable[0].channel_instance_id : '')
    }).catch(() => { if (active) { setTargets([]); setTargetError(true) } })
    return () => { active = false }
  }, [path, canPrepare, reload])
  const updateParameter = (index: number, patch: Partial<Parameter>) => { setChecked(false); setParameters(rows => rows.map((row, i) => i === index ? { ...row, ...patch } : row)) }
  const validate = async (event: React.FormEvent) => {
    event.preventDefault(); if (lock.current || created) return
    setError(''); setChecked(false)
    if (!operator.trim() || !calibratedAt || !validFrom) { setError('请填写实际标定人员、标定时间与生效时间。'); return }
    const calibrated = new Date(calibratedAt).getTime(), start = new Date(validFrom).getTime(), end = dueAt ? new Date(dueAt).getTime() : undefined
    if (!Number.isFinite(calibrated) || !Number.isFinite(start) || start < calibrated || (end !== undefined && (!Number.isFinite(end) || end <= start))) { setError('生效时间不能早于标定时间，到期时间必须晚于生效时间。'); return }
    const keys = new Set<string>()
    for (const row of parameters) {
      const key = row.key.trim(), value = row.value.trim()
      if (!key || !value) { setError('每个参数都需要填写名称和实际值；无须的行请删除。'); return }
      if (keys.has(key) || ['__proto__', 'constructor', 'prototype', 'v2_binding', 'calibration_archive'].includes(key)) { setError('参数名称重复或不可用，请核对。'); return }
      if (row.type === 'number' && !Number.isFinite(Number(value))) { setError('数值参数必须是有限数值。'); return }
      if (row.type === 'boolean' && !['true', 'false'].includes(value)) { setError('请选择是或否。'); return }
      keys.add(key)
    }
    if (!bound) { setChecked(true); return }
    if (!channel || !original || !end || end <= Date.now() || calibrated > Date.now()) {
      setError('请选择通道和标定原件，并核对实际标定时间与到期时间。'); return
    }
    if (original.size < 1 || original.size > 8 * 1024 * 1024) { setError('标定图片须小于或等于 8 兆字节。'); return }
    lock.current = true
    setBusy(true)
    try {
      const body = {
        version_label: versionLabel, calibrated_by: operator.trim(), calibrated_at: new Date(calibrated).toISOString(),
        valid_from: new Date(start).toISOString(), due_at: new Date(end).toISOString(), source_type: source,
        channel_instance_id: channel,
        parameters: Object.fromEntries(parameters.map(row => [row.key.trim(), row.type === 'number' ? Number(row.value) : row.type === 'boolean' ? row.value === 'true' : row.value.trim()])),
        evidence_file: { filename: original.name, content_base64: await fileBase64(original) },
      }
      const signature = JSON.stringify(body)
      if (retry.current?.signature !== signature) retry.current = { signature, key: crypto.randomUUID() }
      const result = await pondApi.mutate<{ request_id: string }>(path + '/calibrations', 'POST', body, { idempotencyKey: retry.current.key })
      if (!result?.request_id) throw new Error('INVALID_CALIBRATION_RECEIPT')
      setCreated(true)
    } catch (reason) {
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
      setError({
        CALIBRATION_BINDING_CHANGED: '通道位置或绑定已变化，请刷新后核对。',
        CALIBRATION_SENSOR_STATE_CHANGED: '传感器当前状态不能登记标定，请先核对设备状态。',
        CHANGE_REQUEST_CHECKER_REQUIRED: '找不到另一位有权限的审核人。',
        CALIBRATION_EVIDENCE_INVALID: '请核对 PNG 或 JPG 原件。',
      }[code] || '暂时无法确认标定草稿已保存。可使用相同内容继续保存。')
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  return <section className="asset-workspace">
    <h2>{sensor.metric}标定资料</h2><span className="asset-code"><Identifier value={String(sensor.code??'—')}/></span>
    {history.length === 50 && <p>显示最近读取的 50 条标定记录。</p>}
    <button className="secondary" disabled={loading} onClick={() => { setReload(n => n + 1); onRefresh() }}>刷新标定历史</button>
    {loading && <p role="status">正在读取历史…</p>}{historyError && <p role="alert">{historyError}</p>}
    {!loading && !historyError && !history.length && <p>当前未读取到标定记录。</p>}
    <div className="table-frame"><table><thead><tr><th>版本</th><th>实际标定人员</th><th>标定时间</th><th>有效期</th><th>用途与质量</th><th>原始参数</th></tr></thead><tbody>{history.map(row => <tr key={row.calibration_id}><td>{row.version_label}</td><td>{row.calibrated_by}</td><td>{dateText(row.calibrated_at)}</td><td>{dateText(row.valid_from)} 至 {dateText(row.due_at)}</td><td>{purposes[row.calibration_purpose] ?? '用途待核验'}；{quality[row.quality_status] ?? '质量待核验'}{row.revoked_at ? '（已撤销）' : ''}<p>来源：{sources[row.source_type ?? ''] ?? '未记录'}</p></td><td>{Object.entries(row.parameters ?? {}).filter(([key]) => !['v2_binding', 'calibration_archive'].includes(key)).map(([key, value]) => <p key={key}>{key}：{displayValue(value)}</p>)}</td></tr>)}</tbody></table></div>
    {canPrepare && !bound && <p className="boundary-note">{targetError ? '实装通道读取失败，请刷新后重试。' : '暂无可绑定的实装通道，可先核对资料。'}</p>}
    {!canPrepare ? <p>仅平台管理员、组织管理员可准备新标定资料。</p> : <form onSubmit={validate} onChange={() => setChecked(false)}><fieldset className="asset-fields" disabled={busy || created}>
      {bound && <div className="mutation-grid">
        <label>实装通道<select required value={channel} onChange={e => setChannel(e.target.value)}><option value="">请选择</option>{targets.map(target => <option key={target.channel_instance_id} value={target.channel_instance_id}>{[target.point_name, target.channel_id].filter(Boolean).join(' · ')}</option>)}</select></label>
        <label>标定来源<select value={source} onChange={e => setSource(e.target.value)}><option value="MANUAL">人工标定</option><option value="LAB">实验室</option></select></label>
        <label>标定原件<input required type="file" accept="image/png,image/jpeg" onChange={e => setOriginal(e.target.files?.[0] ?? null)} /></label>
      </div>}
      <div className="mutation-grid"><label>实际标定人员<input required maxLength={256} value={operator} onChange={e => setOperator(e.target.value)} /></label>{!bound && <label>标定用途<select value={purpose} onChange={e => setPurpose(e.target.value)}>{Object.entries(purposes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>}<label>实际标定时间<input required type="datetime-local" value={calibratedAt} onChange={e => setCalibratedAt(e.target.value)} /></label><label>生效时间<input required type="datetime-local" value={validFrom} onChange={e => setValidFrom(e.target.value)} /></label><label>{bound ? '到期时间' : '到期时间（选填）'}<input required={bound} type="datetime-local" value={dueAt} onChange={e => setDueAt(e.target.value)} /></label>{!bound && <label>材料质量状态<select value={status} onChange={e => setStatus(e.target.value)}><option value="UNVERIFIED">未验证</option><option value="REJECTED">已拒绝</option></select></label>}</div>
      <p>使用电脑时区：{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}。</p>
      <p>标定参数按原件填写。</p>
      {parameters.map((row, i) => <div className="mutation-grid" key={i}><label>参数名称 {i + 1}<input maxLength={128} value={row.key} onChange={e => updateParameter(i, { key: e.target.value })} /></label><label>参数类型 {i + 1}<select value={row.type} onChange={e => updateParameter(i, { type: e.target.value as Parameter['type'], value: '' })}><option value="number">数值</option><option value="string">文本</option><option value="boolean">是或否</option></select></label><label>参数值 {i + 1}{row.type === 'boolean' ? <select value={row.value} onChange={e => updateParameter(i, { value: e.target.value })}><option value="">请选择</option><option value="true">是</option><option value="false">否</option></select> : <input maxLength={512} value={row.value} onChange={e => updateParameter(i, { value: e.target.value })} />}</label><button className="secondary" type="button" onClick={() => { setChecked(false); setParameters(rows => rows.filter((_, n) => n !== i)) }}>删除参数 {i + 1}</button></div>)}
      <button className="secondary" type="button" disabled={parameters.length >= 30} onClick={() => { setChecked(false); setParameters(rows => [...rows, { key: '', type: 'number', value: '' }]) }}>添加参数</button>
      {error && <p role="alert">{error}</p>}{checked && <p role="status">资料格式核对通过，仅当前页面草稿；尚未验证材料真实性、归档或提交审批。</p>}
      <div className="drawer-actions">{bound
        ? <button className="primary" type="submit">{busy ? '正在保存…' : '保存标定草稿'}</button>
        : <button className="secondary" type="submit">核对资料格式</button>}</div>
      </fieldset>
      {created && <p role="status">标定草稿与原件已保存。 <a href={adminPageHref('approvals', pondApi.context?.station?.id)}>前往审批提交</a></p>}
    </form>}
  </section>
}

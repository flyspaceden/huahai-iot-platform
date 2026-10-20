import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import type { PondAlertRule, PondAlertSettings } from './pondAlertTypes'
import './pond-alerts.css'

const ruleKeys: Array<keyof PondAlertRule> = ['rule_id', 'metric_code', 'enabled', 'lower', 'upper', 'recovery_lower', 'recovery_upper', 'severity', 'sustain_seconds', 'recovery_seconds', 'stale_after_seconds']
const valid = (value: PondAlertSettings) => value && typeof value.unit_id === 'string' && Number.isInteger(value.version) && value.version >= 0 && Array.isArray(value.rules) && value.rules.length <= 24 && value.rules.every(rule => rule && typeof rule.rule_id === 'string' && Number.isInteger(rule.metric_code) && typeof rule.enabled === 'boolean' && ['WARNING', 'CRITICAL'].includes(rule.severity) && ['lower', 'upper', 'recovery_lower', 'recovery_upper'].every(key => { const item = rule[key as keyof PondAlertRule]; return item === null || typeof item === 'string' && item.trim() !== '' && Number.isFinite(Number(item)) }) && [rule.sustain_seconds, rule.recovery_seconds].every(item => Number.isInteger(item) && item >= 0) && Number.isInteger(rule.stale_after_seconds) && rule.stale_after_seconds >= 1) && Array.isArray(value.metric_options) && value.metric_options.every(metric => metric && Number.isInteger(metric.code) && typeof metric.label === 'string' && typeof metric.unit === 'string') && value.notification_policy && ['DISABLED', 'ALL_AUTHORIZED', 'RESPONSIBLE_AND_DESIGNATED'].includes(value.notification_policy.mode) && Array.isArray(value.notification_policy.recipient_user_ids) && value.notification_policy.recipient_user_ids.every(id => typeof id === 'string') && (value.notification_policy.repeat_seconds === null || Number.isInteger(value.notification_policy.repeat_seconds) && value.notification_policy.repeat_seconds >= 60) && value.channels && typeof value.channels.screen === 'string' && typeof value.channels.miniapp === 'string'
function matchingReceipt(result: PondAlertSettings, body: Record<string, unknown>) {
  const submittedRules = body.rules as PondAlertRule[], policy = body.notification_policy as PondAlertSettings['notification_policy']
  return result.version === Number(body.expected_version) + 1 && result.rules.length === submittedRules.length && result.rules.every((rule, index) => ruleKeys.every(key => rule[key] === submittedRules[index][key])) && result.notification_policy.mode === policy.mode && result.notification_policy.repeat_seconds === policy.repeat_seconds && result.notification_policy.recipient_user_ids.length === policy.recipient_user_ids.length && result.notification_policy.recipient_user_ids.every((id, index) => id === policy.recipient_user_ids[index])
}
const channelName = (value: string) => ({ AVAILABLE: '可用', CONFIGURATION_REQUIRED: '待配置微信通知', DISABLED: '未启用', UNAVAILABLE: '暂不可用' } as Record<string, string>)[value] ?? '状态待核对'
const initialRule = (metric: number): PondAlertRule => ({ rule_id: crypto.randomUUID(), metric_code: metric, enabled: true, lower: null, upper: null, recovery_lower: null, recovery_upper: null, severity: 'WARNING', sustain_seconds: 0, recovery_seconds: 0, stale_after_seconds: 0 })
export default function PondAlertRules({ client, company, units, canConfigure }: { client: FarmClient; company: string; units: FarmResource[]; canConfigure: boolean }) {
  const [unitId, setUnitId] = useState(''), [refresh, setRefresh] = useState(0), [settings, setSettings] = useState<PondAlertSettings | null>(null), [rules, setRules] = useState<PondAlertRule[]>([])
  const [notification, setNotification] = useState(false), [repeat, setRepeat] = useState(''), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [blocked, setBlocked] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const sequence = useRef(0), command = useRef(crypto.randomUUID()), pending = useRef<Record<string, unknown> | null>(null), lock = useRef(false)
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); setSettings(null); setRules([]); setError(''); setNotice(''); setLoading(Boolean(unitId)); setUncertain(false); setConflict(false); setBlocked(false); setBusy(false); lock.current = false; pending.current = null; command.current = crypto.randomUUID()
    if (unitId) void client.request<PondAlertSettings>(client.organizationPath(company, '/units/' + encodeURIComponent(unitId) + '/alert-rules'), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      if (!valid(value) || value.unit_id !== unitId) throw new Error('规则设置未完整读取')
      setSettings(value); setRules(value.rules); setNotification(value.notification_policy.mode === 'ALL_AUTHORIZED'); setRepeat(value.notification_policy.repeat_seconds ? String(value.notification_policy.repeat_seconds / 60) : '')
    }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, company, unitId, refresh, canConfigure])
  function invalidateAuthorization() { sequence.current += 1; setSettings(null); setRules([]); setNotice(''); setLoading(false); setBusy(false); setUncertain(false); setConflict(false); setBlocked(true); pending.current = null; lock.current = false; command.current = crypto.randomUUID() }
  useEffect(() => {
    const clear = () => { invalidateAuthorization(); setError('访问权限已变化，请刷新工作台') }
    for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.addEventListener(name, clear)
    return () => { for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.removeEventListener(name, clear) }
  }, [])
  function edit(next: PondAlertRule[]) { setRules(next); setError(''); setNotice(''); pending.current = null; command.current = crypto.randomUUID() }
  function update(id: string, patch: Partial<PondAlertRule>) { edit(rules.map(rule => rule.rule_id === id ? { ...rule, ...patch } : rule)) }
  async function save(event: FormEvent) {
    event.preventDefault(); if (!settings || !canConfigure || conflict || blocked || lock.current) return
    const ticket = sequence.current; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      for (const rule of rules) {
        if (rule.lower === null && rule.upper === null) throw new Error('每条规则请至少填写一个异常下限或上限')
        for (const key of ['lower', 'upper', 'recovery_lower', 'recovery_upper'] as const) if (rule[key] !== null && (rule[key]!.trim() === '' || !Number.isFinite(Number(rule[key])))) throw new Error('阈值请填写有效数字')
        if (rule.lower !== null && rule.upper !== null && Number(rule.lower) >= Number(rule.upper)) throw new Error('异常下限必须小于上限')
        if (!Number.isInteger(rule.sustain_seconds) || rule.sustain_seconds < 0 || rule.sustain_seconds > 86400 || !Number.isInteger(rule.recovery_seconds) || rule.recovery_seconds < 0 || rule.recovery_seconds > 86400 || !Number.isInteger(rule.stale_after_seconds) || rule.stale_after_seconds < 1 || rule.stale_after_seconds > 604800) throw new Error('持续与恢复时间填写0至86400秒，数据中断时间填写1至604800秒')
        if (rule.recovery_lower !== null && (rule.lower === null || Number(rule.recovery_lower) < Number(rule.lower))) throw new Error('恢复下限不得小于异常下限，并须先设置异常下限')
        if (rule.recovery_upper !== null && (rule.upper === null || Number(rule.recovery_upper) > Number(rule.upper))) throw new Error('恢复上限不得大于异常上限，并须先设置异常上限')
        if (rule.lower !== null && rule.upper !== null && Number(rule.recovery_lower ?? rule.lower) > Number(rule.recovery_upper ?? rule.upper)) throw new Error('恢复下限不得大于恢复上限')
      }
      if (new Set(rules.map(rule => rule.metric_code)).size > 12) throw new Error('每塘最多设置12种指标')
      if (repeat !== '' && (!Number.isFinite(Number(repeat)) || Number(repeat) < 1 || Number(repeat) > 10080 || !Number.isInteger(Number(repeat) * 60))) throw new Error('重复提醒间隔请填写1至10080分钟，或留空')
      const body = pending.current ?? { client_command_id: command.current, expected_version: settings.version, rules, notification_policy: { mode: notification ? 'ALL_AUTHORIZED' : 'DISABLED', recipient_user_ids: [], repeat_seconds: repeat === '' ? null : Number(repeat) * 60 } }
      pending.current = body
      const result = await client.request<PondAlertSettings>(client.organizationPath(company, '/units/' + encodeURIComponent(unitId) + '/alert-rules'), 'PUT', body)
      if (ticket !== sequence.current) return
      if (!valid(result) || result.unit_id !== unitId || !matchingReceipt(result, body)) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，请用原操作重试')
      setSettings(result); setRules(result.rules); setUncertain(false); pending.current = null; command.current = crypto.randomUUID(); setNotice('本塘预警规则已保存')
    } catch (reason) {
      if (ticket === sequence.current) { const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0; if ([401, 403].includes(status) || /AUTH|FORBIDDEN|SCOPE/.test(code)) { invalidateAuthorization(); setError(farmError(reason)); return } setError(farmError(reason)); setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(code === 'VERSION_CONFLICT') }
    } finally { if (ticket === sequence.current) { lock.current = false; setBusy(false) } }
  }
  const disabled = !canConfigure || busy || uncertain || conflict || blocked
  return <section className="pond-alert-center" aria-label="塘口预警规则"><div className="pond-alert-toolbar"><h2>塘口预警规则</h2><button type="button" disabled={busy || uncertain || blocked || loading || !unitId} onClick={() => setRefresh(value => value + 1)}>重新读取规则</button></div>
    <label className="pond-alert-unit">选择塘口<select aria-label="规则塘口" value={unitId} disabled={busy || uncertain || blocked} onChange={event => setUnitId(event.target.value)}><option value="">请选择授权塘口</option>{units.map(unit => <option key={String(unit.unit_id)} value={String(unit.unit_id)}>{String(unit.name)}</option>)}</select></label>
    {loading && <p role="status">正在读取规则…</p>}{!unitId && <p>选择塘口后设置指标阈值和提醒。</p>}
    {settings && <form onSubmit={event => { void save(event) }}><fieldset disabled={disabled} className="pond-rule-fieldset"><legend>指标与时间</legend>{!rules.length && <p>尚未设置指标规则，不预设养殖阈值。</p>}{rules.map((rule, index) => <section className="pond-rule" key={rule.rule_id} aria-label={'第' + (index + 1) + '条规则'}><div className="pond-rule-heading"><strong>规则 {index + 1}</strong><label className="pond-rule-enabled"><input type="checkbox" checked={rule.enabled} onChange={event => update(rule.rule_id, { enabled: event.target.checked })} />启用</label><button type="button" onClick={() => edit(rules.filter(item => item.rule_id !== rule.rule_id))}>移除规则</button></div><div className="pond-rule-grid"><label>监测指标<select aria-label={'规则' + (index + 1) + '指标'} value={rule.metric_code} onChange={event => update(rule.rule_id, { metric_code: Number(event.target.value) })}>{settings.metric_options.map(metric => <option key={metric.code} value={metric.code}>{metric.label}{metric.unit ? '（' + metric.unit + '）' : ''}</option>)}</select></label><label>预警等级<select aria-label={'规则' + (index + 1) + '等级'} value={rule.severity} onChange={event => update(rule.rule_id, { severity: event.target.value as PondAlertRule['severity'] })}><option value="WARNING">预警</option><option value="CRITICAL">紧急</option></select></label>{([['lower', '异常下限'], ['upper', '异常上限'], ['recovery_lower', '恢复下限'], ['recovery_upper', '恢复上限']] as const).map(([key, label]) => <label key={key}>{label}<input type="number" step="any" aria-label={'规则' + (index + 1) + label} value={rule[key] ?? ''} placeholder="未设置" onChange={event => update(rule.rule_id, { [key]: event.target.value === '' ? null : event.target.value })} /></label>)}{([['sustain_seconds', '异常持续（秒）'], ['recovery_seconds', '恢复持续（秒）'], ['stale_after_seconds', '数据中断（秒）']] as const).map(([key, label]) => <label key={key}>{label}<input type="number" step="1" min={key === 'stale_after_seconds' ? 1 : 0} required aria-label={'规则' + (index + 1) + label} value={rule[key] || (key === 'stale_after_seconds' ? '' : 0)} onChange={event => update(rule.rule_id, { [key]: Number(event.target.value) })} /></label>)}</div></section>)}<button type="button" disabled={!settings.metric_options.length || rules.length >= 24} onClick={() => edit([...rules, initialRule(settings.metric_options[0].code)])}>添加指标规则</button></fieldset>
      <fieldset disabled={disabled} className="pond-rule-fieldset"><legend>小程序通知</legend><label className="pond-rule-enabled"><input type="checkbox" checked={notification} onChange={event => { setNotification(event.target.checked); pending.current = null; command.current = crypto.randomUUID() }} />通知所有有权查看本塘预警的人</label><label className="pond-alert-unit">持续异常重复提醒（分钟）<input type="number" step="any" min="0" value={repeat} placeholder="留空则不重复提醒" onChange={event => { setRepeat(event.target.value); pending.current = null; command.current = crypto.randomUUID() }} /></label><p>大屏：{channelName(settings.channels.screen)}；小程序：{channelName(settings.channels.miniapp)}</p></fieldset>
      {canConfigure ? <button type="submit" className="primary" disabled={busy || conflict}>{busy ? '正在保存…' : uncertain ? '用原操作重试规则保存' : '保存本塘预警规则'}</button> : <p>当前账号只能查看规则。</p>}
    </form>}{uncertain && <p role="status">保存结果尚未确认，请用原操作重试。</p>}{conflict && <p role="status">规则已被他人修改，请重新读取后核对。</p>}{notice && <p role="status">{notice}</p>}{error && <p role="alert" className="pond-alert-error">{error}</p>}
  </section>
}

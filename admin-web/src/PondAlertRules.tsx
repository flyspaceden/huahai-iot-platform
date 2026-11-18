import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import type { PondAlertRule, PondAlertSettings } from './pondAlertTypes'
import { ProtectionRangeTable } from './SpeciesAlertStandards'
import { compareAlertBounds, validAlertBound, validProtectionSummary } from './speciesAlertTypes'
import { announceSpeciesAlertChange, matchingSpeciesAlertChange, speciesAlertChanged } from './speciesAlertEvents'
import './pond-alerts.css'

const ruleKeys: Array<keyof PondAlertRule> = ['rule_id', 'metric_code', 'enabled', 'lower', 'upper', 'recovery_lower', 'recovery_upper', 'severity', 'sustain_seconds', 'recovery_seconds', 'stale_after_seconds']
const editableRules = (value: PondAlertSettings) => value.base_rules ?? value.rules
const valid = (value: PondAlertSettings) => value && typeof value.unit_id === 'string' && Number.isInteger(value.version) && value.version >= 0 && Array.isArray(value.rules) && value.rules.length <= 48 && value.rules.every(rule => rule && typeof rule.rule_id === 'string' && Number.isInteger(rule.metric_code) && typeof rule.enabled === 'boolean' && ['WARNING', 'CRITICAL'].includes(rule.severity) && ['lower', 'upper', 'recovery_lower', 'recovery_upper'].every(key => { const item = rule[key as keyof PondAlertRule]; return item === null || typeof item === 'string' && item.trim() !== '' && Number.isFinite(Number(item)) }) && [rule.sustain_seconds, rule.recovery_seconds].every(item => Number.isInteger(item) && item >= 0) && Number.isInteger(rule.stale_after_seconds) && rule.stale_after_seconds >= 1) && Array.isArray(value.metric_options) && value.metric_options.every(metric => metric && Number.isInteger(metric.code) && typeof metric.label === 'string' && typeof metric.unit === 'string') && value.notification_policy && ['DISABLED', 'ALL_AUTHORIZED', 'RESPONSIBLE_AND_DESIGNATED'].includes(value.notification_policy.mode) && Array.isArray(value.notification_policy.recipient_user_ids) && value.notification_policy.recipient_user_ids.every(id => typeof id === 'string') && (value.notification_policy.repeat_seconds === null || Number.isInteger(value.notification_policy.repeat_seconds) && value.notification_policy.repeat_seconds >= 60) && value.channels && typeof value.channels.screen === 'string' && typeof value.channels.miniapp === 'string'
const completeSettings = (value: PondAlertSettings) => valid(value) && (value.base_rules === undefined || Array.isArray(value.base_rules) && value.base_rules.length <= 24 && valid({ ...value, rules: value.base_rules })) && (value.protection_summary === undefined || validProtectionSummary(value.protection_summary))
const sameBound = (left: string | null, right: string | null | undefined) => left === null || right == null ? left === right : compareAlertBounds(left, right) === 0
function matchingReceipt(result: PondAlertSettings, body: Record<string, unknown>) {
  const submittedRules = body.rules as PondAlertRule[], policy = body.notification_policy as PondAlertSettings['notification_policy']
  const stored = editableRules(result)
  return result.version === Number(body.expected_version) + 1 && stored.length === submittedRules.length && stored.every((rule, index) => ruleKeys.every(key => ['lower', 'upper', 'recovery_lower', 'recovery_upper'].includes(key) && rule[key] !== null && submittedRules[index][key] !== null ? compareAlertBounds(String(rule[key]), String(submittedRules[index][key])) === 0 : rule[key] === submittedRules[index][key])) && result.notification_policy.mode === policy.mode && result.notification_policy.repeat_seconds === policy.repeat_seconds && result.notification_policy.recipient_user_ids.length === policy.recipient_user_ids.length && result.notification_policy.recipient_user_ids.every((id, index) => id === policy.recipient_user_ids[index])
}
const channelName = (value: string) => ({ AVAILABLE: '可用', CONFIGURATION_REQUIRED: '待配置微信通知', DISABLED: '未启用', UNAVAILABLE: '暂不可用' } as Record<string, string>)[value] ?? '状态待核对'
const initialRule = (metric: number): PondAlertRule => ({ rule_id: crypto.randomUUID(), metric_code: metric, enabled: true, lower: null, upper: null, recovery_lower: null, recovery_upper: null, severity: 'WARNING', sustain_seconds: 0, recovery_seconds: 0, stale_after_seconds: 0 })
function CurrentExecutionRules({ settings }: { settings: PondAlertSettings }) {
  return <div className="species-range-scroll"><table className="species-range-table"><caption>当前执行界限</caption><thead><tr><th>指标</th><th>触发条件</th><th>预警等级</th><th>执行状态</th><th>异常持续</th></tr></thead><tbody>{settings.rules.map(rule => { const metric = settings.metric_options.find(item => item.code === rule.metric_code); return <tr key={rule.rule_id}><th scope="row">{metric?.label ?? '指标待核对'}{metric?.unit && `（${metric.unit}）`}</th><td>{[rule.lower !== null ? '低于 ' + rule.lower : '', rule.upper !== null ? '高于 ' + rule.upper : ''].filter(Boolean).join(' 或 ') || '无执行界限'}</td><td>{rule.severity === 'CRITICAL' ? '紧急' : '预警'}</td><td>{rule.enabled ? '已启用' : '未启用'}</td><td>{rule.sustain_seconds}秒</td></tr> })}</tbody></table>{!settings.rules.length && <p className="species-standard-warning">尚无执行规则，不能据此判断已启用预警。</p>}</div>
}
export default function PondAlertRules({ client, company, units, canConfigure }: { client: FarmClient; company: string; units: FarmResource[]; canConfigure: boolean }) {
  const [unitId, setUnitId] = useState(''), [refresh, setRefresh] = useState(0), [settings, setSettings] = useState<PondAlertSettings | null>(null), [rules, setRules] = useState<PondAlertRule[]>([])
  const [notification, setNotification] = useState(false), [repeat, setRepeat] = useState(''), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [blocked, setBlocked] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [stale, setStale] = useState(false)
  const sequence = useRef(0), command = useRef(crypto.randomUUID()), pending = useRef<Record<string, unknown> | null>(null), lock = useRef(false), dirty = useRef(false), staleRef = useRef(false), blockedRef = useRef(false), source = useRef(crypto.randomUUID())
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); setSettings(null); setRules([]); setError(''); setNotice(''); setLoading(Boolean(unitId)); setUncertain(false); setConflict(false); setBlocked(false); blockedRef.current = false; setBusy(false); setStale(false); staleRef.current = false; dirty.current = false; lock.current = false; pending.current = null; command.current = crypto.randomUUID()
    if (unitId) void client.request<PondAlertSettings>(client.organizationPath(company, '/units/' + encodeURIComponent(unitId) + '/alert-rules'), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      if (!completeSettings(value) || value.unit_id !== unitId) throw new Error('规则设置未完整读取')
      setSettings(value); setRules(editableRules(value)); setNotification(value.notification_policy.mode === 'ALL_AUTHORIZED'); setRepeat(value.notification_policy.repeat_seconds ? String(value.notification_policy.repeat_seconds / 60) : '')
    }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) { if ([401, 403].includes(Number(reason?.status))) invalidateAuthorization(); setError(farmError(reason)) } }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, company, unitId, refresh, canConfigure])
  useEffect(() => {
    const changed = (event: Event) => {
      if (blockedRef.current || !unitId || !matchingSpeciesAlertChange(event, company, source.current, unitId)) return
      if (dirty.current || lock.current || pending.current) { staleRef.current = true; setStale(true); setNotice('') }
      else { setSettings(null); setRefresh(value => value + 1) }
    }
    window.addEventListener(speciesAlertChanged, changed)
    return () => window.removeEventListener(speciesAlertChanged, changed)
  }, [company, unitId])
  function invalidateAuthorization() { sequence.current += 1; blockedRef.current = true; setSettings(null); setRules([]); setNotice(''); setLoading(false); setBusy(false); setUncertain(false); setConflict(false); setStale(false); staleRef.current = false; dirty.current = false; setBlocked(true); pending.current = null; lock.current = false; command.current = crypto.randomUUID() }
  useEffect(() => {
    const clear = () => { invalidateAuthorization(); setError('访问权限已变化，请刷新工作台') }
    for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.addEventListener(name, clear)
    return () => { for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.removeEventListener(name, clear) }
  }, [])
  function markEdited() { dirty.current = true; setError(''); setNotice(''); pending.current = null; command.current = crypto.randomUUID() }
  function edit(next: PondAlertRule[]) { setRules(next); markEdited() }
  function update(id: string, patch: Partial<PondAlertRule>) { edit(rules.map(rule => rule.rule_id === id ? { ...rule, ...patch } : rule)) }
  async function save(event: FormEvent) {
    event.preventDefault(); if (!settings || !canConfigure || conflict || blocked || lock.current || staleRef.current && !pending.current) return
    const ticket = sequence.current; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      for (const rule of rules) {
        const protection = settings.protection_summary?.effective_ranges.find(range => range.metric_code === rule.metric_code)
        const prior = editableRules(settings).find(row => row.rule_id === rule.rule_id)
        if (rule.lower === null && rule.upper === null && protection?.lower == null && protection?.upper == null) throw new Error('每条规则请至少填写一个异常下限或上限')
        for (const key of ['lower', 'upper', 'recovery_lower', 'recovery_upper'] as const) if (!validAlertBound(rule[key])) throw new Error('阈值请填写有效数字（最多18位整数、12位小数）。')
        if (rule.lower !== null && protection?.lower != null && compareAlertBounds(rule.lower, protection.lower) < 0 && !sameBound(rule.lower, prior?.lower) || rule.upper !== null && protection?.upper != null && compareAlertBounds(rule.upper, protection.upper) > 0 && !sameBound(rule.upper, prior?.upper)) throw new Error('单塘只能调严：下限不能低于鱼种要求，上限不能高于鱼种要求。')
        if (rule.lower !== null && rule.upper !== null && compareAlertBounds(rule.lower, rule.upper) >= 0) throw new Error('异常下限必须小于上限')
        if (!Number.isInteger(rule.sustain_seconds) || rule.sustain_seconds < 0 || rule.sustain_seconds > 86400 || !Number.isInteger(rule.recovery_seconds) || rule.recovery_seconds < 0 || rule.recovery_seconds > 86400 || !Number.isInteger(rule.stale_after_seconds) || rule.stale_after_seconds < 1 || rule.stale_after_seconds > 604800) throw new Error('持续与恢复时间填写0至86400秒，数据中断时间填写1至604800秒')
        const lowerValues = [rule.lower, protection?.lower].filter((value): value is string => value != null), upperValues = [rule.upper, protection?.upper].filter((value): value is string => value != null)
        const lower = lowerValues.reduce<string | null>((current, value) => current === null || compareAlertBounds(value, current) > 0 ? value : current, null), upper = upperValues.reduce<string | null>((current, value) => current === null || compareAlertBounds(value, current) < 0 ? value : current, null)
        if (rule.recovery_lower !== null && (lower === null || compareAlertBounds(rule.recovery_lower, lower) < 0) && !sameBound(rule.recovery_lower, prior?.recovery_lower)) throw new Error('恢复下限不得小于异常下限，并须先设置异常下限')
        if (rule.recovery_upper !== null && (upper === null || compareAlertBounds(rule.recovery_upper, upper) > 0) && !sameBound(rule.recovery_upper, prior?.recovery_upper)) throw new Error('恢复上限不得大于异常上限，并须先设置异常上限')
        if (lower !== null && upper !== null && compareAlertBounds(lower, upper) <= 0 && compareAlertBounds(rule.recovery_lower ?? lower, rule.recovery_upper ?? upper) > 0 && (!sameBound(rule.recovery_lower, prior?.recovery_lower) || !sameBound(rule.recovery_upper, prior?.recovery_upper))) throw new Error('恢复下限不得大于恢复上限')
      }
      if (new Set(rules.map(rule => rule.metric_code)).size > 12) throw new Error('每塘最多设置12种指标')
      if (repeat !== '' && (!Number.isFinite(Number(repeat)) || Number(repeat) < 1 || Number(repeat) > 10080 || !Number.isInteger(Number(repeat) * 60))) throw new Error('重复提醒间隔请填写1至10080分钟，或留空')
      const body = pending.current ?? { client_command_id: command.current, expected_version: settings.version, rules, notification_policy: { mode: notification ? 'ALL_AUTHORIZED' : 'DISABLED', recipient_user_ids: [], repeat_seconds: repeat === '' ? null : Number(repeat) * 60 } }
      pending.current = body
      const result = await client.request<PondAlertSettings>(client.organizationPath(company, '/units/' + encodeURIComponent(unitId) + '/alert-rules'), 'PUT', body)
      if (ticket !== sequence.current) return
      if (!completeSettings(result) || result.unit_id !== unitId || !matchingReceipt(result, body)) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，请用原操作重试')
      dirty.current = false; setUncertain(false); pending.current = null; command.current = crypto.randomUUID()
      if (staleRef.current) { setSettings(null); setRefresh(value => value + 1) } else { setSettings(result); setRules(editableRules(result)) }
      setNotice('本塘预警规则已保存'); announceSpeciesAlertChange({ company, unitId, kind: 'RULES', source: source.current })
    } catch (reason) {
      if (ticket === sequence.current) { const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0; if ([401, 403].includes(status) || /AUTH|FORBIDDEN|SCOPE/.test(code)) { invalidateAuthorization(); setError(farmError(reason)); return } setError(farmError(reason)); setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(code === 'VERSION_CONFLICT') }
    } finally { if (ticket === sequence.current) { lock.current = false; setBusy(false) } }
  }
  const disabled = !canConfigure || busy || uncertain || conflict || blocked || stale
  return <section className="pond-alert-center" aria-label="塘口预警规则"><div className="pond-alert-toolbar"><h2>塘口预警规则</h2><button type="button" disabled={busy || uncertain || blocked || loading || !unitId} onClick={() => setRefresh(value => value + 1)}>{stale ? '放弃草稿并重新读取规则' : '重新读取规则'}</button></div>
    <label className="pond-alert-unit">选择塘口<select aria-label="规则塘口" value={unitId} disabled={busy || uncertain || blocked} onChange={event => setUnitId(event.target.value)}><option value="">请选择授权塘口</option>{units.map(unit => <option key={String(unit.unit_id)} value={String(unit.unit_id)}>{String(unit.name)}</option>)}</select></label>
    {loading && <p role="status">正在读取规则…</p>}{!unitId && <p>选择塘口后设置指标阈值和提醒。</p>}
    {settings?.protection_summary && !stale && <div aria-label="鱼种保护要求">{settings.protection_summary.state !== 'COMPLETE' && <p role="status" className={settings.protection_summary.state === 'CONFLICT' ? 'species-standard-danger' : 'species-standard-warning'}>{settings.protection_summary.state === 'CONFLICT' ? '混养标准冲突' : '标准未齐'}，继续按已明确的边界预警。</p>}<ProtectionRangeTable ranges={settings.protection_summary.effective_ranges} /><p>下限可提高，上限可降低；留空沿用鱼种要求。</p></div>}
    {stale && <p role="status" className="species-standard-warning">标准已更新，请重新读取核对。你的未保存输入已保留。</p>}
    {settings && !stale && <CurrentExecutionRules settings={settings} />}
    {settings && <form onSubmit={event => { void save(event) }}><fieldset disabled={disabled} className="pond-rule-fieldset"><legend>指标与时间</legend>{!rules.length && <p>尚未设置指标规则，不预设养殖阈值。</p>}{rules.map((rule, index) => <section className="pond-rule" key={rule.rule_id} aria-label={'第' + (index + 1) + '条规则'}><div className="pond-rule-heading"><strong>规则 {index + 1}</strong><label className="pond-rule-enabled"><input type="checkbox" checked={rule.enabled} onChange={event => update(rule.rule_id, { enabled: event.target.checked })} />启用</label><button type="button" onClick={() => edit(rules.filter(item => item.rule_id !== rule.rule_id))}>移除规则</button></div><div className="pond-rule-grid"><label>监测指标<select aria-label={'规则' + (index + 1) + '指标'} value={rule.metric_code} onChange={event => update(rule.rule_id, { metric_code: Number(event.target.value) })}>{settings.metric_options.map(metric => <option key={metric.code} value={metric.code}>{metric.label}{metric.unit ? '（' + metric.unit + '）' : ''}</option>)}</select></label><label>预警等级<select aria-label={'规则' + (index + 1) + '等级'} value={rule.severity} onChange={event => update(rule.rule_id, { severity: event.target.value as PondAlertRule['severity'] })}><option value="WARNING">预警</option><option value="CRITICAL">紧急</option></select></label>{([['lower', '异常下限'], ['upper', '异常上限'], ['recovery_lower', '恢复下限'], ['recovery_upper', '恢复上限']] as const).map(([key, label]) => <label key={key}>{label}<input type="number" step="any" aria-label={'规则' + (index + 1) + label} value={rule[key] ?? ''} placeholder="未设置" onChange={event => update(rule.rule_id, { [key]: event.target.value === '' ? null : event.target.value })} /></label>)}{([['sustain_seconds', '异常持续（秒）'], ['recovery_seconds', '恢复持续（秒）'], ['stale_after_seconds', '数据中断（秒）']] as const).map(([key, label]) => <label key={key}>{label}<input type="number" step="1" min={key === 'stale_after_seconds' ? 1 : 0} required aria-label={'规则' + (index + 1) + label} value={rule[key] || (key === 'stale_after_seconds' ? '' : 0)} onChange={event => update(rule.rule_id, { [key]: Number(event.target.value) })} /></label>)}</div></section>)}<button type="button" disabled={!settings.metric_options.length || rules.length >= 24} onClick={() => edit([...rules, initialRule(settings.metric_options[0].code)])}>添加指标规则</button>{!settings.metric_options.length && <p className="alert-inline-hint">暂无可配置指标。</p>}{rules.length >= 24 && <p className="alert-inline-hint">已达到24条规则上限，请先调整已有规则。</p>}</fieldset>
      <fieldset disabled={disabled} className="pond-rule-fieldset"><legend>小程序通知</legend><label className="pond-rule-enabled"><input type="checkbox" checked={notification} onChange={event => { setNotification(event.target.checked); markEdited() }} />通知所有有权查看本塘预警的人</label><label className="pond-alert-unit">持续异常重复提醒（分钟）<input type="number" step="any" min="0" value={repeat} placeholder="留空则不重复提醒" onChange={event => { setRepeat(event.target.value); markEdited() }} /></label><p>大屏：{channelName(settings.channels.screen)}；小程序：{channelName(settings.channels.miniapp)}</p></fieldset>
      {canConfigure ? <button type="submit" className="primary" disabled={busy || conflict || blocked || stale && !uncertain}>{busy ? '正在保存…' : uncertain ? '用原操作重试规则保存' : '保存本塘预警规则'}</button> : <p>当前账号只能查看规则。</p>}
    </form>}{uncertain && <p role="status">保存结果尚未确认，请用原操作重试。</p>}{conflict && <p role="status">规则已被他人修改，请重新读取后核对。</p>}{notice && <p role="status">{notice}</p>}{error && <p role="alert" className="pond-alert-error">{error}</p>}
  </section>
}

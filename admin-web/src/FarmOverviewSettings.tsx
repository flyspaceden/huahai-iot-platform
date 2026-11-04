import { useEffect, useRef, useState } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmOverviewSettings as Settings } from './farmTypes'

function valid(settings: Settings | null | undefined): settings is Settings {
  return !!settings && Number.isInteger(settings.version) && settings.version >= 0 && Array.isArray(settings.metric_options) && settings.metric_options.every(option => !!option && Number.isInteger(option.code) && typeof option.label === 'string' && typeof option.unit === 'string') && Array.isArray(settings.metric_codes) && settings.metric_codes.length >= 1 && settings.metric_codes.length <= 12 && new Set(settings.metric_codes).size === settings.metric_codes.length && settings.metric_codes.every(code => settings.metric_options.some(option => option.code === code))
}
export default function FarmOverviewSettings({ client, company, canConfigure }: { client: FarmClient; company: string; canConfigure: boolean }) {
  const [settings, setSettings] = useState<Settings | null>(null), [selected, setSelected] = useState<number[]>([]), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [refresh, setRefresh] = useState(0)
  const sequence = useRef(0), lock = useRef(false), command = useRef(crypto.randomUUID()), submitted = useRef<Record<string, unknown> | null>(null)
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); setSettings(null); setSelected([]); setError(''); setNotice(''); setLoading(true); setBusy(false); setUncertain(false); setConflict(false); lock.current = false; submitted.current = null; command.current = crypto.randomUUID()
    client.request<Settings>(client.organizationPath(company, '/overview-settings'), 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      if (!valid(result)) throw new Error('首页指标配置未完整读取，请重试。')
      setSettings(result); setSelected(result.metric_codes)
    }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, company, refresh])
  function change(codes: number[]) { setSelected(codes); setNotice(''); setError(''); submitted.current = null; command.current = crypto.randomUUID() }
  async function save(event: React.FormEvent) {
    event.preventDefault(); if (lock.current || !settings || !canConfigure || conflict) return
    const ticket = sequence.current; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      if (!selected.length || selected.length > 12) throw new Error('请选择1至12项首页指标。')
      const body = submitted.current ?? { client_command_id: command.current, expected_version: settings.version, metric_codes: selected }
      submitted.current = body
      const result = await client.request<Settings>(client.organizationPath(company, '/overview-settings'), 'PUT', body)
      if (ticket !== sequence.current) return
      if (!valid(result) || result.version <= settings.version || JSON.stringify(result.metric_codes) !== JSON.stringify(selected)) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，请用原操作重试。')
      setSettings(result); setSelected(result.metric_codes); submitted.current = null; command.current = crypto.randomUUID(); setUncertain(false); setNotice('首页重点指标已保存。')
    } catch (reason) {
      if (ticket === sequence.current) { setError(farmError(reason)); const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(code === 'VERSION_CONFLICT') }
    } finally { if (ticket === sequence.current) { lock.current = false; setBusy(false) } }
  }
  return <section className="farm-section"><div className="farm-section-head"><h2>小程序首页重点指标</h2><button type="button" className="secondary" disabled={loading || busy || uncertain} onClick={() => setRefresh(value => value + 1)}>重新读取首页指标</button></div>{loading && <p role="status">正在读取首页指标…</p>}{settings && <form onSubmit={event => { void save(event) }}><fieldset className="farm-scope-tree" disabled={!canConfigure || busy || uncertain || conflict}><legend>选择首页指标（{selected.length}/12）</legend><div className="farm-actions">{settings.metric_options.map(option => <label className="farm-scope-choice" key={option.code}><input type="checkbox" checked={selected.includes(option.code)} disabled={!selected.includes(option.code) && selected.length >= 12} onChange={() => change(selected.includes(option.code) ? selected.filter(code => code !== option.code) : [...selected, option.code])} /><span>{option.label}{option.unit && `（${option.unit}）`}</span></label>)}</div><h3>首页展示顺序</h3><ol>{selected.map((code, index) => { const option = settings.metric_options.find(item => item.code === code)!; return <li key={code}><div className="farm-resource-row"><strong>{option.label}</strong><button type="button" className="secondary" aria-label={`上移${option.label}`} disabled={index === 0} onClick={() => { const next = [...selected]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; change(next) }}>上移</button><button type="button" className="secondary" aria-label={`下移${option.label}`} disabled={index === selected.length - 1} onClick={() => { const next = [...selected]; [next[index], next[index + 1]] = [next[index + 1], next[index]]; change(next) }}>下移</button></div></li> })}</ol></fieldset>{canConfigure ? <button type="submit" className="primary" disabled={busy || conflict}>{busy ? '正在保存…' : uncertain ? '用原操作重试指标保存' : '保存首页重点指标'}</button> : <p>当前账号只能查看首页指标设置。</p>}</form>}{uncertain && <p role="status">保存结果尚未确认，请用原操作重试。</p>}{conflict && <p role="status">配置已被他人修改，请重新读取后核对。</p>}{notice && <p role="status" className="farm-notice">{notice}</p>}{error && <p role="alert" className="form-error">{error}</p>}</section>
}

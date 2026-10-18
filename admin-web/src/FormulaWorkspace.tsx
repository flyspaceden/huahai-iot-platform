import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'
import FormulaDefinition, { blankFormula, type FormulaCompute } from './FormulaDefinition'
import FormulaPreview, { calculationStateText, calculationErrorText } from './FormulaPreview'

interface FormulaField { key: string; label: string; value_type: string; unit?: string | null; required?: boolean; section?: string | null; event_types?: string[]; compute?: FormulaCompute | null }
interface TemplateVersion { version: number; fields: FormulaField[]; sections?: string[]; required_attachments?: number }
const eventLabels: Record<string, string> = { STOCK: '放养／进栏', SUPPLEMENT: '补苗／补栏', TRANSFER: '分塘／转塘', HARVEST: '捕捞／出栏', MORTALITY: '死亡', FEED: '投喂', CLOSE_CYCLE: '结束本轮', OBSERVATION: '观察' }
interface Validation { valid: boolean; errors: Array<{ field_key: string; reason_code: string; message: string }>; samples: Array<{ field_key: string; calculated_value: string | null; state: string; error_code?: string }>; engine_version: string }
const localNow = () => { const now = new Date(); return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16) }
export async function formulaTemplateVersions(client: FarmClient, company: string, template: string, signal: AbortSignal) {
  const values: TemplateVersion[] = [], seen = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page += 1) {
    const query = new URLSearchParams({ limit: '200' }); if (cursor) query.set('cursor', cursor)
    const result = await client.request<FarmPage<TemplateVersion>>(client.organizationPath(company, `/templates/${encodeURIComponent(template)}/versions?${query}`), 'GET', undefined, signal)
    values.push(...result.items)
    if (!result.has_more) return values
    if (!result.next_cursor || seen.has(result.next_cursor)) throw new Error('公式版本分页未完成，请刷新后重试。')
    cursor = result.next_cursor; seen.add(cursor)
  }
  throw new Error('公式版本较多，未完整读取前不能编辑。')
}

export default function FormulaWorkspace({ client, company, templates, units, permissions, onTemplates, onSaved }: { client: FarmClient; company: string; templates: FarmResource[]; units: FarmResource[]; permissions: string[]; onTemplates: () => void; onSaved?: () => void }) {
  const companyTemplates = templates.filter(template => template.organization_id !== null && (template.organization_id === undefined || String(template.organization_id) === company))
  const canRead = permissions.includes('templates.read'), canConfigure = permissions.includes('formulas.configure') && permissions.includes('templates.publish')
  const [templateId, setTemplateId] = useState(''), [versions, setVersions] = useState<TemplateVersion[]>([]), [version, setVersion] = useState(0), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(false)
  const [fieldKey, setFieldKey] = useState(''), [newField, setNewField] = useState(false), [newKey, setNewKey] = useState(''), [newLabel, setNewLabel] = useState(''), [newUnit, setNewUnit] = useState(''), [compute, setCompute] = useState<FormulaCompute>(blankFormula), [removeCompute, setRemoveCompute] = useState(false), [eventTypes, setEventTypes] = useState<string[]>([])
  const [sampleValues, setSampleValues] = useState<Record<string, string>>({}), [validation, setValidation] = useState<Validation | null>(null), [validated, setValidated] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false)
  const [previewUnit, setPreviewUnit] = useState(''), [previewAt, setPreviewAt] = useState(localNow), [previewEvent, setPreviewEvent] = useState('OBSERVATION'), [extraValues, setExtraValues] = useState<Record<string, string>>({})
  const sequence = useRef(0), abort = useRef<AbortController | null>(null), writeLock = useRef(false), command = useRef(crypto.randomUUID()), submitted = useRef<Record<string, unknown> | null>(null)
  const latest = Math.max(0, ...versions.map(item => item.version)), current = versions.find(item => item.version === version), historical = version !== latest
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); abort.current?.abort(); abort.current = controller
    setVersions([]); setValidation(null); setValidated(''); setError(''); setFieldKey(''); setNewField(false); setUncertain(false); submitted.current = null
    if (!templateId || !canRead) return () => controller.abort()
    setLoading(true)
    formulaTemplateVersions(client, company, templateId, controller.signal).then(items => { if (!controller.signal.aborted && ticket === sequence.current) { setVersions(items); setVersion(Math.max(0, ...items.map(item => item.version))) } }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (ticket === sequence.current) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, company, templateId, refresh, canRead])
  useEffect(() => { setFieldKey((current?.fields ?? []).find(field => field.value_type === 'NUMBER')?.key ?? ''); setNewField(false); setExtraValues({}) }, [current])
  useEffect(() => { const field = current?.fields.find(item => item.key === fieldKey); setCompute(field?.compute ? structuredClone(field.compute) : blankFormula()); setEventTypes(newField ? [] : field?.event_types ?? []); setRemoveCompute(false); setValidation(null); setValidated(''); setSampleValues({}); submitted.current = null; command.current = crypto.randomUUID() }, [fieldKey, current, newField])
  const draftFields = (): FormulaField[] => {
    const fields = structuredClone(current?.fields ?? [])
    const key = newField ? newKey.trim() : fieldKey
    if (!/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(key)) throw new Error('参考字段编号须以英文字母开头，只含字母、数字或下划线，最多64字符。')
    if (newField) {
      if (!newLabel.trim()) throw new Error('请填写参考字段名称。')
      if (fields.some(field => field.key === key)) throw new Error('该字段编号已存在，请选择现有数字字段。')
      fields.push({ key, label: newLabel.trim(), unit: newUnit.trim() || null, value_type: 'NUMBER', required: false, event_types: eventTypes, compute })
    } else {
      const field = fields.find(item => item.key === key)
      if (!field || field.value_type !== 'NUMBER') throw new Error('请选择数字字段，或新增参考字段。')
      field.compute = removeCompute ? null : compute
      field.event_types = eventTypes
    }
    return fields
  }
  function invalidate() { setValidation(null); setValidated(''); submitted.current = null; command.current = crypto.randomUUID(); setError('') }
  async function validate() {
    if (busy || uncertain || !templateId || !canConfigure || historical) return
    const ticket = ++sequence.current; setBusy(true); setError('')
    try {
      const fields = draftFields(), target = newField ? newKey.trim() : fieldKey
      const response = await client.request<Validation>(client.organizationPath(company, `/templates/${encodeURIComponent(templateId)}/validate`), 'POST', { fields, sample_inputs: { [target]: Object.fromEntries(Object.entries(sampleValues).filter(([, value]) => value.trim() !== '')) } })
      if (ticket !== sequence.current) return
      setValidation(response); setValidated(response.valid ? JSON.stringify(fields) : '')
    } catch (reason) { if (ticket === sequence.current) setError(farmError(reason)) }
    finally { if (ticket === sequence.current) setBusy(false) }
  }
  async function save() {
    if (writeLock.current || !canConfigure || historical) return
    const ticket = sequence.current; writeLock.current = true; setBusy(true); setError('')
    try {
      const fields = draftFields()
      if (!submitted.current && validated !== JSON.stringify(fields)) throw new Error('公式已变化，请先校验当前完整定义。')
      const body = submitted.current ?? { client_command_id: command.current, expected_version: latest, fields, sections: current?.sections ?? [], required_attachments: current?.required_attachments ?? 0 }
      submitted.current = body
      await client.request(client.organizationPath(company, `/templates/${encodeURIComponent(templateId)}/versions`), 'POST', body)
      if (ticket === sequence.current) { setUncertain(false); setNotice('公式新版本已保存。历史记录和实际账未重算。'); setRefresh(value => value + 1); onSaved?.() }
    } catch (reason) { if (ticket === sequence.current) { setError(farmError(reason)); const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; setUncertain(/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)) } }
    finally { writeLock.current = false; if (ticket === sequence.current) setBusy(false) }
  }
  if (!canRead) return <p>当前账号没有本公司模板与公式的查看权限。</p>
  const fields = current?.fields ?? [], numeric = fields.filter(field => field.value_type === 'NUMBER'), previewFields = fields.filter(field => field.compute)
  return <section className="farm-section"><h2>公司公式设置</h2><p className="boundary-note">公式只作参考，不写实际账。各公司独立配置，所有具体公式默认空白；历史版本保留，发布新版本不重算旧记录。</p><label>公式所属模板<select aria-label="公式所属模板" value={templateId} disabled={busy || uncertain} onChange={event => { setTemplateId(event.target.value); setNotice('') }}><option value="">请选择本公司模板</option>{companyTemplates.map(template => <option key={String(template.template_id)} value={String(template.template_id)}>{String(template.name)}</option>)}</select></label><button type="button" className="secondary" disabled={busy || uncertain || !templateId} onClick={() => setRefresh(value => value + 1)}>重新读取公式版本</button><button type="button" className="text-button" disabled={busy || uncertain} onClick={onTemplates}>管理公司模板与物种</button>{!companyTemplates.length && <p>平台共享模板保持只读；请先在“物种与模板”创建本公司的模板，再配置数字字段公式。</p>}{loading && <p role="status">正在读取公式版本…</p>}{notice && <p role="status">{notice}</p>}{uncertain && <p role="status">保存结果尚未确认，当前定义和版本已锁定。请用原操作重试核对回执。</p>}{error && <p role="alert" className="form-error">{error}</p>}{templateId && !loading && <><label>查看版本<select aria-label="公式版本" value={version} disabled={busy || uncertain} onChange={event => setVersion(Number(event.target.value))}>{!versions.length && <option value={0}>尚未发布版本</option>}{[...versions].sort((a, b) => b.version - a.version).map(item => <option key={item.version} value={item.version}>版本{item.version}{item.version === latest ? ' · 当前' : ' · 历史只读'}</option>)}</select></label><h3>此版本参考字段</h3>{previewFields.length ? <ul>{previewFields.map(field => <li key={field.key}>{field.label}：<code>{field.compute!.expression}</code> · {field.compute!.scope === 'SOURCE_INTAKE' ? '各次来源分别计算' : '每条作业记录'}</li>)}</ul> : <p>此版本未设置参考公式。</p>}{!canConfigure && <p>配置公式需要同时取得“公式配置”和“模板版本发布”权限；查看权限不包含编辑。</p>}{historical && <p>正在查看历史版本，不能直接改写。</p>}{canConfigure && !historical && <><fieldset className="farm-form-grid" disabled={busy || uncertain}><label>编辑数字字段<select aria-label="编辑数字字段" value={newField ? '__new' : fieldKey} onChange={event => { invalidate(); setNewField(event.target.value === '__new'); if (event.target.value !== '__new') setFieldKey(event.target.value) }}><option value="">请选择字段</option>{numeric.map(field => <option key={field.key} value={field.key}>{field.label}</option>)}<option value="__new">新增参考计算字段</option></select></label>{newField && <><label>参考字段编号<input aria-label="参考字段编号" value={newKey} onChange={event => { invalidate(); setNewKey(event.target.value) }} /></label><label>参考字段名称<input aria-label="参考字段名称" value={newLabel} onChange={event => { invalidate(); setNewLabel(event.target.value) }} /></label><label>参考值单位<input aria-label="参考值单位" value={newUnit} onChange={event => { invalidate(); setNewUnit(event.target.value) }} /></label></>}</fieldset>{(newField || fieldKey) && <><fieldset className="farm-form-grid" disabled={busy || uncertain}><legend>公式适用作业</legend><p>不勾选表示适用于全部作业。人工输入字段必须覆盖相同作业范围。</p><div className="farm-actions">{Object.entries(eventLabels).map(([code, label]) => <label className="farm-scope-choice" key={code}><input type="checkbox" checked={eventTypes.includes(code)} onChange={event => { invalidate(); setEventTypes(previous => event.target.checked ? [...previous, code] : previous.filter(value => value !== code)) }} />{label}</label>)}</div></fieldset>{removeCompute ? <p>将移除此字段的公式，原字段及历史公式版本保留。</p> : <FormulaDefinition value={compute} fields={numeric.filter(field => !field.compute && (newField || field.key !== fieldKey))} disabled={busy || uncertain} onChange={value => { invalidate(); setSampleValues(previous => Object.fromEntries(value.inputs.filter(input => compute.inputs.some(old => old.name === input.name && old.source === input.source && old.field_key === input.field_key) && previous[input.name] !== undefined).map(input => [input.name, previous[input.name]]))); setCompute(value) }} />}{!newField && fields.find(field => field.key === fieldKey)?.compute && <button type="button" disabled={busy || uncertain} className="text-button" onClick={() => { invalidate(); setRemoveCompute(value => !value) }}>{removeCompute ? '保留原公式' : '移除此字段公式'}</button>}<fieldset className="farm-form-grid" disabled={busy || uncertain}><legend>校验样例输入（只测试表达式，不作为实际业务资料）</legend>{!removeCompute && compute.inputs.map((input, index) => <label key={index}>{input.name || `变量${index + 1}`}的样例值<input aria-label={`变量${index + 1}样例值`} inputMode="decimal" value={sampleValues[input.name] ?? ''} onChange={event => { invalidate(); setSampleValues(previous => ({ ...previous, [input.name]: event.target.value })) }} /></label>)}</fieldset><div className="farm-actions"><button type="button" className="secondary" disabled={busy || uncertain} onClick={() => { void validate() }}>校验公式并预览样例</button><button type="button" className="primary" disabled={busy || (!validated && !uncertain)} onClick={() => { void save() }}>{busy ? '正在处理…' : uncertain ? '用原操作重试保存' : '保存公司公式新版本'}</button></div></>}{validation && <section aria-label="公式校验结果"><p>{validation.valid ? '公式定义校验通过' : '公式校验未通过'} · 引擎版本{validation.engine_version}</p>{validation.errors.map((item, index) => <p role="alert" key={index}>{fields.find(field => field.key === item.field_key)?.label ?? item.field_key}：{item.message}</p>)}{validation.samples.map((sample, index) => <p key={index}>样例 {sample.field_key}：{sample.calculated_value ?? '无法计算'} · {calculationStateText(sample.state)}{sample.error_code ? `（${calculationErrorText(sample.error_code)}）` : ''}</p>)}</section>}</>}{current && previewFields.length > 0 && <section className="farm-section"><h3>按实际来源校验预览</h3><fieldset className="farm-form-grid" disabled={busy || uncertain}><label>预览作业类型<select aria-label="预览作业类型" value={previewEvent} onChange={event => setPreviewEvent(event.target.value)}>{['STOCK', 'SUPPLEMENT', 'TRANSFER', 'HARVEST', 'MORTALITY', 'FEED', 'CLOSE_CYCLE', 'OBSERVATION'].map(value => <option key={value} value={value}>{eventLabels[value]}</option>)}</select></label><label>预览发生时间<input aria-label="预览发生时间" type="datetime-local" value={previewAt} onChange={event => setPreviewAt(event.target.value)} /></label><label>预览生产单元<select aria-label="预览生产单元" value={previewUnit} onChange={event => setPreviewUnit(event.target.value)}><option value="">不选来源单元</option>{units.map(unit => <option key={String(unit.unit_id)} value={String(unit.unit_id)}>{String(unit.name)}</option>)}</select></label>{numeric.filter(field => !field.compute).map(field => <label key={field.key}>{field.label}<input aria-label={`预览字段${field.label}`} inputMode="decimal" value={extraValues[field.key] ?? ''} onChange={event => setExtraValues(previous => ({ ...previous, [field.key]: event.target.value }))} /></label>)}</fieldset>{previewAt && <FormulaPreview client={client} company={company} templateId={templateId} version={version} fields={fields} context={{ event_type: previewEvent, occurred_at: new Date(previewAt).toISOString(), ...(previewUnit ? { unit_id: previewUnit } : {}), extra_values: Object.fromEntries(Object.entries(extraValues).filter(([, value]) => value !== '')) }} disabled={busy || uncertain || Boolean(previewUnit && !permissions.includes('production.read')) || !previewUnit} />}{previewUnit && !permissions.includes('production.read') && <p>按来源预览还需要生产资料查看权限。</p>}</section>}</>}</section>
}

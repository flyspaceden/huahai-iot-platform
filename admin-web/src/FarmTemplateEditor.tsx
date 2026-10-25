import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'
import { formulaTemplateVersions } from './FormulaWorkspace'
import type { FarmBootstrap } from './farmTypes'
import './farm-template-editor.css'

type Field = Record<string, unknown> & { key: string; label: string; value_type: string; unit?: string | null; required?: boolean; section?: string | null; event_types?: string[]; compute?: { expression?: string; inputs?: Array<{ field_key?: string }> } | null }
type Version = { version: number; fields: Field[]; sections?: string[]; required_attachments?: number }
type FieldRow = { id: string; field: Field; sectionId: string }
type SectionRow = { id: string; name: string }
type Template = { template_id: string; name: string; organization_id?: string | null }
type Props = { client: FarmClient; company: string; userId: string; template: Template; canRead: boolean; canPublish: boolean; canConfigureFormulas?: boolean; onClose: () => void; onSaved: () => void; onPendingChange?: (pending: boolean) => void }
const types = { STRING: '文本', NUMBER: '数字', BOOLEAN: '是或否', DATE: '日期' }
const events: Record<string, string> = { STOCK: '放养／进栏', SUPPLEMENT: '补苗／补栏', TRANSFER: '分塘／转塘', HARVEST: '捕捞／出栏', MORTALITY: '死亡', FEED: '投喂', CLOSE_CYCLE: '结束本轮', OBSERVATION: '观察' }
const reasonCode = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const uncertainFailure = (error: unknown) => { const code = reasonCode(error), status = error && typeof error === 'object' && 'status' in error ? Number(error.status) : 0; return !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code) }
const move = <T,>(rows: T[], index: number, offset: number) => { const next = [...rows]; [next[index], next[index + offset]] = [next[index + offset], next[index]]; return next }

export default function FarmTemplateEditor(props: Props) { return <TemplateEditor key={`${props.company}:${props.userId}:${props.template.template_id}`} {...props} /> }

function TemplateEditor({ client, company, userId, template, canRead, canPublish, canConfigureFormulas = false, onClose, onSaved, onPendingChange }: Props) {
  const [versions, setVersions] = useState<Version[]>([]), [version, setVersion] = useState(0), [fields, setFields] = useState<FieldRow[]>([]), [sections, setSections] = useState<SectionRow[]>([]), [attachments, setAttachments] = useState('0')
  const [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [loaded, setLoaded] = useState(false), [dirty, setDirty] = useState(false), [complete, setComplete] = useState(false), [error, setError] = useState(''), [retry, setRetry] = useState(0)
  const lock = useRef(false), epoch = useRef(0), command = useRef<Record<string, unknown> | null>(null), pendingCallback = useRef(onPendingChange)
  const [access, setAccess] = useState({ read: canRead, publish: canPublish, formulas: canConfigureFormulas }), [checking, setChecking] = useState(false)
  const permissionKey = `${canRead}:${canPublish}:${canConfigureFormulas}`, authority = useRef(0), lastPermissions = useRef(permissionKey), previousRead = useRef(canRead)
  if (lastPermissions.current !== permissionKey) { lastPermissions.current = permissionKey; authority.current += 1 }
  useEffect(() => { setAccess({ read: canRead, publish: canPublish, formulas: canConfigureFormulas }); if (canRead && !previousRead.current && !loaded) setRetry(value => value + 1); previousRead.current = canRead }, [canRead, canPublish, canConfigureFormulas])
  pendingCallback.current = onPendingChange
  const scope = `${company}:${userId}:${template.template_id}:${template.organization_id}`, currentScope = useRef(scope); currentScope.current = scope
  const latest = Math.max(0, ...versions.map(item => item.version)), historical = version !== latest, current = versions.find(item => item.version === version)
  const allowed = access.publish && access.read && template.organization_id !== null && (!template.organization_id || template.organization_id === company)
  const disabled = !allowed || !loaded || loading || busy || uncertain || conflict || historical || complete || checking
  const closeDisabled = busy || uncertain || dirty || checking
  useEffect(() => { pendingCallback.current?.(closeDisabled); return () => pendingCallback.current?.(false) }, [closeDisabled])
  function install(value?: Version) {
    const groups = (value?.sections ?? []).map(name => ({ id: crypto.randomUUID(), name }))
    setVersion(value?.version ?? 0); setSections(groups)
    setFields((value?.fields ?? []).map(field => ({ id: crypto.randomUUID(), field: structuredClone(field), sectionId: groups.find(group => group.name === field.section)?.id ?? '' })))
    setAttachments(String(value?.required_attachments ?? 0)); setDirty(false); setError(''); setConflict(false); setComplete(false); command.current = null
  }
  useEffect(() => {
    const ticket = ++epoch.current, controller = new AbortController(), permission = authority.current
    setLoaded(false); setVersions([]); setFields([]); setSections([]); setAttachments('0'); setVersion(0); setDirty(false); setError(''); setConflict(false); setComplete(false); setUncertain(false); setBusy(false); lock.current = false; command.current = null
    if (!access.read) { setLoading(false); return () => { epoch.current += 1 } }
    setLoading(true)
    formulaTemplateVersions(client, company, template.template_id, controller.signal).then(result => {
      if (controller.signal.aborted || ticket !== epoch.current) return
      if (permission !== authority.current) { setError('权限已变化，请重新读取模板权限。'); return }
      const items = result as unknown as Version[]
      if (items.some(item => !Number.isInteger(item.version) || item.version < 1 || !Array.isArray(item.fields) || item.fields.some(field => !field || typeof field !== 'object' || typeof field.key !== 'string' || typeof field.label !== 'string' || typeof field.value_type !== 'string' || field.unit != null && typeof field.unit !== 'string' || field.event_types !== undefined && (!Array.isArray(field.event_types) || field.event_types.some(code => typeof code !== 'string')) || field.compute != null && (typeof field.compute !== 'object' || field.compute.inputs !== undefined && (!Array.isArray(field.compute.inputs) || field.compute.inputs.some(input => !input || typeof input !== 'object')))) || item.sections !== undefined && (!Array.isArray(item.sections) || item.sections.some(name => typeof name !== 'string')))) throw new Error('模板版本资料不完整，请重新读取。')
      setVersions(items); install(items.reduce<Version | undefined>((selected, item) => !selected || item.version > selected.version ? item : selected, undefined)); setLoaded(true)
    }).catch(reason => { if (!controller.signal.aborted && ticket === epoch.current) setError(farmError(reason)) }).finally(() => { if (ticket === epoch.current) setLoading(false) })
    return () => { controller.abort(); epoch.current += 1 }
  }, [client, scope, retry])
  function change() { setDirty(true); setError(''); command.current = null }
  function patch(id: string, value: Partial<Field>) { change(); setFields(previous => previous.map(row => row.id === id ? { ...row, field: { ...row.field, ...value } } : row)) }
  const referenced = new Set(fields.flatMap(row => row.field.compute?.inputs?.flatMap(input => input.field_key ? [input.field_key] : []) ?? []))
  function payload() {
    const names = sections.map(group => group.name.trim()), attachmentCount = Number(attachments), keys = new Set<string>()
    if (!attachments.trim() || !Number.isInteger(attachmentCount) || attachmentCount < 0 || attachmentCount > 20) throw new Error('最少附件数量须为0至20的整数。')
    if (names.length > 30 || names.some(name => !name || name.length > 100) || new Set(names).size !== names.length) throw new Error('最多30个分组，名称须唯一且为1至100字符。')
    if (fields.length > 100) throw new Error('模板最多100个字段。')
    const rows = fields.map(({ field, sectionId }, index) => {
      const key = field.key.trim(), label = field.label.trim(), unit = field.unit?.trim() || null
      if (!/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(key)) throw new Error(`字段${index + 1}的编号须以字母开头，只含字母、数字或下划线，最多64字符。`)
      if (keys.has(key)) throw new Error(`字段编号“${key}”重复。`)
      if (!label || label.length > 200 || !Object.hasOwn(types, field.value_type) || (unit?.length ?? 0) > 30) throw new Error(`字段${index + 1}请填写名称、类型和有效单位；名称最多200字符，单位最多30字符。`)
      if (field.compute && field.value_type !== 'NUMBER') throw new Error('含公式的字段必须保持数字类型，请在公司公式设置中处理。')
      const section = sectionId ? names[sections.findIndex(group => group.id === sectionId)] : field.section
      if (section && !names.includes(section)) throw new Error(`“${label}”的分组不存在，请重新选择。`)
      keys.add(key)
      return { ...field, key, label, unit, ...(sectionId ? { section } : {}) }
    })
    for (const field of current?.fields ?? []) if (field.compute && !rows.some(row => row.key === field.key && row.compute)) throw new Error('含公式的字段不能在此删除，请在公司公式设置中处理。')
    for (const row of rows) for (const input of row.compute?.inputs ?? []) if (input.field_key && !keys.has(input.field_key)) throw new Error('公式引用的字段已变化，请先在公司公式设置中处理。')
    return { client_command_id: crypto.randomUUID(), expected_version: latest, fields: rows, sections: names, required_attachments: attachmentCount }
  }
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (lock.current || !allowed || !loaded || loading || historical || conflict || complete || checking) return
    const ticket = epoch.current, captured = scope, permission = authority.current
    let dispatched = false
    lock.current = true; setBusy(true); setError('')
    try {
      command.current ??= payload()
      dispatched = true
      const result = await client.request<{ template_id: string; version: number }>(client.organizationPath(company, `/templates/${encodeURIComponent(template.template_id)}/versions`), 'POST', command.current)
      if (ticket !== epoch.current || captured !== currentScope.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，保存结果待核对；原内容和操作已保留。'); return }
      if (!result || result.template_id !== template.template_id || result.version !== Number(command.current.expected_version) + 1) throw new FarmRequestError('RESPONSE_INVALID', '保存回执尚未确认，请用原操作重试。')
      setUncertain(false); setComplete(true); setDirty(false); command.current = null; onSaved()
    } catch (reason) {
      if (ticket !== epoch.current || captured !== currentScope.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，保存结果待核对；原内容和操作已保留。'); return }
      const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
      const denied = [401, 403].includes(status) || /FORBIDDEN|^AUTH_|HTTP_(?:401|403)$/.test(reasonCode(reason)), unknown = dispatched && (uncertain || uncertainFailure(reason))
      setError(farmError(reason)); setUncertain(unknown); setConflict(!unknown && reasonCode(reason) === 'VERSION_CONFLICT')
      if (denied) { authority.current += 1; setAccess({ read: false, publish: false, formulas: false }) }
      if (!unknown && !denied) command.current = null
    } finally { if (ticket === epoch.current && captured === currentScope.current) { lock.current = false; setBusy(false) } }
  }
  async function refreshAccess() {
    if (busy || checking) return
    const ticket = epoch.current, permission = authority.current; setChecking(true); setError('')
    try {
      const bootstrap = await client.request<FarmBootstrap>(client.organizationPath(company, '/bootstrap'))
      if (ticket !== epoch.current || permission !== authority.current) return
      if (bootstrap.organization?.organization_id !== company || bootstrap.member?.user_id !== userId) throw new Error('登录身份已变化，请恢复原账号后核对本次模板操作。')
      if (!Array.isArray(bootstrap.member.permissions)) throw new Error('模板权限尚未完整读取，请重试。')
      const permissions = bootstrap.member.permissions, read = permissions.includes('templates.read'), publish = permissions.includes('templates.publish')
      authority.current += 1; setAccess({ read, publish, formulas: permissions.includes('formulas.configure') })
      if (read && !loaded) setRetry(value => value + 1)
      if (!read || !publish) setError('当前账号没有模板编辑权限，原内容已保留。')
    } catch (failure) { if (ticket === epoch.current && permission === authority.current) setError(farmError(failure)) }
    finally { if (ticket === epoch.current) setChecking(false) }
  }
  return <AssetDialog title={template.name + ' · 字段设置'} closeDisabled={closeDisabled} onClose={() => { if (!closeDisabled) onClose() }}><form className="farm-template-editor" onSubmit={event => { void save(event) }}>
    <div className="farm-template-version"><label>查看版本<select aria-label="模板版本" value={version} disabled={!access.read || loading || busy || uncertain || dirty || conflict || checking} onChange={event => install(versions.find(item => item.version === Number(event.target.value)))}>{!versions.length && <option value="0">尚未发布版本</option>}{[...versions].sort((a, b) => b.version - a.version).map(item => <option key={item.version} value={item.version}>版本{item.version}{item.version === latest ? ' · 当前' : ' · 历史只读'}</option>)}</select></label><button type="button" className="secondary" disabled={!access.read || loading || busy || uncertain || checking} onClick={() => setRetry(value => value + 1)}>{dirty || conflict ? '放弃编辑并读取最新版本' : '重新读取版本'}</button></div>
    {!access.read && <p role="status">当前账号没有模板查看权限，原内容已保留。</p>}{access.read && !allowed && <p role="status">当前模板只可查看。</p>}{!allowed && <button type="button" className="secondary" disabled={busy || checking} onClick={() => { void refreshAccess() }}>{checking ? '正在读取权限…' : '重新读取模板权限'}</button>}{loading && <p role="status">正在读取模板版本…</p>}{historical && <p role="status">历史版本只读。</p>}
    {loaded && <><fieldset className="farm-form-grid" disabled={disabled}><label>最少附件数量<input aria-label="最少附件数量" type="number" min="0" max="20" step="1" required value={attachments} onChange={event => { change(); setAttachments(event.target.value) }} /></label></fieldset>
    <fieldset disabled={disabled} className="farm-template-fields"><legend className="farm-visually-hidden">模板字段</legend>{fields.map(({ id, field, sectionId }, index) => {
      const formula = Boolean(field.compute), formulaInput = referenced.has(field.key), restricted = (formula || formulaInput) && !access.formulas
      return <div className="farm-template-field" key={id}><div className="farm-template-field-actions"><span>字段{index + 1}</span><button type="button" className="text-button" aria-label={`上移字段${index + 1}`} disabled={index === 0} onClick={() => { change(); setFields(previous => move(previous, index, -1)) }}>上移</button><button type="button" className="text-button" aria-label={`下移字段${index + 1}`} disabled={index === fields.length - 1} onClick={() => { change(); setFields(previous => move(previous, index, 1)) }}>下移</button><button type="button" className="text-button" aria-label={`移除字段${index + 1}`} disabled={formula || formulaInput} onClick={() => { change(); setFields(previous => previous.filter(row => row.id !== id)) }}>移除</button></div>
        <div className="farm-template-field-grid"><label>字段名称<input aria-label={`字段${index + 1}名称`} required maxLength={200} value={field.label} onChange={event => patch(id, { label: event.target.value })} /></label><label>填写类型<select aria-label={`字段${index + 1}类型`} value={field.value_type} disabled={formula || restricted} onChange={event => patch(id, { value_type: event.target.value })}>{!Object.hasOwn(types, field.value_type) && <option value={field.value_type}>类型待核对</option>}{Object.entries(types).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label>单位<input aria-label={`字段${index + 1}单位`} maxLength={30} value={field.unit ?? ''} disabled={restricted} onChange={event => patch(id, { unit: event.target.value || null })} /></label><label>所属分组<select aria-label={`字段${index + 1}分组`} value={sectionId || (field.section ? '__unknown' : '')} onChange={event => { change(); setFields(previous => previous.map(row => row.id === id ? { ...row, sectionId: event.target.value, field: { ...row.field, section: event.target.value ? sections.find(group => group.id === event.target.value)?.name ?? null : null } } : row)) }}><option value="">不分组</option>{!sectionId && field.section && <option value="__unknown">分组待核对：{field.section}</option>}{sections.map(group => <option key={group.id} value={group.id}>{group.name || '未命名分组'}</option>)}</select></label><label className="farm-template-check"><input type="checkbox" aria-label={`字段${index + 1}必填`} checked={field.required === true} onChange={event => patch(id, { required: event.target.checked })} />必须填写</label></div>
        <details className="farm-optional"><summary>高级设置</summary><label>字段编号<input aria-label={`字段${index + 1}编号`} value={field.key} maxLength={64} disabled={formula || formulaInput} onChange={event => patch(id, { key: event.target.value })} /></label><p>适用作业：{field.event_types?.length ? field.event_types.map(code => events[code] ?? '作业类型待核对').join('、') : '全部作业'}</p>{(formula || formulaInput) && <p>关联公司公式；编号和公式请在公司公式设置中处理。</p>}{formula && <code>{field.compute?.expression}</code>}</details>
      </div>
    })}<button type="button" className="secondary" disabled={fields.length >= 100} onClick={() => { change(); setFields(previous => [...previous, { id: crypto.randomUUID(), sectionId: '', field: { key: 'field_' + crypto.randomUUID().replaceAll('-', ''), label: '', value_type: 'STRING', unit: null, required: false, section: null } }]) }}>增加字段</button></fieldset>
    <details className="farm-optional"><summary>管理字段分组</summary><fieldset disabled={disabled} className="farm-template-fields"><legend className="farm-visually-hidden">字段分组</legend>{sections.map((group, index) => <div className="farm-template-group" key={group.id}><label>分组名称<input aria-label={`分组${index + 1}名称`} value={group.name} maxLength={100} onChange={event => { change(); setSections(previous => previous.map(row => row.id === group.id ? { ...row, name: event.target.value } : row)) }} /></label><button type="button" className="text-button" aria-label={`上移分组${index + 1}`} disabled={index === 0} onClick={() => { change(); setSections(previous => move(previous, index, -1)) }}>上移</button><button type="button" className="text-button" aria-label={`下移分组${index + 1}`} disabled={index === sections.length - 1} onClick={() => { change(); setSections(previous => move(previous, index, 1)) }}>下移</button><button type="button" className="text-button" aria-label={`移除分组${index + 1}`} disabled={fields.some(row => row.sectionId === group.id)} onClick={() => { change(); setSections(previous => previous.filter(row => row.id !== group.id)) }}>移除</button></div>)}<button type="button" className="secondary" disabled={sections.length >= 30} onClick={() => { change(); setSections(previous => [...previous, { id: crypto.randomUUID(), name: '' }]) }}>增加分组</button></fieldset></details></>}
    {uncertain && <p role="status">保存结果尚未确认，内容已锁定，请用原操作重试。</p>}{error && <p className="form-error" role="alert">{error}</p>}{complete && <p role="status">模板新版本已保存，历史版本保留。</p>}
    <div className="drawer-actions"><button type="button" className="secondary" disabled={closeDisabled} onClick={onClose}>关闭</button>{dirty && <button type="button" className="secondary" disabled={busy || uncertain || checking} onClick={onClose}>放弃修改并关闭</button>}{allowed && !historical && <button type="submit" className="primary" disabled={busy || loading || !loaded || conflict || complete || checking}>{busy ? '正在保存…' : uncertain ? '用原操作重试保存' : '保存模板新版本'}</button>}</div>
  </form></AssetDialog>
}

import { useEffect, useRef, useState } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'
import { preserveTemplateFormulas, templateFieldRows, templateSections, templateFieldTypeText } from './farmFormValues'

interface Version extends FarmResource { template_id: string; version: number; sections: string[]; fields: Array<Record<string, unknown>>; required_attachments: number }
interface Template extends FarmResource { template_id: string; name: string; current_version: number }

export default function FarmSharedTemplates({ client }: { client: FarmClient }) {
  const [allowed, setAllowed] = useState(false), [templates, setTemplates] = useState<Template[]>([]), [cursor, setCursor] = useState(''), [more, setMore] = useState(false)
  const [templateId, setTemplateId] = useState(''), [current, setCurrent] = useState<Version | null>(null), [name, setName] = useState(''), [category, setCategory] = useState('AQUACULTURE')
  const [sections, setSections] = useState(''), [fields, setFields] = useState(''), [attachments, setAttachments] = useState('0'), [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [refresh, setRefresh] = useState(0)
  const sequence = useRef(0), lock = useRef(false), command = useRef(crypto.randomUUID()), submitted = useRef<{ path: string; body: Record<string, unknown> } | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    client.request<{ allowed: boolean }>('/platform/template-access', 'GET', undefined, controller.signal).then(result => { if (!controller.signal.aborted) setAllowed(result?.allowed === true) }).catch(() => { if (!controller.signal.aborted) setAllowed(false) })
    return () => controller.abort()
  }, [client])
  useEffect(() => {
    if (!allowed) return
    const controller = new AbortController(); setLoading(true); setError('')
    client.request<FarmPage<Template>>('/platform/templates?limit=200', 'GET', undefined, controller.signal).then(result => { if (!controller.signal.aborted) { if (!Array.isArray(result?.items)) throw new Error('共享模板目录读取失败。'); setTemplates(result.items); setMore(result.has_more); setCursor(result.next_cursor ?? '') } }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [client, allowed, refresh])
  const selectedVersion = templates.find(template => template.template_id === templateId)?.current_version
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); setCurrent(null); setFields(''); setSections(''); setAttachments('0'); setError(''); setNotice(''); setConflict(false)
    const selected = templates.find(template => template.template_id === templateId)
    if (!selected || selected.current_version === 0) return () => controller.abort()
    setLoading(true)
    client.request<FarmPage<Version>>(`/platform/templates/${encodeURIComponent(templateId)}/versions?limit=200`, 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      const version = result.items?.find(item => item.version === selected.current_version)
      if (!version || !Array.isArray(version.fields) || !Array.isArray(version.sections)) throw new Error('当前共享模板版本未读取，不能发布。')
      setCurrent(version); setSections(version.sections.join('\n')); setAttachments(String(version.required_attachments ?? 0)); setFields(version.fields.map(field => [field.key, field.label, templateFieldTypeText(field.value_type), field.unit ?? '', field.required ? '是' : '否', field.section ?? ''].join(',')).join('\n'))
    }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, templateId, selectedVersion])
  async function loadMore() {
    if (loading || !cursor) return
    setLoading(true); setError('')
    try { const page = await client.request<FarmPage<Template>>('/platform/templates?limit=200&cursor=' + encodeURIComponent(cursor)); if (!Array.isArray(page.items) || page.has_more && (!page.next_cursor || page.next_cursor === cursor)) throw new Error('共享模板目录分页未完成。'); setTemplates(previous => [...previous, ...page.items.filter(item => !previous.some(old => old.template_id === item.template_id))]); setMore(page.has_more); setCursor(page.next_cursor ?? '') }
    catch (reason) { setError(farmError(reason)) } finally { setLoading(false) }
  }
  async function save(kind: 'create' | 'publish') {
    if (lock.current || loading || conflict) return
    const selected = templates.find(template => template.template_id === templateId)
    lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      let request = submitted.current
      if (!request) {
        const body: Record<string, unknown> = { client_command_id: command.current }
        if (kind === 'create') { if (!name.trim()) throw new Error('请填写共享模板名称。'); Object.assign(body, { name: name.trim(), category }) }
        else {
          if (!selected || selected.current_version > 0 && !current) throw new Error('请先完整读取当前共享模板。')
          const parsed = preserveTemplateFormulas(templateFieldRows(fields), current?.fields ?? []), minimum = Number(attachments)
          if (!Number.isInteger(minimum) || minimum < 0 || minimum > 20) throw new Error('最少附件数量须为0至20。')
          Object.assign(body, { expected_version: selected.current_version, fields: parsed, sections: templateSections(sections, parsed), required_attachments: minimum })
        }
        request = { path: kind === 'create' ? '/platform/templates' : `/platform/templates/${encodeURIComponent(templateId)}/versions`, body }; submitted.current = request
      }
      const result = await client.request<FarmResource>(request.path, 'POST', request.body)
      if (!result || result.organization_id !== null || !result.template_id || request.path.endsWith('/versions') && result.version !== Number(request.body.expected_version) + 1) throw new FarmRequestError('RESPONSE_INVALID', '共享模板保存回执未确认，请用原操作重试。')
      submitted.current = null; command.current = crypto.randomUUID(); setUncertain(false); setTemplateId(String(result.template_id)); setRefresh(value => value + 1); setNotice('共享模板已保存。')
    } catch (reason) {
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
      const pending = /NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code); setUncertain(pending); setConflict(code === 'VERSION_CONFLICT'); if (!pending) { submitted.current = null; command.current = crypto.randomUUID() }; setError(farmError(reason))
    } finally { lock.current = false; setBusy(false) }
  }
  if (!allowed) return null
  const selected = templates.find(template => template.template_id === templateId)
  return <section className="farm-section" aria-label="平台共享模板管理"><h2>平台共享模板</h2><p>由平台管理员维护，各公司只读选用。</p><fieldset disabled={busy || uncertain || loading} className="farm-form-grid"><label>共享模板名称<input aria-label="共享模板名称" value={name} onChange={event => setName(event.target.value)} /></label><label>共享模板类别<select aria-label="共享模板类别" value={category} onChange={event => setCategory(event.target.value)}>{Object.entries({ AQUACULTURE: '水产', POULTRY: '禽类', LIVESTOCK: '畜牧', CROP: '种植' }).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label><button type="button" className="secondary" onClick={() => { void save('create') }}>创建共享模板</button><label>编辑共享模板<select aria-label="编辑共享模板" value={templateId} onChange={event => setTemplateId(event.target.value)}><option value="">请选择</option>{templates.map(template => <option key={template.template_id} value={template.template_id}>{template.name} · 版本{template.current_version}</option>)}</select></label>{more && <button type="button" onClick={() => { void loadMore() }}>加载更多共享模板</button>}</fieldset>{selected && <fieldset className="farm-form-grid" disabled={busy || uncertain || loading || conflict}><legend>发布共享模板新版本</legend><label>字段分组（每行一个，按显示顺序）<textarea aria-label="共享模板分组" rows={3} value={sections} onChange={event => setSections(event.target.value)} /></label><label>字段（每行：编号,名称,类型,单位,是／否,分组）<textarea aria-label="共享模板字段" rows={6} value={fields} onChange={event => setFields(event.target.value)} /></label><p>类型：文本／数字／是或否／日期；分组可留空。</p><label>最少附件数量<input aria-label="共享模板最少附件数量" type="number" min={0} max={20} value={attachments} onChange={event => setAttachments(event.target.value)} /></label><button type="button" className="primary" onClick={() => { void save('publish') }}>发布共享模板新版本</button></fieldset>}{uncertain && <button type="button" className="primary" disabled={busy} onClick={() => { void save('publish') }}>用原操作重试共享模板保存</button>}{conflict && <button type="button" onClick={() => { setRefresh(value => value + 1) }}>重新读取共享模板版本</button>}{loading && <p role="status">正在读取共享模板…</p>}{notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}</section>
}

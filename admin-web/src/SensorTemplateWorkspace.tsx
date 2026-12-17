import { probeReferenceName } from './probeReference'
import { uiError } from './uiError'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { adminApi } from './api'
import { AssetDialog } from './AssetDialog'
import type { Gateway, ProtocolMetric, Station } from './types'
import type { SensorOutput, SensorTemplate } from './collectionConfig'
import SensorDocumentUploader from './SensorDocumentUploader'
import SensorReadProbe, { type ProbeSelection } from './SensorReadProbe'
import type { Connection } from './sensorOnboardingTask'
import './sensor-configuration.css'
import { Button, PageHeader, Select, Table, Textarea, TextField } from './design'

type Evidence = { evidence_id: string; kind: string; source_ref: string; sha256: string; locator: string; excerpt: string }
type Draft = { draft_id: string; revision: number; status: string; template_id: string; organization_id: string; manufacturer: string; model_name: string; source_ref: string; description: string; candidate: SensorTemplate | null; unresolved_issues: string[]; evidence: Evidence[]; sample_frames: Array<{ sample_id: string; block_id: string; raw_hex: string; source_evidence_id?: string | null }>; sample_preview?: Array<{ sample_id?: string; status: string; values?: Record<string, number>; reason_code?: string }> }
type Published = { organization_id: string; model_name: string; manufacturer: string; template: SensorTemplate }
type DraftSummary = Pick<Draft, 'draft_id' | 'organization_id' | 'manufacturer' | 'model_name' | 'status' | 'unresolved_issues'> & { created_at?: string }
type Catalog = { published: Published[]; drafts: DraftSummary[] }
export type { Draft, Published, Catalog }
type Block = SensorTemplate['blocks'][number]
type ReviewField = { label: string; value: string; page: number; source: string }
type RangeChoice = { channel_key: string; label: string; page: number; issue: string; options: Array<{ value: string; label: string; scale: number }> }
export function rangeOptions(value: unknown): RangeChoice[] {
  if (!value || typeof value !== 'object' || !('range_options' in value) || !Array.isArray(value.range_options)) return []
  return value.range_options.slice(0, 16).filter((item): item is RangeChoice => !!item && typeof item === 'object'
    && typeof item.channel_key === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/.test(item.channel_key)
    && typeof item.label === 'string' && item.label.length <= 128 && typeof item.issue === 'string' && item.issue.length <= 512
    && Number.isInteger(item.page) && item.page >= 1 && item.page <= 64 && Array.isArray(item.options) && item.options.length > 1 && item.options.length <= 16
    && item.options.every((option: { value?: unknown; label?: unknown; scale?: unknown }) => !!option && typeof option.value === 'string' && option.value.length <= 64 && typeof option.label === 'string' && option.label.length <= 128 && typeof option.scale === 'number' && Number.isFinite(option.scale) && option.scale > 0)
    && new Set(item.options.map((option: { value: string }) => option.value)).size === item.options.length)
}
export function reviewFields(value: unknown): ReviewField[] {
  if (!value || typeof value !== 'object' || !('review_fields' in value) || !Array.isArray(value.review_fields)) return []
  return value.review_fields.slice(0, 64).filter((item): item is ReviewField => !!item && typeof item === 'object' && typeof item.label === 'string' && typeof item.value === 'string' && typeof item.source === 'string' && Number.isInteger(item.page)).map(item => ({ label: item.label.slice(0, 128), value: item.value.slice(0, 512), page: item.page, source: item.source.slice(0, 512) }))
}
const id = () => crypto.randomUUID()
const hashText = async (text: string) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)))).map(n => n.toString(16).padStart(2, '0')).join('')
const describeError = (error: unknown) => {
  const code = error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
  if (/DRAFT_SAMPLE_REQUIRED|DRAFT_SAMPLE_BLOCK_MISSING/.test(code)) return '每个读取块都需要样例。请只读试采、采用样例并保存草稿后再发布。'
  if (/SAMPLE_FRAME|TEMPLATE_INVALID/.test(code)) return '样例或候选规则未通过校验。请核对原始报文 CRC、读取块、字节顺序与倍率，再试采并保存。'
  return /CONFLICT|VERSION/.test(code) ? '版本已变化，请刷新核对。未覆盖已发布模板。' : uiError(error, '操作未完成，请核对来源、指标定义及样例报文。')
}
// Only these exact, known parser reminders have a guided acknowledgment.
// Unknown issues (CRC, units, missing definitions, etc.) remain hard blockers.
const reviewReminders = new Set([
  '本地已预填候选读取规则，未调用模型；发布前须核对原文并用现场回复验证。',
  '只生成03/04读取候选；补偿设定值不作为实测指标，不执行改址、调零或标定。',
  '型号名称按上传文件名预填，须核对传感器实物铭牌。',
  '温度来源须现场核对：手动补偿时温度可能是设定值；确认自动补偿与实测来源后才接入为水温。',
])
export function usableTemplate(value: unknown): SensorTemplate | undefined {
  if (!value || typeof value !== 'object') return undefined
  const item = value as SensorTemplate
  if (typeof item.template_id !== 'string' || typeof item.source_ref !== 'string' || !Number.isInteger(item.version) || !Array.isArray(item.blocks) || !item.blocks.length || !Array.isArray(item.outputs)) return undefined
  if (!item.blocks.every(b => b && typeof b.block_id === 'string' && [b.function, b.start, b.count].every(Number.isInteger))) return undefined
  if (!item.outputs.every(o => o && ['channel_key','unit','block_id','data_type','byte_order'].every(k => typeof o[k as keyof SensorOutput] === 'string') && [o.metric_code,o.register_offset,o.scale,o.offset].every(v => typeof v === 'number' && Number.isFinite(v)) && typeof o.reject_negative === 'boolean')) return undefined
  return item
}

export default function SensorTemplateWorkspace({ station, metrics, roles, gateways = [], onConfigure }: { station?: Station; metrics: ProtocolMetric[]; roles: string[]; gateways?: Gateway[]; onConfigure?: (templateKey: string) => void }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [editor, setEditor] = useState<{ published?: Published; draft?: Draft } | null>(null)
  const scopeGeneration = useRef(0)
  const editorRequest = useRef(0)
  const permission = usePermissionCheck()
  const canEdit = adminApi.mode === 'api' && permission('/sensor-model-templates/drafts', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  useEffect(() => {
    let active = true; setError('')
    if (!station?.organizationId || adminApi.mode !== 'api') return
    adminApi.read<Catalog>(`/sensor-model-templates?organization_id=${encodeURIComponent(station.organizationId)}&summary=true`).then(value => { if (active) setCatalog(value) }).catch(reason => { if (active) setError(describeError(reason)) })
    return () => { active = false }
  }, [station?.organizationId, refresh])
  useEffect(() => { scopeGeneration.current++; editorRequest.current++; setCatalog(null); setEditor(null) }, [station?.organizationId])
  const published = catalog?.published.filter(p => p.organization_id === station?.organizationId) ?? []
  const drafts = catalog?.drafts.filter(d => d.organization_id === station?.organizationId && d.status === 'DRAFT') ?? []
  const openDraft = async (draftId: string) => {
    const generation = scopeGeneration.current; const request = ++editorRequest.current
    try { const value = await adminApi.read<Draft>(`/sensor-model-templates/drafts/${draftId}`); if (generation === scopeGeneration.current && request === editorRequest.current && value.organization_id === station?.organizationId) setEditor({ draft: value }) }
    catch (reason) { if (generation === scopeGeneration.current && request === editorRequest.current) setError(describeError(reason)) }
  }
  const editGeneration = scopeGeneration.current
  return <section className="page-section collection-workspace">
    <PageHeader title="传感器型号模板" description="上传说明书 → 核对候选和原文 → 现场只读试采 → 发布型号 → 选择盒子与测点 → 核对回执和入库。发布模板不等于完成现场标定。" actions={<Button onClick={() => setRefresh(v => v + 1)}>刷新模板</Button>} />
    {error && <p role="alert" className="form-error">{error}</p>}
    {station?.organizationId && <SensorDocumentUploader key={station.organizationId} organizationId={station.organizationId} canEdit={canEdit} onParsed={() => setRefresh(v => v + 1)} onDraft={draftId => { void openDraft(draftId) }} />}
    <div className="collection-heading"><h2>已发布型号</h2><Button variant="primary" disabled={!canEdit || !catalog || !station?.organizationId} onClick={() => { editorRequest.current++; setEditor({}) }}>手工建立模板</Button></div>
    <Table caption="已发布型号" rows={published} rowKey={item => `${item.template.template_id}:${item.template.version}`} emptyText="暂无已发布型号" columns={[
{ key: 'c0', title: '厂家 / 型号', minWidth: 200, render: item => <>{item.manufacturer} / {item.model_name}</> },
{ key: 'c1', title: '版本', minWidth: 100, render: item => <>{item.template.version}</> },
{ key: 'c2', title: '采集指标', minWidth: 240, render: item => <>{item.template.outputs.map(o => `${metrics.find(m => Number(m.code) === o.metric_code)?.name ?? o.channel_key} (${o.unit})`).join('、')}</> },
{ key: 'c3', title: '操作', minWidth: 240, render: item => <><Button disabled={!canEdit} onClick={() => { editorRequest.current++; setEditor({ published: item }) }}>建立新版本</Button> {onConfigure && <Button disabled={!canEdit} onClick={() => onConfigure(`${item.template.template_id}:${item.template.version}`)}>配置到盒子</Button>}</> }
]} />
    <h2 className="collection-heading">待核对草稿</h2>{drafts.map(draft => <div className="mutation-panel" key={draft.draft_id}><strong>{draft.manufacturer} / {draft.model_name}</strong><p>{draft.unresolved_issues.length ? `有 ${draft.unresolved_issues.length} 项待解决问题` : '等待来源与样例确认'}</p><Button disabled={!canEdit} onClick={() => { void openDraft(draft.draft_id) }}>核对草稿</Button></div>)}
    {catalog && !published.length && !drafts.length && <p>暂无模板。可先根据说明书填写寄存器表，再用一条实际回复验证。</p>}
    {editor && station?.organizationId && <TemplateEditor key={editor.draft?.draft_id ?? `${editor.published?.template.template_id ?? 'new'}:${editor.published?.template.version ?? 0}`} organizationId={station.organizationId} metrics={metrics} gateways={gateways.filter(g => g.id && g.stationCode === station.code)} draft={editor.draft} published={editor.published} onClose={() => { editorRequest.current++; setEditor(null) }} onDone={() => { if (scopeGeneration.current !== editGeneration) return; editorRequest.current++; setEditor(null); setRefresh(v => v + 1) }} onPublished={value => { if (scopeGeneration.current !== editGeneration) return; editorRequest.current++; setEditor(null); setRefresh(v => v + 1); onConfigure?.(value) }} />}
  </section>
}

function issueLines(value: string) { return value.split(/\r?\n/).map(line => line.trim()).filter(line => line && line !== '无') }

/** 上传说明书、系统自带型号的出处是自动编号，没有人写的字。 */
export const isAutoSource = (source: string) => /^(?:sensor-document(?:-batch)?|manual-sha256):[0-9a-f-]+$/.test(source)
export const SOURCE_WARNING = '所有公司都看得到，别写公司名和盒子编号'

/** title 是返回按钮的字。 */
function InlineReview({ children, title, onClose }: { children: ReactNode; title: string; onClose: () => void }) { return <div className="onboarding-review"><Button variant="text" onClick={onClose}>{title}</Button>{children}</div> }

export function TemplateEditor({ organizationId, metrics, gateways, published, draft, onClose, onDone, onPublished, inline = false, backLabel = '返回说明书与型号选择', publishLabel = '确认读数并继续接入', connection, onSavedDraft }: { organizationId: string; metrics: ProtocolMetric[]; gateways: Gateway[]; published?: Published; draft?: Draft; onClose: () => void; onDone: () => void; onPublished: (templateKey: string) => void; inline?: boolean; /** 只用于 inline */ backLabel?: string; publishLabel?: string; connection?: Connection; onSavedDraft?: (draft: Draft) => void }) {
  const base = usableTemplate(draft?.candidate) ?? published?.template
  const templateId = useRef(base?.template_id ?? draft?.template_id ?? id())
  const [manufacturer, setManufacturer] = useState(draft?.manufacturer ?? published?.manufacturer ?? '')
  const [modelName, setModelName] = useState(draft?.model_name ?? published?.model_name ?? '')
  const [source, setSource] = useState(draft?.source_ref ?? base?.source_ref ?? '')
  // 手填的出处放在折叠区外面，公开前看得到；上传说明书的是自动编号，留在协议字段里
  const handSource = useRef(inline && !isAutoSource(source)).current
  const [evidence, setEvidence] = useState(draft?.evidence.find(item => item.kind === 'MANUAL' && item.locator === '操作人核对记录')?.excerpt ?? draft?.evidence.find(item => item.kind === 'MANUAL')?.excerpt ?? '')
  const [issues, setIssues] = useState(issueLines(draft?.unresolved_issues.join('\n') ?? '').join('\n'))
  const activeIssues = issueLines(issues)
  const reminders = useRef((draft?.unresolved_issues ?? []).filter(issue => reviewReminders.has(issue))).current
  const acknowledge = (issue: string, checked: boolean) => {
    edit()
    setIssues(current => [...new Set([...issueLines(current).filter(v => v !== issue), ...(checked ? [] : [issue])])].filter(Boolean).join('\n'))
    const record = `已人工核对：${issue}`
    setEvidence(current => [...current.split('\n').filter(v => v !== record), ...(checked ? [record] : [])].filter(Boolean).join('\n'))
  }
  const [blocks, setBlocks] = useState<Block[]>(base?.blocks ?? [{ block_id: 'read-1', function: 3, start: 0, count: 2 }])
  const [outputs, setOutputs] = useState<SensorOutput[]>(base?.outputs ?? [])
  const ranges = rangeOptions(draft?.candidate).filter(range => outputs.some(output => output.channel_key === range.channel_key))
  const [rangeSelections, setRangeSelections] = useState<Record<string, string>>({})
  const pendingRanges = ranges.filter(range => !range.options.some(option => option.value === rangeSelections[range.channel_key]
    && outputs.find(output => output.channel_key === range.channel_key)?.scale === option.scale))
  const selectRange = (range: RangeChoice, value: string) => {
    const option = range.options.find(item => item.value === value)
    edit()
    setRangeSelections(current => ({ ...current, [range.channel_key]: option?.value ?? '' }))
    setOutputs(current => current.map(output => output.channel_key === range.channel_key ? { ...output, scale: option?.scale ?? 0 } : output))
    setIssues(current => [...new Set([...issueLines(current).filter(issue => issue !== range.issue), ...(option ? [] : [range.issue])])].filter(Boolean).join('\n'))
    const prefix = `实物量程选择（${range.label}）：`
    setEvidence(current => [...current.split('\n').filter(line => !line.startsWith(prefix)), `${prefix}${option?.label ?? '待确认'}；只确认解码倍率，不代表完成标定。`].filter(Boolean).join('\n'))
    // A previous frame/preview must be reviewed again under the new scale.
    setSamples({}); setSampleSources({})
  }
  const [protocolOpen, setProtocolOpen] = useState(!inline || !draft)
  const recognized = reviewFields(draft?.candidate)
  const [samples, setSamples] = useState<Record<string, string>>(Object.fromEntries((draft?.sample_frames ?? []).map(s => [s.block_id, s.raw_hex])))
  const [sampleSources, setSampleSources] = useState<Record<string, string>>(Object.fromEntries((draft?.sample_frames ?? []).filter(s => s.source_evidence_id).map(s => [s.block_id, s.source_evidence_id!])))
  const [probeEvidence, setProbeEvidence] = useState<Evidence[]>([])
  const [sourceTypes, setSourceTypes] = useState<Record<string, string>>({})
  const [sourcePages, setSourcePages] = useState<Record<string, number>>({})
  const [openSource, setOpenSource] = useState('')
  const [saved, setSaved] = useState<Draft | null>(draft ?? null)
  const [dirty, setDirty] = useState(!draft || draft.unresolved_issues.some(issue => issue.trim() === '无'))
  const [confirmed, setConfirmed] = useState(false)
  const [discardConfirmed, setDiscardConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const nonce = useRef(id())
  const evidenceId = useRef(id())
  const locked = useRef(false)
  const editorAlive = useRef(true)
  const editorScope = organizationId + ':' + (draft?.draft_id ?? templateId.current)
  const currentScope = useRef(editorScope)
  currentScope.current = editorScope
  useEffect(() => { editorAlive.current = true; return () => { editorAlive.current = false } }, [])
  const edit = () => { setDirty(true); setConfirmed(false); nonce.current = id(); evidenceId.current = id() }
  const version = draft?.candidate?.version ?? (published ? published.template.version + 1 : 1)
  const captureProbe = async (probe: ProbeSelection, blockId: string) => {
    if (locked.current) throw new Error('REVIEW_BUSY')
    locked.current = true; setBusy(true)
    try {
      const evidence_id = id()
      const digest = await hashText(probe.raw)
      const observed = probe.observedAtMs === null ? '采样时间待核对' : new Date(probe.observedAtMs).toISOString()
      const locator = `盒子 ${probe.gatewayId} · 总线 ${probe.busId} · 地址 ${probe.address} · ${observed}`.slice(0, 256)
      edit()
      setProbeEvidence(current => [...current, { evidence_id, kind: 'RAW_FRAME', source_ref: `diagnostic-read:${probe.requestId}`, sha256: digest, locator, excerpt: probe.raw }])
      setSampleSources(current => ({ ...current, [blockId]: evidence_id }))
      setSamples(current => ({ ...current, [blockId]: probe.raw }))
    } finally { locked.current = false; setBusy(false) }
  }
  const saveDraft = async () => {
    if (locked.current) return
    const scope = currentScope.current
    locked.current = true; setBusy(true); setError('')
    try {
      // Evidence is append-only in both the API and database. Keep earlier
      // operator reviews as well as uploaded source evidence when adding the
      // next review note; removing a prior note rejects the whole edit.
      const retained = saved?.evidence ?? draft?.evidence ?? []
      const payload = { organization_id: organizationId, template_id: templateId.current, manufacturer, model_name: modelName, source_ref: source,
        candidate: { template_id: templateId.current, version, source_ref: source, blocks, outputs, ...(pendingRanges.length ? { range_options: ranges } : {}) },
        evidence: [...retained, ...probeEvidence, { evidence_id: evidenceId.current, kind: 'MANUAL', source_ref: source, sha256: await hashText(evidence), locator: '操作人核对记录', excerpt: evidence }],
        unresolved_issues: [...new Set([...activeIssues, ...pendingRanges.map(range => range.issue)])],
        sample_frames: blocks.filter(b => samples[b.block_id]?.trim()).map(b => ({ sample_id: `sample-${b.block_id}`, block_id: b.block_id, raw_hex: samples[b.block_id], ...(sampleSources[b.block_id] ? { source_evidence_id: sampleSources[b.block_id] } : {}) })) }
      if (!editorAlive.current || currentScope.current !== scope) return
      const result = saved
        ? await adminApi.mutate<Draft>(`/sensor-model-templates/drafts/${saved.draft_id}`, 'PATCH', { ...payload, expected_revision: saved.revision }, { idempotencyKey: nonce.current })
        : await adminApi.mutate<Draft>('/sensor-model-templates/drafts', 'POST', payload, { idempotencyKey: nonce.current })
      if (!editorAlive.current || currentScope.current !== scope) return
      setSaved(result); setProbeEvidence([]); setDirty(false); setConfirmed(false); onSavedDraft?.(result)
      return result
    } catch (reason) { setError(describeError(reason)) } finally { locked.current = false; setBusy(false) }
  }
  const publish = async () => {
    if (locked.current || pendingRanges.length || activeIssues.length || (!inline && (dirty || !confirmed))) return
    const scope = currentScope.current
    const current = inline && dirty ? await saveDraft() : saved
    if (!current || !editorAlive.current || currentScope.current !== scope) return
    const validated = blocks.every(block => current.sample_frames.some(frame => frame.block_id === block.block_id
      && current.sample_preview?.some(preview => preview.sample_id === frame.sample_id && preview.status === 'DECODED')))
    if (!validated) { setError('样例校验未通过，请核对试采结果。'); return }
    locked.current = true; setBusy(true); setError('')
    try { const result = await adminApi.mutate<{ template_id: string; version: number }>(`/sensor-model-templates/drafts/${current.draft_id}/publish`, 'POST', { expected_revision: current.revision, confirmed: true }, { idempotencyKey: nonce.current + '-publish' }); if (editorAlive.current && currentScope.current === scope) onPublished(`${result.template_id}:${result.version}`) }
    catch (reason) { setError(describeError(reason)) } finally { locked.current = false; setBusy(false) }
  }
  const discard = async () => {
    if (!saved || saved.status !== 'DRAFT' || !discardConfirmed || locked.current) return
    locked.current = true; setBusy(true); setError('')
    try {
      await adminApi.mutate(`/sensor-model-templates/drafts/${saved.draft_id}/discard`, 'POST', { expected_revision: saved.revision, confirmed: true }, { idempotencyKey: nonce.current + '-discard' })
      onDone()
    } catch (reason) { setError(describeError(reason)) } finally { locked.current = false; setBusy(false) }
  }
  const blockChange = (index: number, field: keyof Block, value: number) => setBlocks(current => current.map((b, n) => n === index ? { ...b, [field]: value } : b))
  const outputChange = (index: number, patch: Partial<SensorOutput>) => setOutputs(current => current.map((o, n) => n === index ? { ...o, ...patch } : o))
  const sourceDocuments = [...new Set([draft?.source_ref, ...(draft?.evidence ?? []).map(item => item.source_ref)]
    .filter((value): value is string => typeof value === 'string' && /^sensor-document:[0-9a-f-]{36}$/.test(value)))]
  const sourceIds = sourceDocuments.join('|')
  useEffect(() => {
    let active = true
    for (const reference of sourceIds.split('|').filter(Boolean)) {
      const documentId = reference.slice('sensor-document:'.length)
      void adminApi.read<{ media_type: string }>(`/sensor-documents/${documentId}`).then(value => {
        if (active) setSourceTypes(current => ({ ...current, [reference]: value.media_type }))
      }).catch(() => { /* The download link remains available if preview metadata cannot load. */ })
    }
    return () => { active = false }
  }, [sourceIds])
  const Wrapper = inline ? InlineReview : AssetDialog
  const unresolvedVariants = outputs.filter(output => output.metric_code === 0 && output.channel_key.startsWith('weather_variant_'))
  const outputLabel = (output: SensorOutput) => {
    const metric = metrics.find(m => Number(m.code) === output.metric_code)
    if (metric) return metric.name
    if (output.metric_code === 0) {
      const block = blocks.find(b => b.block_id === output.block_id)
      return `${output.channel_key.startsWith('weather_variant_') ? 'PM／CO₂选配待确认' : '待选择指标'}${block ? `（寄存器 ${block.start + output.register_offset}）` : ''}`
    }
    return `指标 ${output.metric_code}`
  }
  const samplesReady = !!saved && blocks.every(block => saved.sample_frames.some(frame => frame.block_id === block.block_id && saved.sample_preview?.some(preview => preview.sample_id === frame.sample_id && preview.status === 'DECODED')))
  const canFinishInline = !pendingRanges.length && !activeIssues.length && blocks.every(block => samples[block.block_id]?.trim())
    && (dirty ? !!manufacturer.trim() && !!modelName.trim() && !!source.trim() && !!evidence.trim() : samplesReady)
  const hardIssues = activeIssues.filter(issue => issue && !reviewReminders.has(issue) && !ranges.some(range => range.issue === issue))
  const publishBlocker = busy ? '正在处理，请等待结果。' : inline && canFinishInline ? '' : pendingRanges.length ? '先确认实物量程；不知道时请保存草稿并向厂家核实，不会猜测倍率。' : activeIssues.length ? '仍有待解决问题；请完成上面的人工核对，实际协议错误需在协议字段中修正。' : dirty && (!manufacturer.trim() || !modelName.trim() || !source.trim() || !evidence.trim()) ? '补齐厂家、型号、来源和操作人核对依据，再保存草稿。' : dirty ? '先保存修改，再核对样例解码结果。' : !saved ? '先保存草稿。' : !samplesReady ? '尚无通过校验的完整样例。请为每个读取块只读试采、采用样例并保存草稿。' : !confirmed ? '确认已核对协议、倍率和样例后才可发布。' : ''
  return <Wrapper title={inline ? backLabel : '核对传感器读取模板'} onClose={() => { if (!busy && (!inline || !dirty || window.confirm('有未保存的核对修改。返回会放弃这些修改，已保存的草稿和原文仍保留。确定返回？'))) onClose() }}>
    {inline ? <section className="onboarding-result" aria-label="当前识别结果"><h2>{modelName || '型号待确认'}</h2><p>{outputs.length ? `已整理 ${outputs.length} 个测量指标，请先核对以下指标。` : '尚未生成完整指标规则。请对照原文补齐，不会自动发布。'}</p>{outputs.length > 0 && <ul>{outputs.map(output => <li key={output.channel_key}>{outputLabel(output)}{output.unit && `（${output.unit}）`}</li>)}</ul>}{hardIssues.length > 0 && <div role="alert"><strong>需修正 {hardIssues.length} 项协议问题</strong><ul>{hardIssues.map((issue, index) => <li key={index}>{issue}</li>)}</ul><Button onClick={() => setProtocolOpen(true)}>查看需修正字段</Button></div>}</section> : <p className="boundary-note">报文地址从 0 开始，不是说明书的 40001 编号。新版本不会重新解释旧采样。</p>}
    {inline && <fieldset className="collection-fields" disabled={busy} onChange={edit}><legend>核对实物信息</legend><TextField label="厂家" value={manufacturer} maxLength={128} onChange={e => setManufacturer(e.target.value)} /><TextField label="型号" value={modelName} maxLength={128} onChange={e => setModelName(e.target.value)} />{handSource && <TextField label="资料出处" value={source} maxLength={512} onChange={e => setSource(e.target.value)} placeholder="例如：USR-SS010-TH 说明书第2页" hint={SOURCE_WARNING} />}<Textarea label="原文摘录与核对依据" value={evidence} maxLength={2048} onChange={e => setEvidence(e.target.value)} placeholder="可填写核对依据；下方勾选项也会自动保留人工确认记录" /></fieldset>}
    {reminders.length > 0 && <section className="onboarding-review-checks" aria-label="人工核对清单"><h2>请逐项确认</h2><p>这些是人工核对项，不需要进入协议详情删除文字。勾选会保留核对记录；量程与样例校验仍须通过。</p>{reminders.map(issue => <label className="confirm-line" key={issue}><input type="checkbox" disabled={busy} checked={!activeIssues.includes(issue)} onChange={e => acknowledge(issue, e.target.checked)} />{issue}</label>)}</section>}
    {ranges.length > 0 && <section className="boundary-note" aria-label="实物量程核对"><h2>先确认这只探头的量程</h2><p>同一份说明书包含多个量程。按铭牌或厂家确认选择，系统自动填写倍率；这里不会修改探头硬件量程、地址或标定。</p>{ranges.map(range => {
      const selected = range.options.find(option => option.value === rangeSelections[range.channel_key] && outputs.find(output => output.channel_key === range.channel_key)?.scale === option.scale)
      return <div key={range.channel_key}><Select label={range.label} disabled={busy} value={selected?.value ?? ''} onChange={event => selectRange(range, event.target.value)} placeholder="尚未确认，请选择" options={range.options.map(option => ({ value: option.value, label: option.label }))} />{selected ? <p role="status">已选择 {selected.label}，解码倍率为 {selected.scale}；请继续核对现场试采结果。</p> : <p role="status">量程待确认，暂停试采解码和发布。可先保存草稿，不要按当前读数反推量程。</p>}<small>依据：说明书第 {range.page} 页寄存器说明。</small></div>
    })}</section>}
    {unresolvedVariants.length > 0 && <section className="boundary-note" aria-label="气象选配待确认"><strong>{unresolvedVariants.length} 项 PM／CO₂ 选配尚未确定</strong><p>同一寄存器在不同型号上可能代表不同模块。按实物选择平台指标和单位；没有购买的模块请移除，不把它们同时当作 PM 和 CO₂ 发布。</p><Button disabled={busy} onClick={() => setProtocolOpen(true)}>核对选配指标</Button></section>}
    {sourceDocuments.map((reference, index) => {
      const documentId = reference.slice('sensor-document:'.length)
      const contentUrl = `/api/iot/admin/v1/sensor-documents/${documentId}/content`
      const mediaType = sourceTypes[reference]
      const page = sourcePages[reference] ?? 1
      return <details key={reference} open={openSource === reference} onToggle={event => setOpenSource(event.currentTarget.open ? reference : '')}>
        <summary>查看原始说明书资料 {index + 1}</summary>
        <a href={contentUrl} target="_blank" rel="noreferrer">下载原始说明书</a>
        {openSource === reference && mediaType === 'application/pdf' && <div className="sensor-source-preview"><TextField label="PDF 来源页码（1–64）" type="number" min={1} max={64} value={page} onChange={event => { const value = Number(event.target.value); if (Number.isInteger(value) && value >= 1 && value <= 64) setSourcePages(current => ({ ...current, [reference]: value })) }} /><img className="sensor-source-image" src={`/api/iot/admin/v1/sensor-documents/${documentId}/preview-page/${page}`} alt={`PDF 说明书第 ${page} 页，本地渲染；请与候选字段核对`} /><p>PDF 在服务端本地渲染为图片，仅用于核对；原文件不会因为预览而发送给模型。</p></div>}
        {openSource === reference && mediaType?.startsWith('image/') && <img className="sensor-source-image" src={contentUrl} alt={`说明书图片资料${index + 1}，请核对原文`} />}
        {openSource === reference && mediaType === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' && <div className="boundary-note"><p>DOCX 无可靠物理页码，以下按文档顺序展示已提取的原文；版式请下载原件核对。</p>{draft?.evidence.filter(item => item.source_ref === reference).slice(0, 12).map(item => <p key={item.evidence_id}>{item.excerpt}</p>)}</div>}
        {openSource === reference && !mediaType && <p>正在读取原文类型；仍可下载原件核对。</p>}
      </details>
    })}
    {draft?.candidate && !usableTemplate(draft.candidate) && <p role="alert" className="boundary-note">识别字段尚不完整，未直接套用为读取规则。请根据原文补齐下面的字段；原候选内容仍保留在草稿记录中。</p>}
    {recognized.length > 0 && <section aria-label="本地识别信息"><h2>从说明书整理的信息</h2><p>以下是原文候选信息，不是已发布配置。请对照来源，在下面的采集规则中修改、增加或移除指标。</p><div className="table-frame"><table><thead><tr><th>信息项</th><th>识别内容</th><th>来源</th></tr></thead><tbody>{recognized.map((field, index) => <tr key={index}><td>{field.label}</td><td>{field.value}</td><td><details><summary>来源位置 {field.page}</summary>{field.source}</details>{sourceDocuments.length === 1 && sourceTypes[sourceDocuments[0]] === 'application/pdf' && <Button variant="text" onClick={() => { setSourcePages(current => ({ ...current, [sourceDocuments[0]]: field.page })); setOpenSource(sourceDocuments[0]) }}>查看 PDF 第 {field.page} 页</Button>}</td></tr>)}</tbody></table></div></section>}
    {!!draft?.evidence.length && <details><summary>查看保留的原文摘录</summary>{draft.evidence.map((item, index) => <p key={item.evidence_id ?? index}>{item.excerpt}</p>)}</details>}
    <details open={protocolOpen} onToggle={event => setProtocolOpen(event.currentTarget.open)}><summary>核对和修改协议字段</summary><p>寄存器起始地址为零基地址；它不是探头的 RS485 通信地址。</p><fieldset className="collection-fields" disabled={busy} onChange={edit}>
      {!inline && <><TextField label="厂家" value={manufacturer} maxLength={128} onChange={e => setManufacturer(e.target.value)} />
      <TextField label="型号" value={modelName} maxLength={128} onChange={e => setModelName(e.target.value)} /></>}
      {!handSource && <TextField label="说明书来源与页码" value={source} maxLength={512} onChange={e => setSource(e.target.value)} placeholder="例如：USR-SS010-TH 说明书第2页" hint={SOURCE_WARNING} />}
      {!inline && <Textarea label="原文摘录与核对依据" value={evidence} maxLength={2048} onChange={e => setEvidence(e.target.value)} />}
      {blocks.map((block, index) => <fieldset key={block.block_id}><legend>读取块 {index + 1}</legend><Select label="功能码" value={String(block.function)} onChange={e => blockChange(index, 'function', Number(e.target.value))} options={[{ value: '3', label: '03 读取保持寄存器' }, { value: '4', label: '04 读取输入寄存器' }]} /><TextField label="寄存器起始位置（零基）" type="number" min={0} max={65535} value={block.start} onChange={e => blockChange(index, 'start', Number(e.target.value))} /><TextField label="寄存器数量" type="number" min={1} max={125} value={block.count} onChange={e => blockChange(index, 'count', Number(e.target.value))} /><TextField label="完整原始回复（含地址与CRC）" value={samples[block.block_id] ?? ''} maxLength={512} onChange={e => { edit(); setSamples(current => ({ ...current, [block.block_id]: e.target.value })); setSampleSources(current => { const next = { ...current }; delete next[block.block_id]; return next }) }} placeholder="01 03 04 …" />{!inline && <SensorReadProbe block={block} gateways={gateways} candidate={{ template_id: templateId.current, version, source_ref: source, blocks, outputs }} metrics={metrics} disabledReason={pendingRanges.length ? '先确认实物量程，再检测连接与解码。' : undefined} onFrame={probe => { void captureProbe(probe, block.block_id) }} />}</fieldset>)}
      <Button type="button" disabled={blocks.length >= 32} onClick={() => { edit(); setBlocks(current => [...current, { block_id: `read-${current.length + 1}`, function: 3, start: 0, count: 1 }]) }}>增加读取块</Button>
      {outputs.map((output, index) => <fieldset key={output.channel_key}><legend>测量指标 {index + 1} · {outputLabel(output)}</legend><Select label="平台指标" value={String(output.metric_code)} onChange={e => { const metric = metrics.find(m => m.code === e.target.value); outputChange(index, { metric_code: Number(e.target.value), unit: metric?.unit ?? '' }) }} options={[{ value: '0', label: '请选择指标' }, ...metrics.map(metric => ({ value: String(metric.code), label: `${metric.name}（${metric.unit}）` }))]} />
        <Select label="读取块" value={output.block_id} onChange={e => outputChange(index, { block_id: e.target.value })} options={blocks.map((b, n) => ({ value: b.block_id, label: `读取块 ${n + 1}` }))} /><TextField label="块内寄存器偏移" type="number" min={0} max={124} value={output.register_offset} onChange={e => outputChange(index, { register_offset: Number(e.target.value) })} />
        <Select label="数值类型" value={output.data_type} onChange={e => outputChange(index, { data_type: e.target.value, byte_order: e.target.value.endsWith('16') ? 'AB' : 'ABCD' })} options={[['u16','16位无符号整数'],['s16','16位有符号整数'],['u32','32位无符号整数'],['s32','32位有符号整数'],['f32','32位浮点数']].map(([value, label]) => ({ value, label }))} />
        <Select label="字节顺序" value={output.byte_order} onChange={e => outputChange(index, { byte_order: e.target.value })} options={(output.data_type.endsWith('16') ? ['AB','BA'] : ['ABCD','BADC','CDAB','DCBA']).map(value => ({ value, label: value }))} />
        <TextField label="倍率" type="number" step="any" value={output.scale} onChange={e => outputChange(index, { scale: Number(e.target.value) })} /><TextField label="偏移量" type="number" step="any" value={output.offset} onChange={e => outputChange(index, { offset: Number(e.target.value) })} /><label><input type="checkbox" checked={output.reject_negative} onChange={e => outputChange(index, { reject_negative: e.target.checked })} />拒绝负值（平台过滤策略，请按指标用途确认）</label><Button variant="text" type="button" onClick={() => { edit(); setOutputs(current => current.filter((_, n) => n !== index)) }}>移除此指标</Button>
      </fieldset>)}
      <Button type="button" disabled={outputs.length >= 64} onClick={() => { edit(); setOutputs(current => [...current, { channel_key: `channel-${id()}`, metric_code: 0, unit: '', block_id: blocks[0].block_id, register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 1, offset: 0, reject_negative: false }]) }}>增加测量指标</Button>
      <Textarea label="尚未解决的问题（一行一项）" value={issues} maxLength={4000} onChange={e => setIssues(e.target.value)} placeholder="有待处理问题时填写；已全部解决则留空" />
    </fieldset></details>
    {inline && <section className="onboarding-detection"><h2>检测连接，核对实际读数</h2><p>只读试采不会改探头地址，也不会开始正式采集。协议字段正确后，获取样例并保存草稿。</p>{blocks.map(block => <SensorReadProbe key={block.block_id} block={block} gateways={gateways} connection={connection} candidate={{ template_id: templateId.current, version, source_ref: source, blocks, outputs }} metrics={metrics} disabledReason={pendingRanges.length ? '先确认实物量程，再检测连接与解码。' : undefined} onFrame={probe => captureProbe(probe, block.block_id)} />)}</section>}
    {saved && !dirty && <><p role="status">草稿已保存，尚未发布。版本 {saved.revision}。</p>{saved.sample_preview && <section className="boundary-note"><strong>样例报文解码预览（不是实时采样）</strong>{saved.sample_preview.map((sample, index) => <p key={sample.sample_id ?? index}>{sample.status === 'DECODED' ? Object.entries(sample.values ?? {}).map(([channel, value]) => { const output = outputs.find(item => item.channel_key === channel); return `${probeReferenceName(output?.metric_code, 'DEVICE') ?? metrics.find(metric => Number(metric.code) === output?.metric_code)?.name ?? channel}：${value} ${output?.unit ?? ''}` }).join('；') : `样例未通过校验：${sample.reason_code ?? '待补齐'}`}</p>)}</section>}</>}{error && <p role="alert" className="form-error">{error}</p>}
    {!inline && <label className="confirm-line"><input type="checkbox" disabled={busy || dirty || !saved || !samplesReady || pendingRanges.length > 0 || !!activeIssues.length} checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />我已核对原文、地址、单位、倍率和样例；知道发布不代表完成现场标定。</label>}
    {saved?.status === 'DRAFT' && <details><summary>不再使用这份草稿</summary><p>作废后不能继续编辑或发布；原文、证据与历史记录保留，不影响已经发布的设备配置。</p><label><input type="checkbox" disabled={busy} checked={discardConfirmed} onChange={e => setDiscardConfirmed(e.target.checked)} />确认作废当前草稿，放弃未保存的修改</label><Button disabled={busy || !discardConfirmed} onClick={() => { void discard() }}>作废草稿</Button></details>}
    <div className="mutation-footer"><Button disabled={busy || !dirty || !manufacturer.trim() || !modelName.trim() || !source.trim() || !evidence.trim()} onClick={() => { void saveDraft() }}>{busy ? '正在处理…' : '保存草稿'}</Button><Button variant="primary" disabled={busy || (inline ? !canFinishInline : dirty || !saved || !samplesReady || !confirmed || pendingRanges.length > 0 || !!activeIssues.length)} onClick={() => { void publish() }}>{inline ? publishLabel : '确认并发布模板'}</Button></div>
    {publishBlocker && <p className="help" role="status">下一步：{publishBlocker}</p>}
  </Wrapper>
}

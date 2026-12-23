// 探头型号：公司提的在最上面，中间是平台名单，下面是各公司自己加的，没核对完的草稿收在最后。
import { useEffect, useRef, useState, type SyntheticEvent } from 'react'
import { pickCompany, rememberedCompany, switchCompany, useMyCompanies, useSelectedCompanyId, useUnsavedGuard } from '../companySelection'
import { Button, EmptyState, ErrorState, ListFrame, Loading, PageHeader, Pill, Select, Table, useListView } from '../design'
import { day, when } from '../devices/box/Line'
import { DialogForm } from '../devices/dialogs/shared'
import { devicesApi, type ModelRequest, type PlatformModel } from '../devices/devices.api'
import { plainError } from '../pondBoard/api'
import type { ProtocolMetric } from '../types'
import { useCommand } from '../useCommand'
import { AddToList, EditModel } from './ModelForm'
import { NewModel, type NewModelStart } from './NewModel'
import { draftGroups, draftName, measures, modelKey, modelText, readCatalog, readMetrics, USE_KINDS, type CompanyCatalog, type CompanyModel } from './ops.api'
import { knownMaker } from '../SensorTemplateWorkspace'
import './ops.css'

type Loaded = { models: PlatformModel[]; requests: ModelRequest[]; metrics: ProtocolMetric[] }
type Opened = { kind: 'REQUEST'; request: ModelRequest } | { kind: 'EDIT'; model: PlatformModel } | { kind: 'ADD'; model: CompanyModel }

/** userId：用来记住这个人上次选的公司。 */
export function ProbeModels({ userId }: { userId?: string }) {
  const mine = useMyCompanies(), selected = useSelectedCompanyId()
  const org = pickCompany(mine.companies, selected, rememberedCompany(userId))
  const [data, setData] = useState<Loaded | null>(null), [error, setError] = useState(''), [revision, setRevision] = useState(0)
  const [starting, setStarting] = useState<NewModelStart | null>(null), [opened, setOpened] = useState<Opened | null>(null), [notice, setNotice] = useState('')
  const metrics = useRef<ProtocolMetric[] | null>(null), draftView = useRef<DraftView>({ org: '', open: new Set(), last: null })
  useEffect(() => {
    let live = true
    setError('')
    void Promise.all([devicesApi.platformModels(), devicesApi.modelRequests('OPEN'), metrics.current ?? readMetrics()]).then(([models, requests, names]) => {
      metrics.current = names
      if (live) setData({ models: models.items, requests: requests.items, metrics: names })
    }, reason => { if (live) setError(plainError(reason, '探头型号没有读取成功。')) })
    return () => { live = false }
  }, [revision])
  const list = useListView(data?.models, {
    id: 'probe.models', text: row => [row.display_name, row.model_name, row.manufacturer, measures(row.template, data!.metrics)],
    filters: {
      use: { all: '全部用处', kind: 'chips', of: row => row.use_kind, options: Object.entries(USE_KINDS).map(([value, label]) => ({ value, label })) },
      status: { all: '全部状态', of: row => row.status, options: [{ value: 'LISTED', label: '公司能选' }, { value: 'HIDDEN', label: '公司选不到' }] },
    },
    sorts: { name: { label: '测什么', of: row => row.display_name }, model: { label: '型号', of: row => row.model_name }, in_use: { label: '在用', of: row => row.in_use, first: 'desc' } },
  })
  const reload = () => setRevision(value => value + 1)
  const done = (message = '') => { setOpened(null); setStarting(null); setNotice(message); reload() }
  // 被拒绝过的多半是名单已经变了
  const close = (failed?: boolean) => { setOpened(null); if (failed) reload() }
  const begin = (start: NewModelStart) => { setOpened(null); setNotice(''); setStarting(start) }
  const open = (value: Opened) => { setNotice(''); setOpened(value) }

  if (starting && data) return <NewModel start={starting} companies={mine.companies} metrics={data.metrics} models={data.models} onCompany={id => { switchCompany(id, userId) }} onClose={done} />
  return <section className="devices ops">
    <PageHeader title="探头型号" actions={data && org && <Button variant="primary" onClick={() => begin({ org })}>新增型号</Button>} />
    {notice && <p role="status" className="ops-notice">{notice}</p>}
    {error && <ErrorState message={error} onRetry={reload} />}
    {!data ? !error && <Loading /> : <>
      {data.requests.length > 0 && <section className="devices-section" aria-label="公司提的型号"><h2>公司提的型号 <span className="devices-muted ds-num">{data.requests.length}</span></h2>
        <ul className="devices-card">{data.requests.map(item => <li key={item.request_id} className="devices-row">
          <div className="ops-model"><strong>{item.model_name}</strong>{item.manufacturer && <span className="devices-muted">{item.manufacturer}</span>}</div>
          <div className="ops-model">{item.note && <span>{item.note}</span>}<span className="devices-muted">{[item.organization.name, item.requested_by_name, day(item.created_at)].filter(Boolean).join(' / ')}</span></div>
          <Button size="sm" variant="primary" className="devices-row__action" aria-label={`处理：${item.model_name}`} onClick={() => open({ kind: 'REQUEST', request: item })}>处理</Button>
        </li>)}</ul></section>}
      <ListFrame list={list} label="平台型号" unit="种" search="名字、型号、厂家、能测的项目"><Table<PlatformModel> caption="平台名单" rows={list.rows} list={list} rowKey={modelKey} emptyText="平台名单里还没有型号" columns={[
        { key: 'name', title: '测什么', minWidth: 150, render: row => <div className="ops-model"><strong>{row.display_name}</strong>{row.status === 'HIDDEN' && <span><Pill>公司选不到</Pill></span>}</div> },
        { key: 'model', title: '型号', minWidth: 160, render: row => <div className="ops-model"><span>{modelText(row)}</span><span className="devices-muted">{row.manufacturer}</span></div> },
        { key: 'use', title: '用在哪', width: 90, render: row => USE_KINDS[row.use_kind] },
        { key: 'measures', title: '能测的项目', minWidth: 180, render: row => measures(row.template, data.metrics) },
        { key: 'in_use', title: '在用', width: 90, render: row => `${row.in_use} 只` },
        { key: 'edit', title: '操作', width: 80, render: row => <Button size="sm" variant="text" aria-label={`改：${row.display_name}`} onClick={() => open({ kind: 'EDIT', model: row })}>改</Button> },
      ]} /></ListFrame>
      <CompanyModels org={org} userId={userId} mine={mine} revision={revision} data={data} onAdd={model => open({ kind: 'ADD', model })} draftView={draftView.current} onDraft={draftId => begin({ org, draftId })} />
    </>}
    {opened?.kind === 'REQUEST' && data && <HandleRequest request={opened.request} models={data.models} onNew={() => begin({ org: opened.request.organization.id, request: opened.request })} onClose={close} onDone={done} />}
    {opened?.kind === 'EDIT' && <EditModel key={modelKey(opened.model)} model={opened.model} onClose={close} onDone={done}
      actions={<Button variant="text" onClick={() => begin({ org: opened.model.source_organization.id, previous: { organization_id: opened.model.source_organization.id, manufacturer: opened.model.manufacturer, model_name: opened.model.model_name, template: opened.model.template as unknown as CompanyModel['template'] } })}>建新版本</Button>} />}
    {opened?.kind === 'ADD' && data && <AddToList models={data.models} onEditSource={() => begin({ org, previous: opened.model })} source={{ organization_id: org, template_id: opened.model.template.template_id, version: opened.model.template.version, source_ref: opened.model.template.source_ref }} maker={knownMaker(opened.model.manufacturer)} name={[knownMaker(opened.model.manufacturer), opened.model.model_name].filter(Boolean).join(' ')}
      onClose={(added, failed) => close(added || failed)} onDone={() => done('已加到平台名单，公司加探头时能选到')} />}
  </section>
}

/** 草稿哪几层展开着、刚看的是哪一份：看完返回时接着原来的位置。 */
type DraftView = { org: string; open: Set<string>; last: CompanyCatalog['drafts'][number] | null }

function CompanyModels({ org, userId, mine, revision, data, draftView, onAdd, onDraft }: {
  org: string; userId?: string; mine: ReturnType<typeof useMyCompanies>; revision: number; data: Loaded; draftView: DraftView; onAdd: (model: CompanyModel) => void; onDraft: (draftId: string) => void
}) {
  const [loaded, setLoaded] = useState<{ org: string; catalog: CompanyCatalog } | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!org) return
    let live = true
    setFailed(false)
    readCatalog(org).then(catalog => { if (live) setLoaded({ org, catalog }) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [org, revision, attempt])
  const catalog = loaded?.org === org ? loaded.catalog : null, listed = new Set(data.models.map(modelKey))
  // 有更新的一版时，旧版不再列出
  const versions = [...catalog?.published.map(item => item.template) ?? [], ...data.models], old = (item: CompanyModel) => versions.some(other => other.template_id === item.template.template_id && other.version > item.template.version)
  const own = catalog?.published.filter(item => !item.platform && !listed.has(modelKey(item.template)) && !old(item)) ?? [], drafts = catalog?.drafts.filter(item => item.status === 'DRAFT') ?? []
  return <section className="devices-section" aria-label="公司自己加的型号">
    <div className="ops-section-head"><h2>公司自己加的型号</h2>
      {mine.companies.length > 0 && <Select label="公司" value={org} onChange={event => { switchCompany(event.target.value, userId) }} options={mine.companies.map(item => ({ value: item.organization_id, label: item.name }))} />}</div>
    {mine.state === 'failed' ? <ErrorState compact message="公司没有读取成功。" onRetry={mine.reload} /> : failed ? <ErrorState compact message="这家公司的型号没有读取成功。" onRetry={() => setAttempt(value => value + 1)} />
      : mine.state === 'ready' && !org ? <EmptyState compact title="还没有公司" /> : !catalog ? <Loading compact /> : !own.length && !drafts.length ? <EmptyState compact title="这家公司没有自己加的型号" />
        : <>{own.length > 0 && <ul className="devices-card">
          {own.map(item => <li key={modelKey(item.template)} className="devices-row">
            <div className="ops-model"><strong>{modelText({ model_name: item.model_name, version: item.template.version })}</strong><span className="devices-muted">{item.manufacturer}</span></div><span>{measures(item.template, data.metrics)}</span>
            <Button size="sm" className="devices-row__action" aria-label={`加到平台名单：${item.model_name}`} onClick={() => onAdd(item)}>加到平台名单</Button></li>)}
        </ul>}
          {drafts.length > 0 && <Drafts key={org} org={org} drafts={drafts} view={draftView} onDraft={onDraft} />}</>}
  </section>
}

function Drafts({ org, drafts, view, onDraft }: { org: string; drafts: CompanyCatalog['drafts']; view: DraftView; onDraft: (draftId: string) => void }) {
  const root = useRef<HTMLDetailsElement>(null)
  if (view.org !== org) Object.assign(view, { org, open: new Set(), last: null })
  useEffect(() => {
    const last = view.last; view.last = null
    if (!last) return
    // 那一份核对完就不在了，停在它那一行
    const find = (name: string, value: string) => [...root.current!.querySelectorAll<HTMLElement>(`[${name}]`)].find(item => item.getAttribute(name) === value)
    ;(find('data-draft', last.draft_id) ?? find('data-group', draftName(last)) ?? root.current!.querySelector('summary'))?.focus()
  }, [])
  const fold = (name: string) => ({ open: view.open.has(name), onToggle: (event: SyntheticEvent<HTMLDetailsElement>) => { if (event.currentTarget.open) view.open.add(name); else view.open.delete(name) } })
  const open = (item: CompanyCatalog['drafts'][number], time: string) =>
    <Button size="sm" data-draft={item.draft_id} className="devices-row__action" aria-label={['接着核对：' + item.model_name, time].filter(Boolean).join('，')} onClick={() => { view.last = item; onDraft(item.draft_id) }}>接着核对</Button>
  return <details ref={root} className="ops-drafts" {...fold('')}><summary>没核对完 {drafts.length} 份</summary>
    <ul className="devices-card">{draftGroups(drafts).map(group => {
      const [latest] = group, time = latest.created_at ? when(latest.created_at) : ''
      if (group.length === 1) return <li key={latest.draft_id} className="devices-row">
        <div className="ops-model"><strong>{latest.model_name}</strong><span className="devices-muted">{knownMaker(latest.manufacturer)}</span></div><span className="devices-muted ds-num">{time}</span>{open(latest, '')}</li>
      return <li key={latest.draft_id}><details className="ops-draft-group" {...fold(draftName(latest))}>
        <summary data-group={draftName(latest)}><strong>{latest.model_name}</strong><span className="devices-muted ds-num">{group.length} 份{time && `，最近 ${time}`}</span></summary>
        <ul>{group.map(item => <li key={item.draft_id} className="devices-row">
          <span className="ds-num">{item.created_at ? when(item.created_at) : item.draft_id.slice(-8)}</span><span className="devices-muted">{[item.model_name !== latest.model_name && item.model_name, knownMaker(item.manufacturer)].filter(Boolean).join(' / ')}</span>{open(item, item.created_at ? when(item.created_at) : item.draft_id.slice(-8))}</li>)}</ul>
      </details></li>
    })}</ul>
  </details>
}

function HandleRequest({ request, models, onNew, onClose, onDone }: { request: ModelRequest; models: PlatformModel[]; onNew: () => void; onClose: (failed?: boolean) => void; onDone: (message: string) => void }) {
  const [picked, setPicked] = useState(''), [refusing, setRefusing] = useState(false)
  const { run, busy, uncertain, error } = useCommand<ModelRequest>()
  useUnsavedGuard(busy || uncertain)
  const listed = models.filter(item => item.status === 'LISTED'), model = listed.find(item => modelKey(item) === picked), locked = busy || uncertain
  const settle = async () => {
    const body = refusing ? { status: 'REJECTED' as const } : { status: 'DONE' as const, template_id: model!.template_id, template_version: model!.version }
    if (await run(key => devicesApi.settleModelRequest(request.request_id, body, key))) onDone(refusing ? '这条登记不加' : '已处理，公司加探头时能选到')
  }
  const frame = { description: [request.organization.name, request.manufacturer, request.model_name].filter(Boolean).join(' / '), busy, uncertain, error, onSubmit: () => { void settle() }, onClose: () => onClose(!!error) }
  if (refusing) return <DialogForm {...frame} title="不加这个型号" submitLabel="确认不加" danger actions={<Button disabled={locked} onClick={() => setRefusing(false)}>返回</Button>}>
    {request.note && <p>{request.note}</p>}
  </DialogForm>
  return <DialogForm {...frame} title="处理登记" submitLabel="就是这个" disabled={!model} actions={<Button variant="text" disabled={locked} onClick={() => setRefusing(true)}>不加</Button>}>
    {request.note && <p>{request.note}</p>}
    <Select label="平台已有的型号" placeholder="请选择" value={picked} onChange={event => setPicked(event.target.value)} options={listed.map(item => ({ value: modelKey(item), label: `${item.display_name}，${modelText(item)}` }))} />
    <div><Button onClick={onNew}>平台没有，新增一个</Button></div>
  </DialogForm>
}

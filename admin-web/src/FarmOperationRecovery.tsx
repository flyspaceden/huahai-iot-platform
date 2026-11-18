import { useEffect, useRef, useState } from 'react'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'
import { knownContinuationRejection, missingQualityReceipt } from './qualityCommandRecovery'
import { timeZoneLabel } from './timeZoneLabel'

type Row = Record<string, unknown>
export type FarmOperationScope = { company: string; actorId: string; local: boolean }
export type FarmPendingOperation = { path: string; body: Row }

type Rejection = 'VERSION_CONFLICT' | 'VALIDATION_FAILED'
type Stored = { scope: FarmOperationScope; operation: FarmPendingOperation; rejected?: Rejection }

const idPattern = /^[A-Za-z0-9_-]{1,128}$/
const commandPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
const productionKinds: Record<string, string> = { STOCK: '放养', SUPPLEMENT: '补苗', TRANSFER: '转塘', HARVEST: '捕捞', MORTALITY: '死亡记录', FEED: '投喂', CLOSE_CYCLE: '结束本轮', OBSERVATION: '现场观察' }
const inventoryKinds: Record<string, string> = { PURCHASE: '采购入库', TRANSFER: '调拨', ISSUE: '领料', RETURN: '退料' }
const isRow = (v: unknown): v is Row => !!v && typeof v === 'object' && !Array.isArray(v)
const nonEmpty = (v: unknown): v is string => typeof v === 'string' && !!v.trim()
const positiveInteger = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 1
const basePath = (company: string) => '/organizations/' + encodeURIComponent(company)

function operationTarget(company: string, path: string) {
  const prefix = basePath(company)
  if (!idPattern.test(company) || !path.startsWith(prefix + '/')) return null
  const suffix = path.slice(prefix.length)
  if (suffix === '/groups') return { kind: 'group' as const, title: '新增管理组' }
  if (suffix === '/production/events') return { kind: 'production' as const, title: '生产作业' }
  if (suffix === '/inventory/documents') return { kind: 'inventory' as const, title: '库存记录' }
  if (suffix === '/material-allocations') return { kind: 'allocation' as const, title: '分料' }
  const correction = suffix.match(/^\/records\/([A-Za-z0-9_-]{1,128})\/corrections$/)
  return correction ? { kind: 'correction' as const, title: '记录更正', recordId: correction[1] } : null
}

export function isRecoverableFarmOperation(company: string, path: string, method = 'POST') {
  return method === 'POST' && operationTarget(company, path) !== null
}

function storageKey(scope: FarmOperationScope) {
  if (!idPattern.test(scope.company) || !idPattern.test(scope.actorId) || typeof scope.local !== 'boolean') {
    throw new Error('原操作身份或公司未确认，请重新登录后核对。')
  }
  return 'farm:ordinary-pending:' + (scope.local ? 'local:' : 'server:') + scope.actorId + ':' + scope.company
}

function checkOperation(scope: FarmOperationScope, operation: unknown): asserts operation is FarmPendingOperation {
  if (!isRow(operation) || typeof operation.path !== 'string' || !operationTarget(scope.company, operation.path) ||
      !isRow(operation.body) || typeof operation.body.client_command_id !== 'string' || !commandPattern.test(operation.body.client_command_id)) {
    throw new Error('本机原操作内容不完整，未提交新操作。')
  }
}

function readStored(scope: FarmOperationScope, key = storageKey(scope)): Stored | null {
  let raw: string | null, stored: unknown
  try {
    raw = sessionStorage.getItem(key)
    if (raw === null) return null
    stored = JSON.parse(raw)
  } catch {
    throw new Error('本机原操作暂无法读取，请保留当前页面后重试。')
  }
  if (!isRow(stored) || !isRow(stored.scope) || stored.scope.company !== scope.company ||
      stored.scope.actorId !== scope.actorId || stored.scope.local !== scope.local ||
      (stored.rejected !== undefined && stored.rejected !== 'VERSION_CONFLICT' && stored.rejected !== 'VALIDATION_FAILED')) {
    throw new Error('本机原操作身份或内容不一致，请核对原账号和公司。')
  }
  checkOperation(scope, stored.operation)
  return { scope, operation: stored.operation, rejected: stored.rejected }
}

export function readFarmOperation(scope: FarmOperationScope): FarmPendingOperation | null {
  return readStored(scope)?.operation ?? null
}

const sameOperation = (a: FarmPendingOperation, b: FarmPendingOperation) =>
  a.path === b.path && JSON.stringify(a.body) === JSON.stringify(b.body)

function writeStored(scope: FarmOperationScope, stored: Stored, key = storageKey(scope)) {
  try {
    const encoded = JSON.stringify(stored)
    sessionStorage.setItem(key, encoded)
    if (sessionStorage.getItem(key) !== encoded) throw new Error()
  } catch {
    throw new Error('本机暂无法保留原操作，请保留当前输入并检查浏览器存储。')
  }
}

export function rememberFarmOperation(scope: FarmOperationScope, operation: FarmPendingOperation) {
  checkOperation(scope, operation)
  const stored = readStored(scope)
  if (stored) {
    if (!stored.rejected && sameOperation(stored.operation, operation)) return
    throw new Error('还有一笔原操作待处理，请先核对原操作。')
  }
  writeStored(scope, { scope, operation })
}

export function markFarmOperationRejected(scope: FarmOperationScope, operation: FarmPendingOperation, code: Rejection) {
  const stored = readStored(scope)
  if (!stored || !sameOperation(stored.operation, operation) || stored.rejected && stored.rejected !== code) {
    throw new Error('本机原操作已变化，未标记其他操作。')
  }
  if (!stored.rejected) writeStored(scope, { ...stored, rejected: code })
}

const archivedPrefix = (scope: FarmOperationScope) => storageKey(scope) + ':rejected:'

function readArchived(scope: FarmOperationScope): Stored | null {
  const prefix = archivedPrefix(scope)
  let id: string | null
  try { id = sessionStorage.getItem(prefix + 'latest') }
  catch { throw new Error('本机未保存的原提交暂无法读取。') }
  if (id === null) return null
  const archived = commandPattern.test(id) && readStored(scope, prefix + id)
  if (!archived || !archived.rejected || archived.operation.body.client_command_id !== id) {
    throw new Error('本机未保存的原提交暂无法读取。')
  }
  return archived
}

export function clearFarmOperation(scope: FarmOperationScope, operation: FarmPendingOperation) {
  const key = storageKey(scope)
  const stored = readStored(scope)
  if (!stored) return
  if (!sameOperation(stored.operation, operation)) throw new Error('本机原操作已变化，未清除其他操作。')
  try {
    sessionStorage.removeItem(key)
    if (sessionStorage.getItem(key) !== null) throw new Error()
  } catch {
    throw new Error('本机原操作暂无法清理，请重新核对原回执。')
  }
}

export function validateFarmOperationReceipt(scope: FarmOperationScope, operation: FarmPendingOperation, result: unknown): Row {
  const target = operationTarget(scope.company, operation.path)
  const invalid = () => new FarmRequestError('RESPONSE_INVALID', '保存回执尚未确认，请重新核对原操作。')
  if (!target || !isRow(result)) throw invalid()
  if(target.kind==='group'){
    if(!nonEmpty(result.group_id)||!commandPattern.test(result.group_id)||result.organization_id!==scope.company||result.created_by!==scope.actorId||result.station_id!==operation.body.station_id||typeof operation.body.name!=='string'||result.name!==operation.body.name.trim()||result.version!==1)throw invalid()
    return result
  }
  if (target.kind === 'correction' && (result.record_id !== target.recordId ||
      !positiveInteger(operation.body.expected_version) || !positiveInteger(result.revision) ||
      result.revision !== operation.body.expected_version + 1 || !nonEmpty(result.revision_id) || 'records' in result)) throw invalid()
  if (target.kind === 'allocation') {
    const rows = result.records
    if (!Array.isArray(rows) || !rows.length || !Array.isArray(operation.body.allocations) ||
        rows.length !== operation.body.allocations.length ||
        rows.some(row => !isRow(row) || !nonEmpty(row.record_id) || row.revision !== 1) ||
        new Set(rows.map(row => row.record_id)).size !== rows.length) throw invalid()
  } else {
    if (!nonEmpty(result.record_id)) throw invalid()
    if (target.kind !== 'correction' && ('records' in result || result.revision !== 1 ||
        nonEmpty(operation.body.record_id) && result.record_id !== operation.body.record_id)) throw invalid()
  }
  return result
}

function requiredPermission(target: NonNullable<ReturnType<typeof operationTarget>>, body: Row) {
  if (target.kind === 'group') return 'structure.group.create'
  if (target.kind === 'allocation') return 'allocations.create'
  if (target.kind === 'correction') return 'records.correct'
  if (target.kind === 'production' && typeof body.event_type === 'string' && Object.hasOwn(productionKinds, body.event_type)) return 'production.' + body.event_type.toLowerCase()
  if (target.kind === 'inventory' && typeof body.document_type === 'string' && Object.hasOwn(inventoryKinds, body.document_type)) return 'inventory.' + body.document_type.toLowerCase()
  return ''
}

function operationSummary(body: Row, names?: Map<string, string>): [string, string][] {
  const inventory = isRow(body.inventory) ? body.inventory : body
  const production = isRow(body.production) ? body.production : body
  const allocation = isRow(body.allocation) ? body.allocation : body
  const time = [production.occurred_at, inventory.occurred_at, allocation.occurred_at].find(nonEmpty)
  const date = time && new Date(time)
  const source = isRow(production.source) ? production.source : production
  const rows: [string, string][] = []
  if (typeof production.event_type === 'string' && Object.hasOwn(productionKinds, production.event_type)) rows.push(['作业类型', productionKinds[production.event_type]])
  if (typeof inventory.document_type === 'string' && Object.hasOwn(inventoryKinds, inventory.document_type)) rows.push(['库存类型', inventoryKinds[inventory.document_type]])
  if (date && Number.isFinite(date.valueOf())) rows.push(['发生时间', date.toLocaleString('zh-CN', { hour12: false }) + '（' + timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone) + '）'])
  if (nonEmpty(body.reason)) rows.push(['更正原因', body.reason])
  const note = [production.note, inventory.note, allocation.note].find(nonEmpty)
  if (note) rows.push(['说明', note])
  if (nonEmpty(source.count)) rows.push([source === production ? '数量' : '转出数量', source.count])
  if (nonEmpty(source.weight_kg)) rows.push([source === production ? '重量' : '转出重量', source.weight_kg + ' 公斤'])
  if (production.event_type === 'TRANSFER' && Array.isArray(production.destinations)) {
    production.destinations.forEach((row, index) => {
      if (!isRow(row)) return
      const name = nonEmpty(row.unit_id) ? names?.get(row.unit_id) : undefined
      rows.push(['转入塘 ' + (index + 1), [
        name, nonEmpty(row.count) ? row.count + ' 尾' : '尾数未知',
        nonEmpty(row.weight_kg) ? row.weight_kg + ' 公斤' : undefined,
      ].filter(Boolean).join(' · ')])
    })
  }
  const quantities = [production.feeds, inventory.lines, allocation.allocations].find(Array.isArray)
  if (quantities?.length) {
    const values = quantities.slice(0, 5).filter(isRow).map(row => row.quantity_kg).filter(nonEmpty)
    if (values.length) rows.push(['各行数量', values.join('、') + ' 公斤' + (quantities.length > 5 ? '，共 ' + quantities.length + ' 行' : '')])
  }
  if (Array.isArray(body.append_asset_ids)) rows.push(['补充附件', body.append_asset_ids.length + ' 个'])
  return rows
}

function SummaryRows({ body, names }: { body: Row; names?: Map<string, string> }) {
  return <dl>{operationSummary(body, names).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

type Props = { scope: FarmOperationScope; client: FarmClient; names?: Map<string, string>; onSaved: (result: Row, operation?: FarmPendingOperation, currentPermissions?: string[]) => void; onBusyChange?: (busy: boolean) => void }

export function FarmOperationRecovery(props: Props) {
  return <Recovery key={JSON.stringify([props.scope.company, props.scope.actorId, props.scope.local])} {...props} />
}

function Recovery({ scope, client, names, onSaved, onBusyChange }: Props) {
  const [load] = useState(() => {
    try { return { stored: readStored(scope), error: '' } }
    catch (error) { return { stored: null, error: farmError(error) } }
  })
  const [archiveLoad] = useState(() => {
    try { return { archived: readArchived(scope), error: '' } }
    catch (failure) { return { archived: null, error: farmError(failure) } }
  })
  const [stored, setStored] = useState(load.stored), [error, setError] = useState(load.error)
  const [archived, setArchived] = useState(archiveLoad.archived)
  const [checkedMissing, setCheckedMissing] = useState(false), [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const confirmed = useRef(false), lock = useRef(false), alive = useRef(true), onBusy = useRef(onBusyChange)
  onBusy.current = onBusyChange
  useEffect(() => { alive.current = true; return () => { alive.current = false; onBusy.current?.(false) } }, [])
  const operation = stored?.operation
  const target = operation && operationTarget(scope.company, operation.path)

  async function reconcile(resume: boolean) {
    if (!operation || !target || stored?.rejected || lock.current || resume && !checkedMissing) return
    const version = client.contextVersion()
    const active = () => alive.current && client.contextVersion() === version
    const current = () => {
      if (!active() || client.local !== scope.local) throw new DOMException('账号、公司或服务环境已变化，原操作已保留。', 'AbortError')
      const pending = readStored(scope)
      if (!pending || pending.rejected || !sameOperation(pending.operation, operation)) throw new Error('本机原操作已变化，请重新读取。')
    }
    const deny = (message: string) => { throw new FarmRequestError('SCOPE_FORBIDDEN', message, 403) }
    const reject = (reason: Rejection) => {
      current()
      markFarmOperationRejected(scope, operation, reason)
      setStored({ scope, operation, rejected: reason })
    }
    const lookup = async () => {
      try { return { found: true, result: await client.request<unknown>(client.organizationPath(scope.company, '/sync/receipts/' + operation.body.client_command_id), 'GET', undefined, undefined, scope.actorId) } }
      catch (failure) { if (!missingQualityReceipt(failure)) throw failure; return { found: false, result: undefined } }
    }
    let posted = false
    lock.current = true; setBusy(true); onBusy.current?.(true); setError(''); setCheckedMissing(false); setNotice('')
    try {
      current()
      let groupBootstrap:Row|undefined
      if(target.kind==='group'){
        groupBootstrap=await client.request<Row>(client.organizationPath(scope.company,'/bootstrap'),'GET',undefined,undefined,scope.actorId);current()
        const member=groupBootstrap?.member,organization=groupBootstrap?.organization,stations=groupBootstrap?.stations,permissions=isRow(member)?member.permissions:undefined
        if(!isRow(member)||member.user_id!==scope.actorId||!isRow(organization)||organization.organization_id!==scope.company||!Array.isArray(permissions)||permissions.some(code=>typeof code!=='string')||!permissions.includes('structure.group.create')||!nonEmpty(operation.body.station_id)||!Array.isArray(stations)||!stations.some(row=>isRow(row)&&row.station_id===operation.body.station_id))deny('当前没有原基地的管理组创建资格，原内容仍保留。')
      }
      let { found, result } = await lookup()
      current()
      const bootstrap = groupBootstrap??await client.request<Row>(client.organizationPath(scope.company, '/bootstrap'))
      current()
      const member = bootstrap?.member, organization = bootstrap?.organization
      if (!isRow(member) || member.user_id !== scope.actorId || !isRow(organization) || organization.organization_id !== scope.company) {
        deny('当前身份或公司已变化，请在原账号和原公司核对。')
      }
      if(target.kind==='group'){
        const permissions=isRow(member)?member.permissions:undefined,stations=bootstrap.stations
        if(!Array.isArray(permissions)||!permissions.includes('structure.group.create')||!Array.isArray(stations)||!stations.some(row=>isRow(row)&&row.station_id===operation.body.station_id))deny('当前没有原基地的管理组创建资格，原内容仍保留。')
      }
      if (!found) {
        if (confirmed.current) throw new Error('原操作曾确认保存，当前回执暂不可核对，未重复提交。')
        if (!resume) { setCheckedMissing(true); setNotice(target.kind==='group'?'尚未查到原回执，不代表未保存；继续将复用原编号和内容。':'尚未查到原回执，可以继续本次保存。'); return }
        const permission = requiredPermission(target, operation.body)
        const permissions = isRow(member) ? member.permissions : undefined
        if (!permission || !Array.isArray(permissions) || !permissions.includes(permission)) deny('当前已没有原操作权限，原内容仍保留。')
        if (target.kind === 'correction') {
          const detail = await client.request<Row>(client.organizationPath(scope.company, '/records/' + target.recordId), 'GET', undefined, undefined, scope.actorId)
          current()
          const record = detail?.record
          if (!isRow(record) || record.record_id !== target.recordId || record.organization_id !== scope.company ||
              (detail.organization_id != null && detail.organization_id !== scope.company) ||
              !Array.isArray(detail.allowed_actions) || !detail.allowed_actions.includes('CORRECT')) deny('当前记录不可更正，原内容仍保留。')
          const expected = operation.body.expected_version
          const revision = isRow(record) ? record.current_version : undefined
          if (!positiveInteger(expected) || !positiveInteger(revision) || detail.revision !== revision || revision < expected) {
            throw new Error('记录版本未完整读取，原操作仍保留。请核对当前记录和原回执。')
          }
          if (revision > expected) {
            // 新版本也可能由原命令产生，必须在看到该版本后再查原回执。
            const after = await lookup()
            current()
            if (!after.found) { reject('VERSION_CONFLICT'); return }
            found = true
            result = after.result
          }
        }
        if (!found) {
          current()
          posted = true
          result = await client.request<Row>(operation.path, 'POST', operation.body, undefined, scope.actorId)
          current()
        }
      }
      const receipt = validateFarmOperationReceipt(scope, operation, result)
      confirmed.current = true
      try { clearFarmOperation(scope, operation) }
      catch { setError('服务器已确认保存。本机暂无法清理原操作，请重新核对回执。'); return }
      setStored(null)
      if(target.kind==='group')onSaved(receipt,operation,isRow(member)&&Array.isArray(member.permissions)?member.permissions:undefined);else onSaved(receipt)
    } catch (failure) {
      if (alive.current) {
        if (!active()) { setError('账号或公司已变化，原操作仍保留。'); return }
        setError(farmError(failure))
        if (posted && knownContinuationRejection(failure)) {
          try { reject(failure.reasonCode as Rejection) }
          catch (reason) { setError(farmError(reason)) }
        }
      }
    } finally {
      lock.current = false
      if (alive.current) { setBusy(false); onBusy.current?.(false) }
    }
  }

  function archive() {
    if (!stored?.rejected || lock.current) return
    try {
      const pending = readStored(scope)
      if (!pending?.rejected || !sameOperation(pending.operation, stored.operation)) throw new Error('本机原操作已变化，请重新读取。')
      const prefix = archivedPrefix(scope), id = String(stored.operation.body.client_command_id)
      writeStored(scope, pending, prefix + id)
      try {
        sessionStorage.setItem(prefix + 'latest', id)
        if (sessionStorage.getItem(prefix + 'latest') !== id) throw new Error()
      } catch { throw new Error('本机暂无法关闭原操作，请保留当前页面后重试。') }
      clearFarmOperation(scope, stored.operation)
      setStored(null); setArchived(pending); setError(''); setNotice('未保存，原提交内容已留在本标签页。')
    } catch (reason) { setError(farmError(reason)) }
  }

  if (!target && !error && !notice && !archived && !archiveLoad.error) return null
  return <section className="farm-section" aria-label="普通作业保存恢复">
    {target && <strong>{target.title} · {stored?.rejected ? '保存被拒绝' : '保存结果待核对'}</strong>}
    {target && target.kind!=='group' && operation && <details><summary>原提交摘要</summary><SummaryRows body={operation.body} names={names} /></details>}
    {stored?.rejected && !error && <p role="status">{stored.rejected === 'VERSION_CONFLICT' ? '记录已有新版本，请核对后另行保存。' : '原提交未通过服务器校验，请核对后另行保存。'}</p>}
    {target && <div className="farm-actions">
      {!stored?.rejected && <button type="button" className="secondary" disabled={busy} onClick={() => { void reconcile(false) }}>{busy ? '正在核对…' : '核对原操作回执'}</button>}
      {!stored?.rejected && checkedMissing && <button type="button" className="primary" disabled={busy} onClick={() => { void reconcile(true) }}>继续本次保存</button>}
      {stored?.rejected && <button type="button" className="secondary" disabled={busy} onClick={archive}>保留原操作并关闭</button>}
    </div>}
    {archived && <details>
      <summary>上次未保存的原提交 · {operationTarget(scope.company, archived.operation.path)?.title}</summary>
      {operationTarget(scope.company,archived.operation.path)?.kind!=='group'&&<SummaryRows body={archived.operation.body} names={names} />}
    </details>}
    {!archived && archiveLoad.error && <p role="alert" className="form-error">{archiveLoad.error}</p>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert" className="form-error">{error}</p>}
  </section>
}

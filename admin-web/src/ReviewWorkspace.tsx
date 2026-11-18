import Identifier from './Identifier'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { adminApi } from './api'
import type { AdminSnapshot } from './types'

type Kind = 'advice' | 'feeding' | 'corrections'
type Row = Record<string, unknown>
const config = { advice: { title: '建议审核', path: 'decision-advice', id: 'advice_id' }, feeding: { title: '投喂计划', path: 'feeding-plans', id: 'plan_id' }, corrections: { title: '遥测更正申请', path: 'telemetry-corrections', id: 'correction_id' } }
const text = (v: unknown) => typeof v === 'string' || typeof v === 'number' ? String(v) : '尚未获取'
const statusLabel: Record<string, string> = { DRAFT: '草稿', PENDING_REVIEW: '待审核', APPROVED: '已批准', REJECTED: '已拒绝', EXPIRED: '已过期', CANCELLED: '已取消', APPLIED: '已应用', REVOKED: '已撤销' }
const sourceLabel: Record<string, string> = { DEVICE: '现场设备', TEST_GENERATOR: '测试生成数据', LAB: '实验室', MANUAL: '人工录入', AI_DERIVED: 'AI派生结果' }
const hash = (v: unknown): v is string => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v)

export function ReviewWorkspace({ kind, data, roles, onRefresh }: { kind: Kind; data: AdminSnapshot; roles: string[]; onRefresh: () => void }) {
  const [selected, setSelected] = useState<string | null>(null)
  const [query, setQuery] = useState(''), [page, setPage] = useState(0)
  const [notice, setNotice] = useState('')
  useEffect(() => { setSelected(null); setQuery(''); setPage(0); setNotice('') }, [kind])
  const rows = kind === 'advice' ? data.advice.map(a => ({ id: a.id, name: a.title, status: a.rawStatus ?? '', source: a.source })) : kind === 'feeding' ? data.feedingPlans.map(p => ({ id: p.id, name: data.batches.find(b => b.id === p.batch || b.name === p.batch)?.name ?? p.batch, status: p.rawStatus ?? '', source: p.source })) : data.telemetryCorrections.map(c => ({ id: c.id, name: `${c.originalValue} → ${c.proposedValue}`, status: c.rawStatus ?? '', source: c.source }))
  const filtered = rows.filter(r => `${r.name} ${r.id} ${statusLabel[r.status] ?? ''}`.toLowerCase().includes(query.toLowerCase()))
  const pages = Math.max(1, Math.ceil(filtered.length / 20)), current = Math.min(page, pages - 1)
  useEffect(() => { if (selected && !rows.some(r => r.id === selected)) setSelected(null) }, [rows, selected])
  return <section className="page-section asset-workspace"><header className="page-title"><div><h1>{config[kind].title}</h1><p>先读取最新内容与证据，再进行有权限的操作。原始观测不覆盖，设备指令不下发。</p></div></header>
    <div className="asset-toolbar"><label>搜索记录<input value={query} onChange={e => { setQuery(e.target.value); setPage(0) }} /></label></div>{notice && <p role="status">{notice}</p>}
    <div className="table-frame"><table><thead><tr><th>记录</th><th>状态</th><th>来源</th><th>操作</th></tr></thead><tbody>{filtered.slice(current * 20, current * 20 + 20).map(r => <tr key={r.id}><td>{r.name}<small className="asset-code"><Identifier value={String(r.id??'—')}/></small></td><td>{statusLabel[r.status] ?? '状态待核验'}</td><td>{sourceLabel[r.source] ?? '来源待核验'}</td><td><button className="secondary" disabled={adminApi.mode !== 'api'} onClick={() => setSelected(r.id)}>查看与处理</button></td></tr>)}</tbody></table></div>
    {!filtered.length && <p className="boundary-note">当前范围暂无记录。</p>}
    {pages > 1 && <div className="asset-pagination"><button disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</button><span>{current + 1}/{pages}</span><button disabled={current === pages - 1} onClick={() => setPage(current + 1)}>下一页</button></div>}
    {kind === 'feeding' && <p className="boundary-note">新投喂草案需要已批准且可核验的完整证据、策略版本、设备及批次限额。目前尚无这些信息的完整选择接口，因此不再要求操作人员拼写证据编号。完成前置证据与策略配置后再开放创建。已有计划可查看、审核和准备草案；不会连接投饵机。</p>}
    {kind === 'corrections' && <p className="boundary-note">新更正或撤销需可追溯证据。证据归档关联尚未完成，不能以手填哈希替代。仅TDengine记录不可发起更正；已有申请仍可按规则审核。</p>}
    {selected && rows.some(r => r.id === selected) && <ReviewDetail key={`${kind}:${selected}`} id={selected} kind={kind} roles={roles} onClose={() => setSelected(null)} onSaved={message => { setSelected(null); setNotice(message); onRefresh() }} />}
  </section>
}
function ReviewDetail({ id, kind, roles, onClose, onSaved }: { id: string; kind: Kind; roles: string[]; onClose: () => void; onSaved: (s: string) => void }) {
  const [detail, setDetail] = useState<Row | null>(null), [error, setError] = useState('')
  const [reload, setReload] = useState(0), [busy, setBusy] = useState(false), [blocked, setBlocked] = useState(false)
  const [decision, setDecision] = useState('REJECTED'), [comment, setComment] = useState(''), [confirmed, setConfirmed] = useState(false)
  const alive = useRef(false), lock = useRef(false), retry = useRef<{ body: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const reportError = (e: unknown) => {
    const code = e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
    if (code.startsWith('AUTH_SESSION_')) window.dispatchEvent(new Event('huahai-admin-session-ended'))
    return /SELF|MAKER|CHECKER/.test(code) ? '申请人和审核人必须分开，请由符合规则的另一位人员操作。' : /SCOPE|FORBIDDEN/.test(code) ? '当前账号无权操作此记录。' : '操作或读取尚未确认，请重新读取最新详情后核对。'
  }
  useEffect(() => {
    let current = true; setDetail(null); setError(''); setConfirmed(false)
    adminApi.read<Row>(`/${config[kind].path}/${encodeURIComponent(id)}`).then(row => {
      if (!current) return
      if (!row || row[config[kind].id] !== id || !Number.isInteger(row.version) || Number(row.version) < 1) throw new Error('invalid record')
      setDetail(row); setBlocked(false)
    }).catch(e => { if (current) { setError(reportError(e)); setBlocked(true) } })
    return () => { current = false }
  }, [id, kind, reload])
  const status = text(detail?.[kind === 'advice' ? 'review_status' : 'status'])
  const permission = usePermissionCheck()
  const reviewer = permission(`/${config[kind].path}/${id}/review`, 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'REVIEWER'].includes(r)))
  const stateAction = status === 'PENDING_REVIEW' && reviewer ? 'review' : kind === 'feeding' && status === 'DRAFT' && permission(`/${config[kind].path}/${id}/submit`, 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'AI_ANALYST'].includes(r))) ? 'submit' : kind === 'feeding' && status === 'APPROVED' && permission(`/${config[kind].path}/${id}/prepare-command`, 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'CONTROL_OPERATOR'].includes(r))) ? 'prepare-command' : null
  const binding: Row = kind === 'corrections' ? { payload_hash: detail?.payload_hash, object_hash: detail?.target_object_hash, scope_hash: detail?.scope_hash, leaf_hash: detail?.submitted_leaf_hash } : { evidence_set_hash: detail?.evidence_set_hash }
  const bindingsValid = Object.values(binding).every(hash) && (kind !== 'feeding' || stateAction !== 'review' || typeof detail?.review_request_id === 'string' && !!detail.review_request_id)
  const allowed = Boolean(detail && stateAction && bindingsValid && !blocked && adminApi.mode === 'api')
  const operationName = stateAction === 'submit' ? '提交草案审核' : stateAction === 'prepare-command' ? '准备命令草案（不下发）' : '提交审核决定'
  const submit = async () => {
    if (!detail || !allowed || !confirmed || lock.current) return
    if (kind !== 'corrections' && detail.valid_until && (!Number.isFinite(Date.parse(text(detail.valid_until))) || Date.parse(text(detail.valid_until)) <= Date.now())) { setError('记录已过期，请重新读取并处理。'); setBlocked(true); return }
    const body: Row = { ...binding, version: detail.version }
    if (stateAction === 'review') { body.decision = decision; if (kind !== 'corrections') body.comment = comment; if (kind === 'feeding') body.review_request_id = detail.review_request_id }
    const signature = JSON.stringify([stateAction, body])
    if (!retry.current || retry.current.body !== signature) retry.current = { body: signature, key: crypto.randomUUID() }
    lock.current = true; setBusy(true); setError('')
    try {
      await adminApi.mutate(`/${config[kind].path}/${encodeURIComponent(id)}/${stateAction}`, 'POST', body, { version: Number(detail.version), idempotencyKey: retry.current.key })
      if (alive.current) onSaved(stateAction === 'prepare-command' ? '命令草案已准备，未下发设备。' : '处理结果已记录，请以最新状态为准。')
    } catch (e) { if (alive.current) { setError(reportError(e)); setBlocked(true); setConfirmed(false) } }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  const evidence = Array.isArray(detail?.evidence) ? detail.evidence as Row[] : []
  return <AssetDialog title={`${config[kind].title}详情`} onClose={() => { if (!lock.current) onClose() }}>
    {error && <p role="alert">{error}</p>}<button className="secondary" disabled={busy} onClick={() => setReload(n => n + 1)}>重新读取详情</button>
    {!detail && !error && <p>正在加载…</p>}{detail && <><h3>{text(detail.title ?? (kind === 'feeding' ? detail.species : '原始观测更正'))}</h3><p>当前状态：{statusLabel[status] ?? '状态待核验'}</p>
      {kind === 'advice' && <p>{text(detail.content)}</p>}{kind === 'feeding' && <dl><dt>阶段</dt><dd>{text(detail.growth_stage)}</dd><dt>建议本次投喂量（公斤）</dt><dd>{text(detail.target_kg)}</dd><dt>策略版本</dt><dd>{text(detail.policy_version)}</dd></dl>}
      {kind === 'corrections' && <dl><dt>保留的原值</dt><dd>{text(detail.original_value)}</dd><dt>建议显示值</dt><dd>{text(detail.corrected_value)}</dd><dt>原因</dt><dd>{text(detail.reason)}</dd></dl>}
      <h3>证据摘要</h3>{evidence.length ? <ul>{evidence.map((e, i) => <li key={i}>{sourceLabel[text(e.source_type)] ?? '来源待核验'}：{text(e.value)} {text(e.unit)}；采样时间 {text(e.observed_at)}</li>)}</ul> : <p>没有独立加载的证据明细；系统仍会验证已有绑定。证据归档不等于当前已支持文件上传。</p>}
      {!bindingsValid && <p className="boundary-note">缺少完整的服务端证据或审批绑定，当前不能操作；无需手工填写校验码。</p>}
      {allowed && <>{stateAction === 'review' && <><label>审核决定<select value={decision} disabled={busy} onChange={e => { setDecision(e.target.value); setConfirmed(false) }}><option value="REJECTED">拒绝</option><option value="APPROVED">批准</option></select></label>{kind !== 'corrections' && <label>审核意见<textarea maxLength={2000} disabled={busy} value={comment} onChange={e => setComment(e.target.value)} /></label>}</>}
      <label><input type="checkbox" checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />我已核对内容和影响；此操作不会下发设备指令。</label><button className="primary" disabled={!confirmed || busy} onClick={() => { void submit() }}>{busy ? '正在处理…' : operationName}</button></>}
    </>}
  </AssetDialog>
}

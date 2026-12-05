import { useEffect, useRef, useState } from 'react'
import { Button, Dialog, EmptyState, ErrorState, Loading, Pill, Table, type TableColumn, type Tone } from '../design'
import { TimeText } from '../timeText'
import { insurerErrorText, insurerErrorUncertain, insurersApi, newKey, type AiReport, type Insurer } from './insurers.api'
import { createCommandKeys, reportPeriodText, reportStateText } from './model'

const STATE_TONE: Record<AiReport['state'], Tone> = { READY: 'ok', PENDING: 'neutral', EMPTY: 'neutral', FAILED: 'warn' }

/** 按基地分组（公司 + 基地），组内保持接口给的顺序（新的在前）。 */
function groupByStation(reports: AiReport[]) {
  const groups: Array<{ key: string; title: string; reports: AiReport[] }> = []
  for (const report of reports) {
    const key = `${report.organization_name}\u0000${report.station_name}`
    const group = groups.find(item => item.key === key)
    if (group) group.reports.push(report)
    else groups.push({ key, title: `${report.organization_name} · ${report.station_name}`, reports: [report] })
  }
  return groups
}

/** “AI 分析报告”标签：这家保险公司各基地各期报告的状态，能重新生成（旧版保留）。 */
export default function InsurerAiReports({ insurer }: { insurer: Insurer }) {
  const [reports, setReports] = useState<AiReport[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [tick, setTick] = useState(0)
  const [confirm, setConfirm] = useState<AiReport | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const keys = useRef(createCommandKeys(newKey))

  useEffect(() => {
    let alive = true
    setLoadError('')
    insurersApi.aiReports(insurer.insurer_id)
      .then(data => { if (alive) setReports(data.reports) })
      .catch(reason => { if (alive) setLoadError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [insurer.insurer_id, tick])

  async function regenerate(report: AiReport) {
    if (busy) return
    const slot = `regenerate:${report.report_id}`
    const key = keys.current.keyFor(slot, { report_id: report.report_id, v: report.latest_version, state: report.state })
    setBusy(true); setError('')
    try {
      await insurersApi.regenerateAiReport(insurer.insurer_id, report.report_id, key)
      keys.current.settle(slot)
      setReports(prior => prior?.map(item => item.report_id === report.report_id ? { ...item, state: 'PENDING' } : item) ?? prior)
      setConfirm(null)
      setNotice('已开始重新生成，稍后刷新查看。')
      setTick(value => value + 1)
    } catch (reason) {
      const uncertain = insurerErrorUncertain(reason)
      if (!uncertain) {
        keys.current.settle(slot)
        // 有了明确结论（例如已经在生成）：刷新列表看最新状态
        setTick(value => value + 1)
      }
      setError(insurerErrorText(reason))
    } finally {
      setBusy(false)
    }
  }

  const columns: TableColumn<AiReport>[] = [
    { key: 'period', title: '报告期', minWidth: 220, render: row => reportPeriodText(row) },
    { key: 'state', title: '状态', minWidth: 150, render: row => <Pill tone={STATE_TONE[row.state] ?? 'neutral'}>{reportStateText(row)}</Pill> },
    { key: 'version', title: '版本', width: 80, render: row => (row.latest_version ? `第 ${row.latest_version} 版` : '—') },
    { key: 'generated', title: '生成时间', width: 130, render: row => <TimeText value={row.generated_at} /> },
    { key: 'company', title: '公司版', width: 70, render: row => (row.has_company_version ? '有' : '—') },
    {
      key: 'action', title: '操作', width: 110,
      render: row => <Button size="sm" disabled={busy || row.state === 'PENDING'} onClick={() => { setError(''); setNotice(''); setConfirm(row) }}>重新生成</Button>,
    },
  ]

  let body
  if (loadError && !reports) body = <ErrorState message={loadError} onRetry={() => setTick(value => value + 1)} retryLabel="重新读取" />
  else if (!reports) body = <Loading label="正在读取 AI 分析报告…" />
  else if (!reports.length) body = <EmptyState title="还没有 AI 分析报告。" description="授权填了保险期、开了“报告和检测资料”后，每期报告在这一期结束后的第二天早上 6 点自动生成。" />
  else body = (
    <div className="ins-reports">
      {groupByStation(reports).map(group => (
        <section key={group.key} className="ins-reports__group" aria-label={group.title}>
          <h3 className="ins-reports__title">{group.title}</h3>
          <Table columns={columns} rows={group.reports} rowKey="report_id" caption={`${group.title} 的 AI 分析报告`} />
        </section>
      ))}
    </div>
  )

  return (
    <div className="ins-tab">
      {notice && <p className="ins-notice" role="status">{notice}</p>}
      {loadError && reports && <p className="ins-error" role="alert">{`没读到最新状态：${loadError}`}<Button size="sm" variant="text" onClick={() => setTick(value => value + 1)}>重新读取</Button></p>}
      {error && !confirm && <p className="ins-error" role="alert">{error}</p>}
      {body}
      {confirm && (
        <Dialog open onClose={() => { if (!busy) setConfirm(null) }} role="alertdialog" closeDisabled={busy} title="重新生成这一期？"
          footer={<><Button onClick={() => setConfirm(null)} disabled={busy}>取消</Button><Button variant="primary" loading={busy} onClick={() => void regenerate(confirm)}>确定</Button></>}>
          <p>{reportPeriodText(confirm)}</p>
          <p className="ins-muted">会生成新的一版，旧版保留。</p>
          {error && <p className="ins-error" role="alert">{error}</p>}
        </Dialog>
      )}
    </div>
  )
}

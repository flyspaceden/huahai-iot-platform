import { useEffect, useState } from 'react'
import AlertExplanationContent from './AlertExplanationContent'
import { request } from './api/http'
import { farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import './screen-alert-explanation.css'

export default function ScreenAlertExplanation({ stationId, unitId, alertId, onBack }: {
  stationId: string; unitId: string; alertId: string; onBack: () => void
}) {
  const [revision, setRevision] = useState(0)
  const path = '/screens/' + encodeURIComponent(stationId) + '/ponds/' + encodeURIComponent(unitId)
    + '/alerts/' + encodeURIComponent(alertId) + '/explanation'
  const [state, setState] = useState<{ path: string; revision: number; data?: FarmResource; error?: string }>({ path: '', revision: -1 })
  useEffect(() => {
    const controller = new AbortController()
    setState({ path, revision })
    void request<FarmResource>(path, { signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return
      if (data?.alert_id !== alertId || data.unit_id !== unitId || data.station_id !== stationId || data.read_only !== true)
        throw new Error('预警依据与当前塘口不匹配，请重新读取。')
      setState({ path, revision, data })
    }).catch(error => {
      if (!controller.signal.aborted) setState({ path, revision, error: farmError(error) })
    })
    return () => controller.abort()
  }, [path, revision, alertId, unitId, stationId])
  const current = state.path === path && state.revision === revision ? state : undefined
  return <section className="alert-rule-editor screen-alert-explanation" aria-label="大屏预警原因">
    <div className="alert-row-actions"><button type="button" onClick={onBack}>返回预警列表</button>
      <button type="button" onClick={() => setRevision(value => value + 1)}>重新读取原因</button></div>
    {!current?.data && !current?.error && <p role="status">正在读取预警依据…</p>}
    {current?.error && <p role="alert">{current.error}</p>}
    {current?.data && <AlertExplanationContent data={current.data} />}
  </section>
}

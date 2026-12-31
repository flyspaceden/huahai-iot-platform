// 当场读一次：先读盒子现在用的设置，再让盒子读这只探头。每次重读都用最新的设置。
import { useEffect, useRef, useState } from 'react'
import { usePondApi } from '../../AdminPondContext'
import { linkInUse } from '../../boxNetwork'
import { emptyConfiguration } from '../../busName'
import { usableConfiguration, type CollectionConfig, type Snapshot } from '../../collectionConfig'
import ProbeDiagnosis from '../../deviceBoard/ProbeDiagnosis'
import { Button, Loading } from '../../design'
import type { BoxDetail, ProbeDetail } from '../devices.api'

/** 盒子存着的设置；读不懂时抛错，不当成空的。 */
export function parseConfiguration(snapshot: Snapshot): CollectionConfig {
  if (!snapshot.payload) return emptyConfiguration(snapshot.node_id, snapshot.bus_ids)
  const { schema: _schema, revision: _revision, ...value } = JSON.parse(snapshot.payload)
  if (!usableConfiguration(value)) throw new Error('盒子的设置没有读出来，请再试一次。')
  return value
}
export const configurationPath = (gatewayId: string) => `/gateways/${encodeURIComponent(gatewayId)}/configuration`

export default function ReadNow({ detail, probe, onRunning }: { detail: BoxDetail; probe: ProbeDetail; onRunning: (running: boolean) => void }) {
  const api = usePondApi()
  const [attempt, setAttempt] = useState(0)
  const [pack, setPack] = useState<{ snapshot: Snapshot; config: CollectionConfig } | 'failed' | null>(null)
  const latest = useRef({ api, onRunning }); latest.current = { api, onRunning }
  const gatewayId = detail.box.gateway_id
  useEffect(() => {
    let live = true
    latest.current.onRunning(true)
    latest.current.api.read<Snapshot>(configurationPath(gatewayId)).then(snapshot => {
      const config = parseConfiguration(snapshot)
      if (live) setPack({ snapshot, config })
    }).catch(() => { if (live) { setPack('failed'); latest.current.onRunning(false) } })
    return () => { live = false; latest.current.onRunning(false) }
  }, [gatewayId, attempt])
  const again = () => { setPack(null); setAttempt(value => value + 1) }

  if (!pack) return <Loading />
  if (pack === 'failed') return <p role="alert" className="box-error">盒子的设置没有读出来。<Button size="sm" onClick={again}>再读一次</Button></p>
  return <ProbeDiagnosis compact gatewayId={gatewayId} target={{ busId: probe.bus_id, address: probe.address }} sensorName={probe.name} snapshot={pack.snapshot} config={pack.config}
    metrics={probe.channels.map(channel => ({ code: String(channel.metric_code), name: channel.label }))} network={linkInUse(detail.settings)} hasData={probe.state === 'NORMAL'}
    onRunning={running => latest.current.onRunning(running)} onAgain={again} />
}

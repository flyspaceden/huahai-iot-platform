// 程序版本：每种盒子型号一行，只看。升级到盒子页里做。
import { Button, ErrorState, PageHeader, Table } from '../design'
import { useLoaded } from '../devices/dialogs/shared'
import { devicesApi, type GatewayVersions, type VersionGateway } from '../devices/devices.api'
import { openCompanyBox } from './ops.api'
import './ops.css'

const Boxes = ({ boxes }: { boxes: VersionGateway[] }) => boxes.length ? <ul className="ops-boxes">{boxes.map(box => <li key={box.gateway_id}>
  <Button variant="text" size="sm" onClick={() => openCompanyBox(box.organization_id, box.gateway_id)}>{box.name}{box.version && `（${box.version}）`}</Button>
  <span className="devices-muted">{box.organization_name}</span>
</li>)}</ul> : <>无</>

export function AppVersions() {
  const { data, failed, retry } = useLoaded(devicesApi.gatewayVersions, [])
  return <section className="devices ops">
    <PageHeader title="程序版本" />
    {failed ? <ErrorState message="程序版本没有读取成功。" onRetry={retry} /> : <Table<GatewayVersions> caption="程序版本" rows={data ?? []} rowKey={row => row.hardware ?? ''} state={data ? undefined : 'loading'} emptyText="还没有盒子型号" columns={[
      { key: 'model', title: '盒子型号', minWidth: 120, render: row => <strong>{row.display_name ?? row.hardware ?? '不知道型号'}</strong> },
      { key: 'latest', title: '最新版本', minWidth: 110, render: row => <span className="ds-num">{row.latest_version ?? '—'}</span> },
      { key: 'current', title: '已是最新', minWidth: 90, render: row => row.latest_version ? `${row.up_to_date} 台` : '—' },
      { key: 'behind', title: '没升级', minWidth: 220, render: row => row.latest_version ? <Boxes boxes={row.behind} /> : '—' },
      { key: 'unknown', title: '还不知道', minWidth: 220, render: row => <Boxes boxes={row.unknown} /> },
    ]} />}
  </section>
}

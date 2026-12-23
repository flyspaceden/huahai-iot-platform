// 程序版本：每种盒子型号一行，只看。升级到盒子页里做。
import { useState } from 'react'
import { Button, Drawer, ErrorState, ListFrame, PageHeader, Table, useListView } from '../design'
import { useLoaded } from '../devices/dialogs/shared'
import { devicesApi, type GatewayVersions, type VersionGateway } from '../devices/devices.api'
import { openCompanyBox } from './ops.api'
import './ops.css'

/** 格子里最多直接列几台，再多点开看。 */
const SHOWN = 5
type Opened = { title: string; boxes: VersionGateway[] }
const byCompany = (boxes: VersionGateway[]) => [...boxes].sort((a, b) => a.organization_name.localeCompare(b.organization_name, 'zh', { numeric: true }) || a.name.localeCompare(b.name, 'zh', { numeric: true }))
const Boxes = ({ boxes, title, onAll }: { boxes: VersionGateway[]; title: string; onAll: (opened: Opened) => void }) => boxes.length ? <ul className="ops-boxes">{byCompany(boxes).slice(0, SHOWN).map(box => <li key={box.gateway_id}>
  <Button variant="text" size="sm" onClick={() => openCompanyBox(box.organization_id, box.gateway_id)}>{box.name}{box.version && `（${box.version}）`}</Button>
  <span className="devices-muted">{box.organization_name}</span>
</li>)}{boxes.length > SHOWN && <li><Button size="sm" aria-label={`${title}：看全部 ${boxes.length} 台`} onClick={() => onAll({ title, boxes })}>看全部 {boxes.length} 台</Button></li>}</ul> : <>无</>

export function AppVersions() {
  const { data, failed, retry } = useLoaded(devicesApi.gatewayVersions, []), [opened, setOpened] = useState<Opened | null>(null)
  const nameOf = (row: GatewayVersions) => row.display_name ?? row.hardware ?? '不知道型号'
  return <section className="devices ops">
    <PageHeader title="程序版本" />
    {failed ? <ErrorState message="程序版本没有读取成功。" onRetry={retry} /> : <Table<GatewayVersions> caption="程序版本" rows={data ?? []} rowKey={row => row.hardware ?? ''} state={data ? undefined : 'loading'} emptyText="还没有盒子型号" columns={[
      { key: 'model', title: '盒子型号', minWidth: 120, render: row => <strong>{nameOf(row)}</strong> },
      { key: 'latest', title: '最新版本', minWidth: 110, render: row => <span className="ds-num">{row.latest_version ?? '—'}</span> },
      { key: 'current', title: '已是最新', minWidth: 90, render: row => row.latest_version ? `${row.up_to_date} 台` : '—' },
      { key: 'behind', title: '没升级', minWidth: 220, render: row => row.latest_version ? <Boxes boxes={row.behind} title={`${nameOf(row)} 没升级`} onAll={setOpened} /> : '—' },
      { key: 'unknown', title: '还不知道', minWidth: 220, render: row => <Boxes boxes={row.unknown} title={`${nameOf(row)} 还不知道`} onAll={setOpened} /> },
    ]} />}
    {opened && <AllBoxes {...opened} onClose={() => setOpened(null)} />}
  </section>
}

function AllBoxes({ title, boxes, onClose }: Opened & { onClose: () => void }) {
  const list = useListView(boxes, {
    id: 'ops.versions', scope: title, text: box => [box.name, box.organization_name, box.version],
    filters: { company: { all: '全部公司', of: box => box.organization_id, text: id => boxes.find(box => box.organization_id === id)!.organization_name } },
    sorts: { company: { label: '公司', of: box => box.organization_name }, name: { label: '盒子', of: box => box.name }, version: { label: '现在的版本', of: box => box.version } }, sort: { key: 'company', dir: 'asc' },
  })
  return <Drawer open size="lg" title={title} onClose={onClose}><ListFrame list={list} label="盒子" unit="台" search="盒子、公司、版本">
    <Table label="盒子" rows={list.rows} rowKey="gateway_id" list={list} columns={[
      { key: 'name', title: '盒子', minWidth: 160, render: box => <Button variant="text" size="sm" onClick={() => openCompanyBox(box.organization_id, box.gateway_id)}>{box.name}</Button> },
      { key: 'company', title: '公司', minWidth: 160, render: box => box.organization_name },
      { key: 'version', title: '现在的版本', minWidth: 110, render: box => <span className="ds-num">{box.version ?? '—'}</span> },
    ]} />
  </ListFrame></Drawer>
}

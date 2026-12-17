import type { FarmClient } from '../api/farm'
import type { useFarmCompany } from '../pondBoard/useFarmCompany'

export type DeviceListProps = { client: FarmClient; org: string; company: ReturnType<typeof useFarmCompany> }
export function DeviceList(_: DeviceListProps) { return <section className="devices" /> }

import type { FarmClient } from '../api/farm'
import type { DeviceAccess } from './devices.api'

export type WorkOrdersProps = { client: FarmClient; org: string; access: DeviceAccess }
export function WorkOrders(_: WorkOrdersProps) { return <section className="devices" /> }

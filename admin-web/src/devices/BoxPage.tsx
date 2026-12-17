import type { FarmClient } from '../api/farm'
import type { DeviceAccess } from './devices.api'

export type BoxPageProps = { client: FarmClient; org: string; deviceId: string; access: DeviceAccess }
export function BoxPage(_: BoxPageProps) { return <section className="devices" /> }

import type { AuthenticatedUser } from '../../types'
import { InstallShell } from './InstallShell'

/** 装在哪、哪台盒子从地址栏读：station_id、unit_id、device_id、replace、order_id。“接着装”和重发记录按 user.userId 存。 */
export function AddWeather(_: { user: AuthenticatedUser }) { return <InstallShell title="加气象站" place={null} steps={[]} current={0}>{null}</InstallShell> }

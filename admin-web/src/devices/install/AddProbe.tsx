import { InstallShell } from './InstallShell'

/** 装在哪、哪台盒子从地址栏读：station_id、unit_id、device_id、replace。 */
export function AddProbe() { return <InstallShell title="加探头" place={null} steps={[]} current={0}>{null}</InstallShell> }

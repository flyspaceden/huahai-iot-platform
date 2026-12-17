import { InstallShell } from './InstallShell'

/** 装在哪、哪台盒子从地址栏读：station_id、unit_id、device_id、replace。 */
export function AddBox() { return <InstallShell title="加盒子" place={null} steps={[]} current={0}>{null}</InstallShell> }

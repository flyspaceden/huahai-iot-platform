// 设备：列表（含维修单）和一台盒子，页面由外壳按地址栏定。公司由顶栏选（外面包 CompanyScope，换公司时整页重新挂载）。
import { useState } from 'react'
import { ErrorState, Loading } from '../design'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import type { AuthenticatedUser } from '../types'
import { BoxPage } from './BoxPage'
import { DeviceList } from './DeviceList'
import { useDeviceAccess, useOpenDeviceId } from './devices.api'
import './devices.css'

export type DevicesWorkspaceProps = { page: 'devices' | 'device'; user: AuthenticatedUser }
export function DevicesWorkspace(props: DevicesWorkspaceProps) {
  const [attempt, setAttempt] = useState(0)
  return <Devices key={attempt} {...props} onRetry={() => setAttempt(value => value + 1)} />
}

function Devices({ page, onRetry }: DevicesWorkspaceProps & { onRetry: () => void }) {
  const company = useFarmCompany()
  const access = useDeviceAccess(company.permissions)
  const deviceId = useOpenDeviceId()
  if (company.error) return <ErrorState message={company.error} onRetry={onRetry} />
  if (!company.org) return <Loading />
  if (page === 'device' && deviceId) return <BoxPage key={deviceId} client={company.client} org={company.org} deviceId={deviceId} access={access} />
  return <DeviceList client={company.client} org={company.org} company={company} />
}

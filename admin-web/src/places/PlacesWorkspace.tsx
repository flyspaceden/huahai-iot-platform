// 基地：列表 ⇄ 一个基地，由地址栏 base_id 决定。公司由顶栏选（外面包 CompanyScope，换公司时整页重新挂载）。
import { useContext, useState } from 'react'
import type { AdminPage } from '../AdminSidebar'
import { ErrorState, Loading } from '../design'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import BaseList from './BaseList'
import BasePage from './BasePage'
import { useOpenBaseId } from './places.api'
import './places.css'

export default function PlacesWorkspace({ roles, onOpen }: { roles: readonly string[]; /** 切到后台的别的页面（加盒子、设备中心） */ onOpen?: (page: AdminPage) => void }) {
  const [attempt, setAttempt] = useState(0)
  return <Places key={attempt} roles={roles} onOpen={onOpen} onRetry={() => setAttempt(value => value + 1)} />
}

function Places({ roles, onOpen, onRetry }: { roles: readonly string[]; onOpen?: (page: AdminPage) => void; onRetry: () => void }) {
  const { client, org, bootstrap, permissions, error } = useFarmCompany()
  const access = useContext(PermissionContext)
  const baseId = useOpenBaseId()
  if (error) return <ErrorState message={error} onRetry={onRetry} />
  if (!org) return <Loading />
  const company = { id: org, name: bootstrap?.organization?.name ?? '' }
  if (baseId) return <BasePage key={baseId} client={client} org={company} stationId={baseId} roles={roles} permissions={permissions} isOwner={Boolean(bootstrap?.member?.is_company_permission_owner)} onOpen={onOpen} />
  const platform = roles.includes('PLATFORM_SUPER_ADMIN')
  // 只看这家公司的权限：别家公司能建不算
  const canCreate = operationAllowed(platform ? access : companyFunctionAccess(access, org), '/stations', 'POST', platform || roles.includes('ORG_ADMIN'))
  return <BaseList client={client} org={company} canCreate={canCreate} />
}

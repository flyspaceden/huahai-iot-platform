// 基地：列表 ⇄ 一个基地，由地址栏 base_id 决定。公司由顶栏选（外面包 CompanyScope，换公司时整页重新挂载）。
import { useContext, useEffect, useState } from 'react'
import { Button, ErrorState, Loading, PageHeader } from '../design'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import { plainError } from '../pondBoard/api'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import type { FarmClient } from '../api/farm'
import BaseList from './BaseList'
import { baseAddress, openBase, placesApi, useOpenBaseId, type BaseDetail } from './places.api'
import './places.css'

export default function PlacesWorkspace({ roles }: { roles: readonly string[] }) {
  const [attempt, setAttempt] = useState(0)
  return <Places key={attempt} roles={roles} onRetry={() => setAttempt(value => value + 1)} />
}

function Places({ roles, onRetry }: { roles: readonly string[]; onRetry: () => void }) {
  const { client, org, bootstrap, error } = useFarmCompany()
  const access = useContext(PermissionContext)
  const baseId = useOpenBaseId()
  if (error) return <ErrorState message={error} onRetry={onRetry} />
  if (!org) return <Loading />
  if (baseId) return <OpenBase key={baseId} client={client} org={org} stationId={baseId} />
  const platform = roles.includes('PLATFORM_SUPER_ADMIN')
  // 只看这家公司的权限：别家公司能建不算
  const canCreate = operationAllowed(platform ? access : companyFunctionAccess(access, org), '/stations', 'POST', platform || roles.includes('ORG_ADMIN'))
  return <BaseList client={client} org={{ id: org, name: bootstrap?.organization?.name ?? '' }} canCreate={canCreate} />
}

function OpenBase({ client, org, stationId }: { client: FarmClient; org: string; stationId: string }) {
  const [base, setBase] = useState<BaseDetail | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setError('')
    void placesApi.base(client, org, stationId).then(value => { if (live) setBase(value) }, reason => { if (live) setError(plainError(reason, '这个基地没有读取成功。')) })
    return () => { live = false }
  }, [client, org, stationId, attempt])
  return <section className="places">
    <Button variant="text" className="places-back" aria-label="返回基地列表" onClick={() => openBase(null)}>‹ 基地</Button>
    {base ? <PageHeader title={base.name} description={baseAddress(base)} />
      : error ? <ErrorState message={error} onRetry={() => setAttempt(value => value + 1)} /> : <Loading />}
  </section>
}

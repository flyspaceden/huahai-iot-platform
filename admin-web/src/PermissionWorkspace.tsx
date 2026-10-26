import { useState } from 'react'
import IamFunctionPermissions from './IamFunctionPermissions'
import { adminApi } from './api'
import FarmWorkspace from './FarmWorkspace'

export default function PermissionWorkspace() {
  const [section, setSection] = useState<'farm' | 'iot'>('farm'), [pending, setPending] = useState(false)
  return <section className="page-section permission-workspace"><header className="page-title"><div><h1>权限管理</h1><p>按具体功能授权，同时保留公司和基地范围。只有本公司最高权限负责人或平台超级管理员可分配人员权限。</p></div></header><nav className="farm-tabs" aria-label="权限入口"><button className={section === 'farm' ? 'active' : ''} disabled={pending} onClick={() => { if (!pending) setSection('farm') }}>农事人员与权限</button><button className={section === 'iot' ? 'active' : ''} disabled={pending} onClick={() => { if (!pending) setSection('iot') }}>物联网后台权限</button></nav>{section === 'farm' ? (adminApi.mode === 'api' ? <FarmWorkspace permissionMode onPendingChange={setPending} /> : <p>农事权限需要在线管理模式或显式本地演练入口。</p>) : (adminApi.mode === 'api' ? <IamFunctionPermissions onPendingChange={setPending} /> : <p>物联网功能权限需要在线管理模式。</p>)}</section>
}

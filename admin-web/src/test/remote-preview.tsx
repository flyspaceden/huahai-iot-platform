import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import CommandScreen from '../CommandScreen'
import { adminApi } from '../api'
import type { MappedStation } from '../ScreenMap'
import '../styles.css'
import '../screens.css'
import './remote-preview.css'

if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Loopback local preview only')

type Station = MappedStation & { organization_id: string }
function Preview() {
  const [role, setRole] = useState('platform')
  const [readyRole, setReadyRole] = useState('')
  const [stations, setStations] = useState<Station[]>([])
  const [selectedId, setSelectedId] = useState('8a8f96a4-ca51-409a-8ac2-418db39b3785')
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setReadyRole(''); setStations([]); setError('')
    void fetch('/api/iot/admin/v1/local-preview/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({role}), credentials:'same-origin' }).then(async response => {
      if (!response.ok) throw new Error('本地预览账户未就绪')
      const [directory, overview] = await Promise.all([adminApi.read<{items:Station[]}>('/screens?limit=100'),adminApi.read<{items:MappedStation[]}>('/screen-overview?limit=100')])
      const allowed = new Map(directory.items.map(station=>[station.station_id,station]))
      const items = overview.items.flatMap(station=>{const item=allowed.get(station.station_id);return item?[{...item,...station}]:[]})
      if (active) {setStations(items);setSelectedId(current=>items.some(item=>item.station_id===current)?current:items[0]?.station_id||'');setReadyRole(role)}
    }).catch(reason=>{if(active)setError(String(reason))})
    return ()=>{active=false}
  },[role])
  const selected=stations.find(station=>station.station_id===selectedId)
  const data=selected?{slug:selectedId,boot:{revision:{revision_id:'local-preview',config:{modules:['overview'],theme:'ocean'}}},snapshot:{observations:[],module_status:{metrics:'DISABLED',inspections:'DISABLED',advice:'DISABLED',alerts:'DISABLED'}},metrics:[],channels:[]}:null
  return <div className="screens-shell remote-preview-shell"><div className="rs-preview-bar"><span><strong>本地预览</strong> 真实卫星影像与候选结果；基地点位、账户与公司归属为本地交互夹具。</span><label>预览权限<select aria-label="切换预览权限" value={role} disabled={!readyRole&&!error} onChange={event=>setRole(event.target.value)}><option value="platform">平台管理员</option><option value="company-a">示例养殖合作社账号</option><option value="company-b">茂名公司账号</option></select></label></div>{error?<p role="alert">{error}</p>:readyRole!==role?<p className="rs-preview-loading" role="status">正在准备本地只读预览…</p>:<CommandScreen key={role} scope={role==='platform'?'platform':'company'} title="华海农业 · 地图与遥感指挥大屏" stations={stations} selectedId={selectedId} onSelect={setSelectedId} data={data} config={data?.boot.revision.config} navigation={<><span>地图定位 · 局部放大 · 真实遥感</span><small>当前可查看 {stations.length} 个基地 · 归属未确认样区仅平台管理员可见</small></>} stats={<div className="command-kpis"><article><div><span>授权基地</span><small>本地权限夹具</small></div><strong>{stations.length}</strong></article><article><div><span>数据区域</span><small>真实影像</small></div><strong>{role === 'platform' ? '阳江／茂名' : '暂无已授权'}</strong></article><article><div><span>塘口核验</span><small>{role === 'platform' ? '区域样区临时关联' : '未确认样区暂不可见'}</small></div><strong>{role === 'platform' ? '待核验' : '暂无结果'}</strong></article><article><div><span>影像尺度</span><small>分析网格</small></div><strong>20 m</strong></article><article><div><span>发布状态</span><small>服务器与设备未变更</small></div><strong>本地</strong></article></div>} footer={<span>点击地图聚合点选择基地，或点击左侧遥感打开影像。现场传感器数据未接入此预览。</span>}/>}</div>
}
createRoot(document.getElementById('root')!).render(<Preview />)

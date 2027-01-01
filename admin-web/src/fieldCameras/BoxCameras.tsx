// 盒子页“相机”卡片：这台盒子上在用的相机，和锁定这台盒子的登记表。单独打包，只有塘的基地不下载。
import { useCallback, useEffect, useMemo, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, ErrorState, Loading, Pill } from '../design'
import { activeCameras, cameraApi, cameraError, KIND_LABEL, type Camera, type CameraApi, type CameraSection } from './api'
import { RegisterCamera, RemoveCamera } from './CameraForms'
import './fieldCameras.css'

/** unitId：基地里一块在用的地块，只用来取相机；canEdit：页面这边能不能登记，还要后端的 can_edit。 */
export default function BoxCameras({ client, company, unitId, gatewayId, canEdit }: { client: FarmClient; company: string; unitId: string; gatewayId: string; canEdit: boolean }) {
  const api = useMemo(() => cameraApi(client, company, unitId), [client, company, unitId])
  const [hidden, setHidden] = useState(false), [loaded, setLoaded] = useState<{ api: CameraApi; section: CameraSection } | null>(null), [failed, setFailed] = useState<{ api: CameraApi; message: string } | null>(null)
  const [round, setRound] = useState(0), [adding, setAdding] = useState(false), [removing, setRemoving] = useState<Camera | null>(null)
  const refresh = useCallback(() => setRound(value => value + 1), [])
  useEffect(() => {
    const abort = new AbortController()
    setFailed(null)
    api.section(abort.signal).then(value => {
      if (abort.signal.aborted) return
      if (!Array.isArray(value?.boxes)) setFailed({ api, message: '相机资料没有读全，请重试。' })
      else setLoaded({ api, section: value })
    }, reason => {
      if (abort.signal.aborted) return
      // 没有这块地的范围：整张卡不显示，不当错误
      if (forbidden(reason)) setHidden(true)
      else setFailed({ api, message: cameraError(reason) })
    })
    return () => abort.abort()
  }, [api, round])
  const section = loaded?.api === api ? loaded.section : null, error = failed?.api === api ? failed.message : ''
  const box = section?.boxes.find(row => row.gateway_id === gatewayId)
  const cameras = box ? activeCameras(box) : []
  const editable = canEdit && !!section?.can_edit && !!box
  if (hidden) return null
  return <section className="box-card" aria-label="相机">
    <header><h2>相机</h2>{editable && <Button size="sm" onClick={() => setAdding(true)}>登记相机</Button>}</header>
    {error ? <div className="box-cameras-state"><ErrorState compact title="相机没有读取成功" message={error} onRetry={refresh} /></div>
      : !section ? <div className="box-cameras-state"><Loading compact label="正在读取相机…" /></div>
      : cameras.length ? <ul className="box-cameras">{cameras.map(camera => <li key={camera.camera_id}>
        <strong>{camera.slot_no}号 {KIND_LABEL[camera.kind]}</strong><span className="ds-num">{camera.lan_address}</span>{camera.offline && <Pill tone="crit">掉线</Pill>}
        {editable && <Button size="sm" variant="danger" aria-label={`删除${camera.slot_no}号相机`} onClick={() => setRemoving(camera)}>删除</Button>}
      </li>)}</ul>
      : <p className="box-empty">还没有登记相机</p>}
    {adding && section && <RegisterCamera api={api} section={section} gatewayId={gatewayId} onClose={() => setAdding(false)} onSaved={refresh} />}
    {removing && <RemoveCamera api={api} camera={removing} onClose={() => setRemoving(null)} onSaved={refresh} />}
  </section>
}

const forbidden = (reason: unknown) => !!reason && typeof reason === 'object' && (('status' in reason && Number(reason.status) === 403) || ('reasonCode' in reason && reason.reasonCode === 'SCOPE_FORBIDDEN'))

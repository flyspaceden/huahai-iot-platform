// 基地页“摄像头”里一块地的内容：相机状态、今天各轮次、整季变化、照片墙；下方是登记和设置（有编辑权限）、存证（公司负责人）。
import { Fragment, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { releaseFarmMediaUrl, type FarmClient } from '../api/farm'
import { QueuedPhoto } from '../api/queuedMedia'
import { Button, Dialog, EmptyState, ErrorState, Loading, Pill, Table, type TableColumn } from '../design'
import { activeCameras, cameraApi, cameraError, cameraMediaQueue, KIND_LABEL, minuteText, useCameraMediaLoad, type Camera, type CameraApi, type CameraBox, type CameraPhoto, type CameraSection, type CameraView, type PhotoAdjustment, type PtzPosition, type Round, type RoundState } from './api'
import { AiConclusion } from './AiConclusion'
import { CameraSettings } from './CameraForms'
import { PtzPanel, ptzBlockedText } from './PtzPanel'
import { SeasonLine } from './SeasonLine'
import './fieldCameras.css'

const ROUND_LABEL: Record<RoundState, string> = { COMPLETE: '收齐', PARTIAL: '部分', NOT_RECEIVED: '没收到', WAITING: '等待中' }
/** 没收到但缺的每张盒子都报了原因：盒子拍了、相机没拍成，叫“没拍到”。 */
const roundLabel = (round: Round) => round.state === 'NOT_RECEIVED' && round.missing.length > 0 && round.missing.every(item => item.reason) ? '没拍到' : ROUND_LABEL[round.state]
const REASON_LABEL: Record<string, string> = { UNREACHABLE: '连不上相机', AUTH_FAILED: '相机密码不对', TIMEOUT: '相机没响应', CARD_FULL: '存储卡满了' }
const cameraColumns: TableColumn<Camera>[] = [
  { key: 'slot_no', title: '编号', width: 72, render: camera => `${camera.slot_no}号` },
  { key: 'kind', title: '类型', minWidth: 140, truncate: true, render: camera => [KIND_LABEL[camera.kind], camera.model].filter(Boolean).join(' ') },
  { key: 'lan_address', title: '地址', width: 150 },
  { key: 'status', title: '状态', width: 100, render: camera => camera.offline ? <Pill tone="crit">掉线</Pill> : <Pill tone="ok">在用</Pill> },
  { key: 'last_photo_at', title: '最近照片', width: 140, render: camera => camera.last_photo_at ? minuteText(camera.last_photo_at) : '还没有' },
]

const missingText = (round: Round) => round.missing.map(item => `${item.camera_no ?? '?'}号相机${item.preset_no == null ? '' : ` 预置位${item.preset_no}`}：${(item.reason && REASON_LABEL[item.reason]) || (round.state === 'WAITING' ? '还没到' : '原因不明')}`)

/** 今天各轮次：悬停看缺哪几张；点一下把缺的列在下面（触屏、键盘也能看）。 */
function Rounds({ box }: { box: CameraBox }) {
  const [open, setOpen] = useState('')
  const shown = box.rounds_today.find(round => round.scheduled_at === open)
  if (!box.rounds_today.length) return null
  return <div className="field-cameras-rounds" role="group" aria-label={`${box.name}今天各轮次`}>
    {box.rounds_today.map(round => <button key={round.scheduled_at} type="button" className="field-cameras-round" data-state={round.state} title={missingText(round).join('\n') || undefined} aria-expanded={round.missing.length ? open === round.scheduled_at : undefined} disabled={!round.missing.length} onClick={() => setOpen(open === round.scheduled_at ? '' : round.scheduled_at)}>
      <strong>{minuteText(round.scheduled_at).slice(-5)}</strong>{' '}<span>{roundLabel(round)}{round.state === 'PARTIAL' && ` ${round.received}/${round.expected}`}</span>
    </button>)}
    {shown && <ul className="field-cameras-missing">{missingText(shown).map((text, index) => <li key={index}>{text}</li>)}</ul>}
  </div>
}

/** first：大图，马上取并排在最前；其余的快滚动到时才取。 */
function Photo({ api, assetId, alt, first = false }: { api: CameraApi; assetId: string; alt: string; first?: boolean }) {
  return <QueuedPhoto load={useCameraMediaLoad(api, assetId)} queue={cameraMediaQueue} release={releaseFarmMediaUrl} alt={alt} first={first} />
}

/** 这个视角版本归哪次调整管（存预置位加的版本，或之后改名、改用途加的版本）。 */
const adjustedAt = (adjustments: PhotoAdjustment[], viewId: string | undefined) => viewId === undefined ? undefined : adjustments.find(item => (item.view_ids ?? [item.view_id]).includes(viewId))
const degree = (value: number | null) => value == null ? '—' : `${value}°`
const positionText = (position: PtzPosition | null) => position ? `水平 ${degree(position.pan_deg)} 俯仰 ${degree(position.tilt_deg)} 变倍 ${position.zoom ?? '—'}` : '—'

/** 照片历史里的“方向调整”分隔线：点开看谁调的、调整前后的位置。 */
function AdjustMark({ adjustment }: { adjustment: PhotoAdjustment }) {
  const [open, setOpen] = useState(false)
  return <div className="field-cameras-adjust">
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>方向调整 {minuteText(adjustment.adjusted_at)}</button>
    {open && <dl>
      <dt>调整人</dt><dd>{adjustment.adjusted_by}</dd>
      <dt>调整前</dt><dd>{positionText(adjustment.before)}</dd>
      <dt>调整后</dt><dd>{positionText(adjustment.position)}</dd>
    </dl>}
  </div>
}

/** 一个视角的大图和历史照片。 */
function ViewHistory({ api, view }: { api: CameraApi; view: CameraView }) {
  const [photos, setPhotos] = useState<CameraPhoto[]>([]), [before, setBefore] = useState<string | null>(null), [next, setNext] = useState<string | null>(null)
  const [loading, setLoading] = useState(true), [error, setError] = useState(''), [attempt, setAttempt] = useState(0)
  const [current, setCurrent] = useState<{ asset_id: string; captured_at: string } | null>(view.latest)
  const [adjustments, setAdjustments] = useState<PhotoAdjustment[]>([])
  useEffect(() => {
    const abort = new AbortController()
    setLoading(true); setError('')
    api.photos(view, before, abort.signal).then(page => {
      if (abort.signal.aborted) return
      setPhotos(previous => [...previous, ...page.items.filter(item => !previous.some(old => old.photo_id === item.photo_id))])
      setAdjustments(page.adjustments ?? []); setNext(page.next_before); setLoading(false)
    }, reason => { if (!abort.signal.aborted) { setError(cameraError(reason)); setLoading(false) } })
    return () => abort.abort()
  }, [api, view, before, attempt])
  // 刚打开时的大图来自视角的 latest，不带结论：到照片列表里找同一张
  const ai = photos.find(photo => photo.asset_id === current?.asset_id)?.ai
  return <div className="field-cameras-history">
    {current && <figure><div className="field-cameras-full"><Photo first key={current.asset_id} api={api} assetId={current.asset_id} alt={`${view.name} ${minuteText(current.captured_at)}`} /></div><figcaption>{minuteText(current.captured_at)}</figcaption></figure>}
    {ai && <AiConclusion ai={ai} />}
    <div className="field-cameras-strip">
      {/* 调整后还没拍到照片：分隔线放在最前 */}
      {!loading && !error && adjustedAt(adjustments, view.view_id) && adjustedAt(adjustments, view.view_id) !== adjustedAt(adjustments, photos[0]?.view_id) && <AdjustMark adjustment={adjustedAt(adjustments, view.view_id)!} />}
      {photos.map((photo, index) => <Fragment key={photo.photo_id}>
      {/* 新的在前：前一张归一次调整、这张不归同一次时，分隔线插在两张之间 */}
      {index > 0 && adjustedAt(adjustments, photos[index - 1].view_id) && adjustedAt(adjustments, photos[index - 1].view_id) !== adjustedAt(adjustments, photo.view_id) && <AdjustMark adjustment={adjustedAt(adjustments, photos[index - 1].view_id)!} />}
      <button type="button" className="field-cameras-tile" aria-pressed={photo.asset_id === current?.asset_id} onClick={() => setCurrent(photo)}>
        <span className="field-cameras-thumb"><Photo api={api} assetId={photo.thumb_asset_id ?? photo.asset_id} alt="" /></span>
        <span className="field-cameras-time">{minuteText(photo.captured_at)}{photo.kind === 'INTRUSION' && ' 夜间'}</span>
      </button></Fragment>)}
    </div>
    {loading && <Loading compact label="正在读取照片…" />}
    {error && <ErrorState compact title="照片没有读取成功" message={error} onRetry={() => setAttempt(value => value + 1)} />}
    {!loading && !error && next && <Button onClick={() => setBefore(next)}>更早</Button>}
  </div>
}

/** canAdjust：能调球机（有编辑权限）；球机视角卡片下才有“调整”。 */
function PhotoWall({ api, section, views, canAdjust, onSaved }: { api: CameraApi; section: CameraSection; views: CameraView[]; canAdjust: boolean; onSaved: () => void }) {
  const [open, setOpen] = useState<CameraView | null>(null), [adjusting, setAdjusting] = useState<CameraView | null>(null)
  if (!views.length) return null
  return <>
    <div className="field-cameras-wall">
      {views.map(view => <div key={view.view_id} className="field-cameras-card">
        <button type="button" className="field-cameras-tile" disabled={!view.latest} onClick={() => setOpen(view)}>
          <span className="field-cameras-thumb">{view.latest ? <Photo api={api} assetId={view.latest.thumb_asset_id ?? view.latest.asset_id} alt={view.name} /> : <span>还没有照片</span>}</span>
          <strong>{view.name}{!view.active && '（已停用）'}</strong>
          {view.latest && <span className="field-cameras-time">{minuteText(view.latest.captured_at)}</span>}
        </button>
        {canAdjust && view.ptz_adjust && <div className="field-cameras-adjust-entry">
          <Button size="sm" disabled={view.ptz_adjust !== 'READY'} onClick={() => setAdjusting(view)}>调整</Button>
          {ptzBlockedText(view) && <span>{ptzBlockedText(view)}</span>}
        </div>}
      </div>)}
    </div>
    <Dialog open={!!open} onClose={() => setOpen(null)} title={open?.name ?? ''} size="md">{open && <ViewHistory api={api} view={open} />}</Dialog>
    {adjusting && <PtzPanel key={adjusting.view_id} api={api} view={adjusting} box={section.boxes.find(box => box.cameras.some(camera => camera.camera_id === adjusting.camera_id))} onClose={() => setAdjusting(null)} onSaved={onSaved} />}
  </>
}

export interface FieldCamerasProps {
  client: FarmClient; company: string; unitId: string; canEdit: boolean
  /** 标题旁边的控件（选地块）。 */
  picker?: ReactNode
}
export function FieldCameras({ client, company, unitId, canEdit, picker }: FieldCamerasProps) {
  const api = useMemo(() => cameraApi(client, company, unitId), [client, company, unitId])
  const [loaded, setLoaded] = useState<{ api: CameraApi; section: CameraSection } | null>(null), [failed, setFailed] = useState<{ api: CameraApi; message: string } | null>(null), [loading, setLoading] = useState(true), [round, setRound] = useState(0)
  const refresh = useCallback(() => setRound(value => value + 1), [])
  useEffect(() => {
    const abort = new AbortController()
    setLoading(true); setFailed(null)
    api.section(abort.signal).then(value => {
      if (abort.signal.aborted) return
      if (!Array.isArray(value?.boxes) || !Array.isArray(value.views) || !Array.isArray(value.sample_trees)) setFailed({ api, message: '摄像头资料没有读全，请重试。' })
      else setLoaded({ api, section: value })
      setLoading(false)
    }, reason => { if (!abort.signal.aborted) { setFailed({ api, message: cameraError(reason) }); setLoading(false) } })
    return () => abort.abort()
  }, [api, round])
  // 换了地块或公司，上一块的资料和报错都不再显示。
  const section = loaded?.api === api ? loaded.section : null, error = failed?.api === api ? failed.message : ''
  const boxes = section?.boxes.filter(box => activeCameras(box).length) ?? []
  const views = section?.views.filter(view => view.active || view.latest) ?? []
  return <section className="places-section field-cameras-section" aria-label="摄像头">
    <header><h2>摄像头</h2>{picker}<Button loading={loading} onClick={refresh}>刷新</Button></header>
    {/* 按地块重新挂载：打开的弹窗、填了一半的计划不带到另一块地 */}
    <div className="field-cameras" key={unitId}>
      {error && <ErrorState compact title="摄像头资料没有读取成功" message={error} onRetry={refresh} />}
      {!section && !error && <Loading compact label="正在读取摄像头…" />}
      {section && <>
        {!boxes.length && !views.length && <EmptyState compact title="还没有登记相机" />}
        {boxes.map(box => <div className="field-cameras-box" key={box.gateway_id}>
          <h3>{box.name}{box.auth_status !== 'ACTIVE' && <Pill tone="warn">盒子未启用</Pill>}</h3>
          <Table label={`${box.name}的相机`} columns={cameraColumns} rows={activeCameras(box)} rowKey="camera_id" />
          <Rounds box={box} />
        </div>)}
        {(boxes.length > 0 || views.length > 0) && <SeasonLine api={api} refresh={round} />}
        <PhotoWall api={api} section={section} views={views} canAdjust={canEdit && section.can_edit} onSaved={refresh} />
        {(canEdit && section.can_edit || section.can_view_evidence) && <CameraSettings api={api} section={section} canEdit={canEdit && section.can_edit} onSaved={refresh} />}
      </>}
    </div>
  </section>
}

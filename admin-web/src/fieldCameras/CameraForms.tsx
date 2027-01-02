// 摄像头的登记和设置：相机、视角、样本树、拍照计划；公司负责人另有存证。
import { useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Button, Dialog, ListFrame, NumberField, Pill, Segmented, Select, Switch, Tabs, tabPanelProps, TextField } from '../design'
import { activeCameras, cameraError, isRejected, KIND_LABEL, minuteText, timeOfDay, uploadTreePhoto, useMedia, type Camera, type CameraApi, type CameraBox, type CameraKind, type CameraSection, type CameraView, type CameraWrite, type PickedPhoto, type SampleTree, type Schedule } from './api'
import { EvidenceTab } from './EvidenceTab'
import { useViewList } from './viewList'

type Shared = { api: CameraApi; section: CameraSection; onSaved: () => void }
const SLOTS = [1, 2, 3, 4]
const DEFAULT_SCHEDULE: Schedule = { capture_minutes: [420, 540, 660, 780, 900, 1020], ai_minutes: [660, 900], night_start: '19:00', night_end: '06:00', version: 0 }
const isIpv4 = (value: string) => /^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?!$)|$)){4}$/.test(value)

/**
 * 提交一次写入：防重复点、显示出错原因。prepare 返回文字表示填写不合格。
 * 结果不明（断网、5xx）时内容没变就沿用原操作编号，服务器会回原来的回执；内容变了、存好了或被明确拒绝才换新编号。
 */
function useSubmit(api: CameraApi, onDone: () => void) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const lock = useRef(false), command = useRef<{ content: string; id: string } | null>(null)
  async function submit(prepare: () => string | CameraWrite | Promise<CameraWrite>) {
    if (lock.current) return
    setError('')
    const prepared = prepare()
    if (typeof prepared === 'string') { setError(prepared); return }
    lock.current = true; setBusy(true)
    try {
      const write = await prepared, content = JSON.stringify(write)
      if (command.current?.content !== content) command.current = { content, id: crypto.randomUUID() }
      try { await api.write(write, command.current.id) } catch (reason) { if (isRejected(reason)) command.current = null; throw reason }
      command.current = null
      onDone()
    } catch (reason) { setError(cameraError(reason)) } finally { lock.current = false; setBusy(false) }
  }
  return { busy, error, submit }
}

function FormDialog({ title, busy, error, blocked = false, onClose, onSubmit, children }: { title: string; busy: boolean; error: string; blocked?: boolean; onClose: () => void; onSubmit: () => void; children: ReactNode }) {
  return <Dialog open onClose={onClose} title={title} closeDisabled={busy} closeOnScrim={false}>
    <form className="field-cameras-form" noValidate onSubmit={(event: FormEvent) => { event.preventDefault(); onSubmit() }}>
      {children}
      {error && <p className="form-error" role="alert">{error}</p>}
      <div className="field-cameras-actions"><Button variant="primary" type="submit" loading={busy} disabled={blocked}>保存</Button><Button disabled={busy} onClick={onClose}>取消</Button></div>
    </form>
  </Dialog>
}

/** gatewayId：盒子页里登记，盒子定死成这台，不能改选。 */
function CameraForm({ api, section, camera, gatewayId, onClose, onSaved }: Shared & { camera?: Camera; gatewayId?: string; onClose: () => void }) {
  const freeSlot = (id: string) => { const box = section.boxes.find(row => row.gateway_id === id); return box ? SLOTS.find(slot => !activeCameras(box).some(row => row.slot_no === slot)) : undefined }
  const onlyBox = gatewayId ?? (section.boxes.length === 1 ? section.boxes[0].gateway_id : '')
  const [gateway, setGateway] = useState(onlyBox), [slot, setSlot] = useState(String(freeSlot(onlyBox) ?? ''))
  const [kind, setKind] = useState<CameraKind>('BULLET'), [model, setModel] = useState(camera?.model ?? ''), [address, setAddress] = useState(camera?.lan_address ?? '')
  const { busy, error, submit } = useSubmit(api, () => { onSaved(); onClose() })
  const box = section.boxes.find(row => row.gateway_id === gateway)
  const save = () => submit(() => {
    if (!camera && !gateway) return '请选择盒子。'
    if (!camera && !slot) return '请选择相机编号。'
    if (!model.trim()) return '请填写型号。'
    if (!isIpv4(address.trim())) return '地址要写成 192.168.50.101 这样。'
    const body = { model: model.trim(), lan_address: address.trim() }
    return camera ? { method: 'PUT', path: `/cameras/${encodeURIComponent(camera.camera_id)}`, body: { expected_version: camera.version, ...body, status: camera.status } }
      : { method: 'POST', path: '/cameras', body: { gateway_id: gateway, slot_no: Number(slot), kind, ...body } }
  })
  return <FormDialog title={camera ? `修改${camera.slot_no}号相机` : '登记相机'} busy={busy} error={error} onClose={onClose} onSubmit={() => { void save() }}>
    {!camera && <>
      <Select label="盒子" value={gateway} placeholder="请选择" disabled={!!gatewayId} options={section.boxes.map(row => ({ value: row.gateway_id, label: row.name }))} onChange={event => { setGateway(event.target.value); setSlot(String(freeSlot(event.target.value) ?? '')) }} />
      <Select label="相机编号" value={slot} placeholder={box && !freeSlot(gateway) ? '这台盒子已接满 4 台' : '请选择'} options={SLOTS.map(value => { const used = !!box && activeCameras(box).some(row => row.slot_no === value); return { value: String(value), label: `${value}号${used ? '（已用）' : ''}`, disabled: used } })} onChange={event => setSlot(event.target.value)} />
      <Segmented label="相机类型" value={kind} options={[{ value: 'BULLET', label: '枪机' }, { value: 'PTZ', label: '球机' }]} onChange={value => setKind(value as CameraKind)} />
    </>}
    <TextField label="型号" value={model} maxLength={64} onChange={event => setModel(event.target.value)} />
    <TextField label="局域网地址" value={address} placeholder="192.168.50.101" inputMode="decimal" onChange={event => setAddress(event.target.value)} />
  </FormDialog>
}

/** 盒子页的“登记相机”：同一张登记表，盒子定死。 */
export function RegisterCamera(props: Shared & { gatewayId: string; onClose: () => void }) {
  return <CameraForm {...props} />
}

export function RemoveCamera({ api, camera, onClose, onSaved }: { api: CameraApi; camera: Camera; onClose: () => void; onSaved: () => void }) {
  const { busy, error, submit } = useSubmit(api, () => { onSaved(); onClose() })
  return <Dialog open role="alertdialog" title={`删除${camera.slot_no}号${KIND_LABEL[camera.kind]}？`} closeDisabled={busy} onClose={onClose} footer={<><Button disabled={busy} onClick={onClose}>取消</Button><Button variant="danger" loading={busy} onClick={() => { void submit(() => ({ method: 'PUT', path: `/cameras/${encodeURIComponent(camera.camera_id)}`, body: { expected_version: camera.version, model: camera.model, lan_address: camera.lan_address, status: 'REMOVED' } })) }}>删除</Button></>}>
    <p>删除后，后台和大屏都不再显示这台相机和它的照片，也不再拍照。要再用须重新登记。</p>{error && <p className="form-error" role="alert">{error}</p>}
  </Dialog>
}

function ViewForm({ api, section, view, onClose, onSaved }: Shared & { view?: CameraView; onClose: () => void }) {
  const cameras = section.boxes.flatMap(box => activeCameras(box).map(camera => ({ camera, label: `${section.boxes.length > 1 ? box.name + ' ' : ''}${camera.slot_no}号 ${KIND_LABEL[camera.kind]}` })))
  const [cameraId, setCameraId] = useState(view?.camera_id ?? (cameras.length === 1 ? cameras[0].camera.camera_id : '')), [preset, setPreset] = useState(view?.preset_no == null ? '' : String(view.preset_no))
  const [purpose, setPurpose] = useState(view?.purpose ?? 'PANORAMA'), [tree, setTree] = useState(view?.sample_tree_id ?? ''), [name, setName] = useState(view?.name ?? ''), [active, setActive] = useState(view?.active ?? true)
  const { busy, error, submit } = useSubmit(api, () => { onSaved(); onClose() })
  const camera = cameras.find(row => row.camera.camera_id === cameraId)?.camera
  // 这个视角原来的样本树就算停用了也留在下拉里；停用视角时不要求样本树在用。
  const trees = section.sample_trees.filter(row => row.status === 'ACTIVE' || row.tree_id === view?.sample_tree_id)
  const save = () => submit(() => {
    if (!camera) return '请选择相机。'
    const presetNo = camera.kind === 'PTZ' ? Number(preset) : null
    if (presetNo !== null && (!/^\d{1,3}$/.test(preset.trim()) || presetNo < 1 || presetNo > 300)) return '预置位要填 1–300 的整数。'
    const same = !view && section.views.find(row => row.camera_id === cameraId && row.preset_no === presetNo)
    if (same) return `这个位置已经是“${same.name}”，请在列表里修改它。`
    if (purpose === 'TREE' && !trees.some(row => row.tree_id === tree && (!active || row.status === 'ACTIVE'))) return '请选择在用的样本树。'
    if (!name.trim()) return '请填写名称。'
    return { method: 'POST', path: '/camera-views', body: { camera_id: cameraId, preset_no: presetNo, purpose, sample_tree_id: purpose === 'TREE' ? tree : null, name: name.trim(), active } }
  })
  return <FormDialog title={view ? `修改“${view.name}”` : '添加视角'} busy={busy} error={error} onClose={onClose} onSubmit={() => { void save() }}>
    {!view && <Select label="相机" value={cameraId} placeholder="请选择" options={cameras.map(row => ({ value: row.camera.camera_id, label: row.label }))} onChange={event => setCameraId(event.target.value)} />}
    {!view && camera?.kind === 'PTZ' && <NumberField label="预置位" value={preset} placeholder="1–300" inputMode="numeric" onChange={event => setPreset(event.target.value)} />}
    <Segmented label="拍什么" value={purpose} options={[{ value: 'PANORAMA', label: '全景' }, { value: 'TREE', label: '样本树特写' }]} onChange={value => setPurpose(value as CameraView['purpose'])} />
    {purpose === 'TREE' && <Select label="样本树" value={tree} placeholder={trees.length ? '请选择' : '请先添加样本树'} options={trees.map(row => ({ value: row.tree_id, label: `${row.code} ${row.name}${row.status === 'INACTIVE' ? '（已停用）' : ''}` }))} onChange={event => { setTree(event.target.value); const next = trees.find(row => row.tree_id === event.target.value); if (next && !name) setName(`${next.code} 特写`) }} />}
    <TextField label="名称" value={name} maxLength={40} placeholder={purpose === 'TREE' ? 'S03 特写' : '北面全景'} onChange={event => setName(event.target.value)} />
    {view && <Switch label="启用" checked={active} onChange={setActive} />}
  </FormDialog>
}

function TreePhoto({ api, assetId, alt }: { api: CameraApi; assetId: string; alt: string }) {
  const media = useMedia(api, assetId, true)
  return media.status === 'ready' ? <a href={media.url} target="_blank" rel="noreferrer"><img className="field-cameras-tree-photo" src={media.url} alt={alt} /></a> : <span className="field-cameras-time">{media.status === 'error' ? '照片暂时无法查看' : '读取中…'}</span>
}

function TreeForm({ api, section, tree, onClose, onSaved }: Shared & { tree?: SampleTree; onClose: () => void }) {
  const nextCode = 'S' + String(Math.max(0, ...section.sample_trees.map(row => Number(row.code.slice(1)) || 0)) + 1).padStart(2, '0')
  const [code, setCode] = useState(tree?.code ?? nextCode), [name, setName] = useState(tree?.name ?? ''), [note, setNote] = useState(tree?.note ?? ''), [active, setActive] = useState(tree?.status !== 'INACTIVE')
  const [picked, setPicked] = useState<PickedPhoto | null>(null), [fileError, setFileError] = useState('')
  const { busy, error, submit } = useSubmit(api, () => { onSaved(); onClose() })
  const save = () => submit(() => {
    if (!/^S\d{2,3}$/.test(code.trim())) return '编号要写成 S01 这样。'
    if (!name.trim()) return '请填写名称。'
    return (async (): Promise<CameraWrite> => {
      const body = { name: name.trim(), note: note.trim(), location_asset_id: picked ? await uploadTreePhoto(api, picked) : tree?.location_asset_id ?? null }
      return tree ? { method: 'PUT', path: `/sample-trees/${encodeURIComponent(tree.tree_id)}`, body: { expected_version: tree.version, ...body, status: active ? 'ACTIVE' : 'INACTIVE' } }
        : { method: 'POST', path: '/sample-trees', body: { code: code.trim(), ...body } }
    })()
  })
  return <FormDialog title={tree ? `修改 ${tree.code}` : '添加样本树'} busy={busy} error={fileError || error} blocked={!!fileError} onClose={onClose} onSubmit={() => { void save() }}>
    {!tree && <TextField label="编号" value={code} maxLength={4} onChange={event => setCode(event.target.value.toUpperCase())} />}
    <TextField label="名称" value={name} maxLength={40} placeholder="路边第三棵" onChange={event => setName(event.target.value)} />
    <TextField label="备注" value={note} maxLength={200} onChange={event => setNote(event.target.value)} />
    {tree?.location_asset_id && !picked && <TreePhoto api={api} assetId={tree.location_asset_id} alt={`${tree.code} 位置照片`} />}
    <TextField label="位置照片" type="file" className="field-cameras-file" accept="image/jpeg,image/png" disabled={busy} onChange={event => {
      const file = event.target.files?.[0]
      const bad = !!file && (!['image/jpeg', 'image/png'].includes(file.type) || !file.size || file.size > 20_000_000)
      setFileError(bad ? '照片只支持 JPEG、PNG，最大 20MB。' : '')
      setPicked(file && !bad ? { file, client_asset_id: crypto.randomUUID(), complete_command_id: crypto.randomUUID() } : null)
      if (bad) event.target.value = ''
    }} />
    {fileError && <div className="field-cameras-actions"><Button size="sm" onClick={() => setFileError('')}>先不传照片</Button></div>}
    {tree && <Switch label="启用" checked={active} onChange={setActive} />}
  </FormDialog>
}

const timeName = (minute: number) => minute % 60 ? timeOfDay(minute) : `${minute / 60}点`
const HOURS = Array.from({ length: 24 }, (_, hour) => hour * 60), MIN_GAP = 10, MAX_TIMES = 48
function Times({ label, times, value, onChange, onRemove, children }: { label: string; times: number[]; value: number[]; onChange: (next: number[]) => void; onRemove?: (time: number) => void; children?: ReactNode }) {
  return <div className="field-cameras-hours" role="group" aria-label={label}><strong>{label}</strong><div>{times.map(time => <span key={time}>
    <button type="button" aria-pressed={value.includes(time)} onClick={() => onChange(value.includes(time) ? value.filter(row => row !== time) : [...value, time].sort((a, b) => a - b))}>{timeName(time)}</button>
    {onRemove && <button type="button" className="field-cameras-time-remove" aria-label={`删除 ${timeName(time)}`} onClick={() => onRemove(time)}>×</button>}
  </span>)}</div>{children}</div>
}
/** 挨得太近的两个时间（跨零点也算）；没有时为 null。times 从早到晚。 */
function tooClose(times: number[]) {
  const index = times.length < 2 ? -1 : times.findIndex((time, at) => (times[at + 1] ?? times[0] + 24 * 60) - time < MIN_GAP)
  return index < 0 ? null : [times[index], times[index + 1] ?? times[0]]
}

/** 日出或日落离手动时间不到 10 分钟时不另拍，和后端（迁移 161）一样。 */
const nearby = (sun: number, times: number[]) => times.find(time => Math.abs(time - sun) < MIN_GAP || Math.abs(time - sun) > 24 * 60 - MIN_GAP)
const SUN = [{ key: 'at_sunrise', label: '日出', time: 'sunrise' }, { key: 'at_sunset', label: '日落', time: 'sunset' }] as const

const HOUR_OPTIONS = [{ value: '', label: '几点' }, ...HOURS.map(time => ({ value: String(time / 60), label: `${time / 60}点` }))]
const MINUTE_OPTIONS = Array.from({ length: 60 }, (_, minute) => ({ value: String(minute), label: `${String(minute).padStart(2, '0')}分` }))
function ScheduleForm({ api, box, onSaved }: { api: CameraApi; box: CameraBox; onSaved: () => void }) {
  const [draft, setDraft] = useState<Schedule>(box.schedule ?? DEFAULT_SCHEDULE)
  // Safari 的时间框空着时也显示灰色的 12:30，看着像填好了，所以用两个下拉框
  const [adding, setAdding] = useState({ hour: '', minute: '0' }), [addError, setAddError] = useState('')
  const { busy, error, submit } = useSubmit(api, onSaved)
  // 只列计划里的时间；点掉的先留在原处，保存前能点回来；删除的用“其他时间”加回来
  const [times, setShown] = useState(draft.capture_minutes)
  const canMinutes = !!box.times?.supported
  const setTimes = (capture_minutes: number[]) => setDraft({ ...draft, capture_minutes, ai_minutes: draft.ai_minutes.filter(time => capture_minutes.includes(time)) })
  function add() {
    if (!adding.hour) return setAddError('请先选几点。')
    const time = Number(adding.hour) * 60 + Number(adding.minute)
    setAddError('')
    if (!times.includes(time)) setShown([...times, time].sort((a, b) => a - b))
    if (!draft.capture_minutes.includes(time)) setTimes([...draft.capture_minutes, time].sort((a, b) => a - b))
    setAdding({ hour: '', minute: '0' })
  }
  function remove(time: number) {
    setShown(times.filter(row => row !== time))
    setTimes(draft.capture_minutes.filter(row => row !== time))
  }
  const save = () => submit(() => {
    if (adding.hour) return `${timeOfDay(Number(adding.hour) * 60 + Number(adding.minute))} 还没添加，请先点“添加”。`
    if (!draft.capture_minutes.length && !draft.at_sunrise && !draft.at_sunset) return '至少选一个拍照时间。'
    if (draft.capture_minutes.length > MAX_TIMES) return `一天最多拍 ${MAX_TIMES} 次。`
    const close = tooClose(draft.capture_minutes)
    if (close) return `${timeOfDay(close[0])} 和 ${timeOfDay(close[1])} 离得太近，至少隔 ${MIN_GAP} 分钟。`
    if (!draft.night_start || !draft.night_end) return '请填写夜间时段。'
    const { version, ...plan } = draft
    return { method: 'PUT', path: `/camera-boxes/${encodeURIComponent(box.gateway_id)}/schedule`, body: { expected_version: version, capture_minutes: plan.capture_minutes, ai_minutes: plan.ai_minutes, night_start: plan.night_start, night_end: plan.night_end, at_sunrise: plan.at_sunrise, at_sunset: plan.at_sunset } }
  })
  return <form className="field-cameras-form" aria-label={`${box.name}拍照计划`} onSubmit={event => { event.preventDefault(); void save() }}>
    <h3>{box.name}</h3>
    <Times label="几点拍" times={times} value={draft.capture_minutes} onChange={setTimes} onRemove={remove}>
      <div className="field-cameras-add-time">
        <Select label="其他时间" value={adding.hour} options={HOUR_OPTIONS} onChange={event => setAdding({ ...adding, hour: event.target.value })} />
        {canMinutes && <Select label="分钟" value={adding.minute} options={MINUTE_OPTIONS} onChange={event => setAdding({ ...adding, minute: event.target.value })} />}
        <Button onClick={add}>添加</Button>
        {addError && !adding.hour && <span role="alert" className="form-error">{addError}</span>}
      </div>
      {!canMinutes && <span>盒子程序升级后，可以加 8:15 这样的时间</span>}
    </Times>
    {box.sun !== undefined && <div className="field-cameras-hours" role="group" aria-label="每天自动"><strong>每天自动</strong>
      <div>{SUN.map(({ key, label, time }) => <button key={key} type="button" aria-pressed={!!draft[key]} disabled={!draft[key] && (!box.sun || !canMinutes)} onClick={() => setDraft({ ...draft, [key]: !draft[key] })}>{label}{box.sun && ` ${timeOfDay(box.sun[time])}`}</button>)}</div>
      {!box.sun && <span>这个基地还没填位置，算不出日出日落</span>}
      {box.sun && SUN.map(({ key, label, time }) => { const near = draft[key] ? nearby(box.sun![time], draft.capture_minutes) : undefined; return near !== undefined && <span key={key}>今天{label}和 {timeName(near)} 离得太近，只拍 {timeName(near)}</span> })}
    </div>}
    <Times label="交给 AI 的轮次" times={draft.capture_minutes} value={draft.ai_minutes} onChange={ai_minutes => setDraft({ ...draft, ai_minutes })} />
    <div className="field-cameras-night">
      <TextField label="夜间开始" type="time" value={draft.night_start} onChange={event => setDraft({ ...draft, night_start: event.target.value })} />
      <TextField label="夜间结束" type="time" value={draft.night_end} onChange={event => setDraft({ ...draft, night_end: event.target.value })} />
    </div>
    {error && <p className="form-error" role="alert">{error}</p>}
    <div className="field-cameras-actions"><Button variant="primary" type="submit" loading={busy}>保存计划</Button></div>
  </form>
}

type Editing = { type: 'camera'; camera?: Camera } | { type: 'remove'; camera: Camera } | { type: 'view'; view?: CameraView } | { type: 'tree'; tree?: SampleTree } | null
const TABS = [{ key: 'camera', label: '相机' }, { key: 'view', label: '视角' }, { key: 'tree', label: '样本树' }, { key: 'schedule', label: '拍照计划' }]

/** 编辑和看存证是两种权限：负责人不能编辑时只剩“存证”一个页签。 */
export function CameraSettings({ api, section, canEdit, onSaved }: Shared & { canEdit: boolean }) {
  const tabs = [...(canEdit ? TABS : []), ...(section.can_view_evidence ? [{ key: 'evidence', label: '存证' }] : [])]
  const [picked, setTab] = useState(''), tab = tabs.some(item => item.key === picked) ? picked : tabs[0]?.key
  const [editing, setEditing] = useState<Editing>(null), [notice, setNotice] = useState('')
  const boxes = section.boxes.filter(box => activeCameras(box).length)
  const cameras = boxes.flatMap(box => activeCameras(box).map(camera => ({ box, camera })))
  const views = useViewList('cameras.settings.views', section.unit.unit_id, section.views)
  const open = (next: Editing) => { setNotice(''); setEditing(next) }
  const close = () => setEditing(null)
  const saved = () => { setNotice('已保存。'); onSaved() }
  const shared = { api, section, onSaved: saved, onClose: close }
  return <section className="field-cameras-settings" aria-label="摄像头设置">
    <Tabs label="摄像头设置" idPrefix="field-cameras" items={tabs} value={tab} onChange={key => { setTab(key); setNotice('') }} />
    <div {...tabPanelProps('field-cameras', tab)}>
      {notice && <p role="status" className="farm-notice">{notice}</p>}
      {tab === 'camera' && <>
        {cameras.map(({ box, camera }) => <div className="field-cameras-row" key={camera.camera_id}><strong>{camera.slot_no}号 {KIND_LABEL[camera.kind]}</strong><span>{boxes.length > 1 && box.name}</span><Button size="sm" onClick={() => open({ type: 'camera', camera })}>修改</Button><Button size="sm" onClick={() => open({ type: 'remove', camera })}>删除</Button></div>)}
        {section.boxes.length ? <Button variant="primary" onClick={() => open({ type: 'camera' })}>登记相机</Button> : <p>这个基地还没有盒子，装好盒子后再登记相机。</p>}
      </>}
      {tab === 'view' && <>
        <ListFrame list={views} label="视角" unit="个" search="视角名称" sortable end={cameras.length > 0 && <Button variant="primary" onClick={() => open({ type: 'view' })}>添加视角</Button>}>{views.rows.map(view => { const owner = cameras.find(row => row.camera.camera_id === view.camera_id); return <div className="field-cameras-row" key={view.view_id}><strong>{view.name}</strong><span>{view.camera_no}号相机{view.preset_no != null && ` 预置位${view.preset_no}`}{!view.active && <Pill>已停用</Pill>}{view.adjusted_at && <span>方向最后调整：{minuteText(view.adjusted_at)}</span>}</span>{owner ? <Button size="sm" onClick={() => open({ type: 'view', view })}>修改</Button> : <Pill>相机已删除</Pill>}</div> })}</ListFrame>
        {!cameras.length && <p>请先登记相机。</p>}
      </>}
      {tab === 'tree' && <>
        {section.sample_trees.map(tree => <div className="field-cameras-row" key={tree.tree_id}><strong>{tree.code} {tree.name}</strong><span>{tree.note}{tree.status === 'INACTIVE' && <Pill>已停用</Pill>}</span><Button size="sm" onClick={() => open({ type: 'tree', tree })}>修改</Button></div>)}
        <Button variant="primary" onClick={() => open({ type: 'tree' })}>添加样本树</Button>
      </>}
      {tab === 'schedule' && (boxes.length ? boxes.map(box => <ScheduleForm key={`${box.gateway_id}:${box.schedule?.version ?? 0}`} api={api} box={box} onSaved={saved} />) : <p>请先登记相机。</p>)}
      {tab === 'evidence' && <EvidenceTab api={api} />}
    </div>
    {editing?.type === 'camera' && <CameraForm {...shared} camera={editing.camera} />}
    {editing?.type === 'remove' && <RemoveCamera api={api} camera={editing.camera} onClose={close} onSaved={saved} />}
    {editing?.type === 'view' && <ViewForm {...shared} view={editing.view} />}
    {editing?.type === 'tree' && <TreeForm {...shared} tree={editing.tree} />}
  </section>
}

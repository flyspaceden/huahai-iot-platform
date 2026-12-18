// 平台名单里补的资料：显示的名字、用在哪、出厂地址、改地址型号。加到名单和改名单共用。
import { useRef, useState, type ReactNode } from 'react'
import { Button, Checkbox, Select, TextField } from '../design'
import { useUnsavedGuard } from '../companySelection'
import { DialogForm, validAddress } from '../devices/dialogs/shared'
import { devicesApi, type AddressProfile, type ModelRequest, type PlatformModel, type PlatformModelChanges, type UseKind } from '../devices/devices.api'
import { isAutoSource, knownMaker, MAKER_REQUIRED, SOURCE_WARNING } from '../SensorTemplateWorkspace'
import { useCommand } from '../useCommand'
import { ADDRESS_PROFILES, modelKey, modelText, USE_KINDS } from './ops.api'

type Values = Pick<PlatformModel, 'display_name' | 'factory_address' | 'address_profile'> & { use_kind: UseKind }
export type ModelDefaults = Partial<Values>
const options = (names: Record<string, string>) => Object.entries(names).map(([value, label]) => ({ value, label }))

/** askMaker：这一版发布时没填厂家，加到名单时当场填。 */
function useModelFields(initial: ModelDefaults, askMaker = false) {
  const [name, setName] = useState(initial.display_name ?? ''), [kind, setKind] = useState<string>(initial.use_kind ?? '')
  const [address, setAddress] = useState(String(initial.factory_address ?? '')), [profile, setProfile] = useState<string>(initial.address_profile ?? '')
  const [maker, setMaker] = useState(''), noMaker = askMaker && !knownMaker(maker)
  const [checked, setChecked] = useState(false)
  const badAddress = address.trim() !== '' && !validAddress(address)
  /** 填得不对返回 null，并标出是哪一项。 */
  const read = (): (Values & { manufacturer?: string }) | null => {
    setChecked(true)
    if (!name.trim() || !kind || badAddress || noMaker) return null
    return { ...(askMaker ? { manufacturer: knownMaker(maker) } : {}), display_name: name.trim(), use_kind: kind as UseKind, factory_address: address.trim() ? Number(address) : null, address_profile: (profile || null) as AddressProfile | null }
  }
  const fields = <>
    {askMaker && <TextField label="厂家" required maxLength={128} error={checked && noMaker && MAKER_REQUIRED} value={maker} onChange={event => setMaker(event.target.value)} />}
    <TextField label="显示的名字" required maxLength={64} placeholder="例如：溶解氧探头" error={checked && !name.trim() && '请填名字'} value={name} onChange={event => setName(event.target.value)} />
    <Select label="用在哪" required placeholder="请选择" options={options(USE_KINDS)} error={checked && !kind && '请选用在哪'} value={kind} onChange={event => setKind(event.target.value)} />
    <TextField label="出厂地址" inputMode="numeric" maxLength={3} error={checked && badAddress && '填 1 到 247 的数，不知道就空着'} value={address} onChange={event => setAddress(event.target.value)} />
    <Select label="改地址型号" placeholder="不能在平台上改地址" options={options(ADDRESS_PROFILES)} value={profile} onChange={event => setProfile(event.target.value)} />
  </>
  return { fields, read }
}

/** source_ref：加到名单后所有公司都看得到，而且收不回，加之前给人看。 */
export type ListedSource = { organization_id: string; template_id: string; version: number; source_ref: string }
const SourceRef = ({ value, onEdit }: { value: string; onEdit?: () => void }) => !value || isAutoSource(value) ? null : <div className="ops-source">
  <strong>资料出处</strong><p>{value}</p><span className="devices-muted">{SOURCE_WARNING}</span>{onEdit && <Button size="sm" onClick={onEdit}>改出处</Button>}
</div>

/** 名单里的版本号变了就重读：已经是想要的样子返回最新的，不是就把新版本号交出去再试。 */
async function rereadModel(model: PlatformModel, changes: PlatformModelChanges, onLock: (lock: number) => void) {
  const latest = (await devicesApi.platformModels()).items.find(item => modelKey(item) === modelKey(model))
  if (!latest) throw new Error('missing')
  if (Object.entries(changes).every(([key, value]) => latest[key as keyof PlatformModel] === value)) return latest
  onLock(latest.version_lock)
  return undefined
}
/** 加到平台名单；接着收起同一型号的旧版，从登记过来的再把登记处理掉。inline：放在新增型号的最后一步里，不开抽屉。 */
export function AddToList({ source, name, models, initial = {}, request, inline = false, maker, onEditSource, onClose, onDone }: {
  source: ListedSource; /** 空的：发布时没填厂家，当场填 */ maker?: string; name: string; /** 平台名单 */ models: PlatformModel[]; /** 出处要改 */ onEditSource?: () => void; initial?: ModelDefaults; request?: ModelRequest; inline?: boolean
  /** added：已经加到名单了，后面的没做完；failed：被拒绝过，名单可能已经变了。 */
  onClose: (added: boolean, failed: boolean) => void; onDone: () => void
}) {
  const { fields, read } = useModelFields(initial, maker === '')
  const [added, setAdded] = useState(false)
  const { run, busy, uncertain, error } = useCommand()
  useUnsavedGuard(busy || uncertain)
  const hidden = useRef(new Set<string>()), locks = useRef(new Map<string, number>())
  const submit = async () => {
    if (!added) {
      const values = read()
      if (!values || !await run(key => devicesApi.addPlatformModel({ organization_id: source.organization_id, template_id: source.template_id, version: source.version, ...values }, key))) return
      setAdded(true)
    }
    // 旧版正在用的不受影响，只是不再给公司选
    for (const model of models.filter(item => item.template_id === source.template_id && item.version < source.version && item.status === 'LISTED')) {
      const item = modelKey(model), changes = { status: 'HIDDEN' as const }
      if (hidden.current.has(item)) continue
      const lock = locks.current.get(item) ?? model.version_lock
      if (!await run(key => devicesApi.patchPlatformModel({ ...model, version_lock: lock }, changes, key), () => rereadModel(model, changes, value => { locks.current.set(item, value) }))) return
      hidden.current.add(item)
    }
    if (request && !await run(key => devicesApi.settleModelRequest(request.request_id, { status: 'DONE', template_id: source.template_id, template_version: source.version }, key))) return
    onDone()
  }
  const locked = busy || uncertain, after = added && <p role="status">型号已经加到名单，后面的还没做完。</p>
  if (!inline) return <DialogForm title="加到平台名单" description={name} submitLabel="加上" busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={() => onClose(added, !!error)}>{added ? after : <><SourceRef value={source.source_ref} onEdit={onEditSource} />{fields}</>}</DialogForm>
  return <form className="ops-form" noValidate onSubmit={event => { event.preventDefault(); if (!busy) void submit() }}>
    {added ? after : <fieldset className="device-dialog-fields" disabled={locked}><SourceRef value={source.source_ref} />{fields}</fieldset>}
    {error && <p role="alert" className="box-error">{error}</p>}
    <div className="box-form__foot"><Button disabled={locked} onClick={() => onClose(added, !!error)}>{added ? '关闭' : '以后再发布'}</Button><Button type="submit" variant="primary" loading={busy}>发布</Button></div>
  </form>
}

export function EditModel({ model, actions, onClose, onDone }: { model: PlatformModel; actions?: ReactNode; onClose: (failed?: boolean) => void; onDone: (message: string) => void }) {
  const { fields, read } = useModelFields(model)
  const [listed, setListed] = useState(model.status === 'LISTED'), [lock, setLock] = useState(model.version_lock)
  const { run, busy, uncertain, error } = useCommand<PlatformModel>()
  useUnsavedGuard(busy || uncertain)
  const submit = async () => {
    const values = read()
    if (!values) return
    const wanted = { ...values, status: listed ? 'LISTED' as const : 'HIDDEN' as const }
    // 只交自己改过的几项，别人同时改的别的项不会被盖掉
    const changes = Object.fromEntries(Object.entries(wanted).filter(([key, value]) => value !== model[key as keyof typeof wanted])) as PlatformModelChanges
    if (!Object.keys(changes).length) return onClose(!!error)
    const saved = await run(key => devicesApi.patchPlatformModel({ ...model, version_lock: lock }, changes, key), () => rereadModel(model, changes, setLock))
    if (saved) onDone('已保存')
  }
  return <DialogForm title="改型号资料" description={modelText(model)} submitLabel="保存" busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={() => onClose(!!error)} actions={!busy && !uncertain && actions}>
    {fields}<Checkbox label="公司加探头时能选到" checked={listed} onChange={event => setListed(event.target.checked)} />
  </DialogForm>
}

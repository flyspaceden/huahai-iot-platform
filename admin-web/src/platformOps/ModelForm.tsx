// 平台名单里补的资料：显示的名字、用在哪、出厂地址、改地址型号。加到名单和改名单共用。
import { useState, type ReactNode } from 'react'
import { Button, Checkbox, Select, TextField } from '../design'
import { DialogForm, validAddress } from '../devices/dialogs/shared'
import { devicesApi, type AddressProfile, type ModelRequest, type PlatformModel, type PlatformModelChanges, type UseKind } from '../devices/devices.api'
import { useCommand } from '../useCommand'
import { ADDRESS_PROFILES, modelKey, modelText, USE_KINDS } from './ops.api'

type Values = Pick<PlatformModel, 'display_name' | 'factory_address' | 'address_profile'> & { use_kind: UseKind }
export type ModelDefaults = Partial<Values>
const options = (names: Record<string, string>) => Object.entries(names).map(([value, label]) => ({ value, label }))

function useModelFields(initial: ModelDefaults) {
  const [name, setName] = useState(initial.display_name ?? ''), [kind, setKind] = useState<string>(initial.use_kind ?? '')
  const [address, setAddress] = useState(String(initial.factory_address ?? '')), [profile, setProfile] = useState<string>(initial.address_profile ?? '')
  const [checked, setChecked] = useState(false)
  const badAddress = address.trim() !== '' && !validAddress(address)
  /** 填得不对返回 null，并标出是哪一项。 */
  const read = (): Values | null => {
    setChecked(true)
    if (!name.trim() || !kind || badAddress) return null
    return { display_name: name.trim(), use_kind: kind as UseKind, factory_address: address.trim() ? Number(address) : null, address_profile: (profile || null) as AddressProfile | null }
  }
  const fields = <>
    <TextField label="显示的名字" required maxLength={64} placeholder="例如：溶解氧探头" error={checked && !name.trim() && '请填名字'} value={name} onChange={event => setName(event.target.value)} />
    <Select label="用在哪" required placeholder="请选择" options={options(USE_KINDS)} error={checked && !kind && '请选用在哪'} value={kind} onChange={event => setKind(event.target.value)} />
    <TextField label="出厂地址" inputMode="numeric" maxLength={3} error={checked && badAddress && '填 1 到 247 的数，不知道就空着'} value={address} onChange={event => setAddress(event.target.value)} />
    <Select label="改地址型号" placeholder="不能在平台上改地址" options={options(ADDRESS_PROFILES)} value={profile} onChange={event => setProfile(event.target.value)} />
  </>
  return { fields, read }
}

export type ListedSource = { organization_id: string; template_id: string; version: number }
/** 加到平台名单；从登记过来的，加好后顺手把登记处理掉。inline：放在新增型号的最后一步里，不开抽屉。 */
export function AddToList({ source, name, initial = {}, request, inline = false, onClose, onDone }: {
  source: ListedSource; name: string; initial?: ModelDefaults; request?: ModelRequest; inline?: boolean
  /** added：已经加到名单了，只是登记没处理成。 */
  onClose: (added: boolean) => void; onDone: () => void
}) {
  const { fields, read } = useModelFields(initial)
  const [added, setAdded] = useState(false)
  const { run, busy, uncertain, error } = useCommand()
  const submit = async () => {
    if (!added) {
      const values = read()
      if (!values || !await run(key => devicesApi.addPlatformModel({ ...source, ...values }, key))) return
      setAdded(true)
    }
    if (request && !await run(key => devicesApi.settleModelRequest(request.request_id, { status: 'DONE', template_id: source.template_id, template_version: source.version }, key))) return
    onDone()
  }
  const locked = busy || uncertain, after = added && <p role="status">型号已经加到名单，公司提的登记还没处理好。</p>
  if (!inline) return <DialogForm title="加到平台名单" description={name} submitLabel="加上" busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={() => onClose(added)}>{added ? after : fields}</DialogForm>
  return <form className="ops-form" noValidate onSubmit={event => { event.preventDefault(); if (!busy) void submit() }}>
    {added ? after : <fieldset className="device-dialog-fields" disabled={locked}>{fields}</fieldset>}
    {error && <p role="alert" className="box-error">{error}</p>}
    <div className="box-form__foot"><Button disabled={locked} onClick={() => onClose(added)}>{added ? '关闭' : '以后再发布'}</Button><Button type="submit" variant="primary" loading={busy}>发布</Button></div>
  </form>
}

export function EditModel({ model, actions, onClose, onDone }: { model: PlatformModel; actions?: ReactNode; onClose: () => void; onDone: (message: string) => void }) {
  const { fields, read } = useModelFields(model)
  const [listed, setListed] = useState(model.status === 'LISTED'), [lock, setLock] = useState(model.version_lock)
  const { run, busy, uncertain, error } = useCommand<PlatformModel>()
  const submit = async () => {
    const values = read()
    if (!values) return
    const wanted = { ...values, status: listed ? 'LISTED' as const : 'HIDDEN' as const }
    // 只交自己改过的几项，别人同时改的别的项不会被盖掉
    const changes = Object.fromEntries(Object.entries(wanted).filter(([key, value]) => value !== model[key as keyof typeof wanted])) as PlatformModelChanges
    if (!Object.keys(changes).length) return onClose()
    const saved = await run(key => devicesApi.patchPlatformModel({ ...model, version_lock: lock }, changes, key), async () => {
      const latest = (await devicesApi.platformModels()).items.find(item => modelKey(item) === modelKey(model))
      if (!latest) throw new Error('missing')
      if (Object.entries(changes).every(([key, value]) => latest[key as keyof PlatformModel] === value)) return latest
      setLock(latest.version_lock)
      return undefined
    })
    if (saved) onDone('已保存')
  }
  return <DialogForm title="改型号资料" description={modelText(model)} submitLabel="保存" busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose} actions={!busy && !uncertain && actions}>
    {fields}<Checkbox label="公司加探头时能选到" checked={listed} onChange={event => setListed(event.target.checked)} />
  </DialogForm>
}

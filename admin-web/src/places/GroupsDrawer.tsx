// 分组：加、改名。只有一个分组时不列出来。
import { useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { useUnsavedGuard } from '../companySelection'
import { Button, Drawer, TextField } from '../design'
import { placesApi, useCommand, type BaseDetail } from './places.api'

export default function GroupsDrawer({ client, org, base, canCreate, canRename, reread, onChanged, onClose }: {
  client: FarmClient; org: string; base: BaseDetail; canCreate: boolean; canRename: boolean
  reread: () => Promise<BaseDetail>; onChanged: () => void; onClose: () => void
}) {
  const [added, setAdded] = useState(''), [renaming, setRenaming] = useState(''), [name, setName] = useState(''), [invalid, setInvalid] = useState('')
  const { run, busy, uncertain, error } = useCommand<object>()
  const locked = busy || uncertain
  const groups = base.groups.filter(group => group.status === 'ACTIVE')
  const renamed = groups.find(group => group.group_id === renaming)
  const edited = Boolean(added.trim()) || Boolean(renamed && name.trim() !== renamed.name)
  useUnsavedGuard(edited || locked)
  const close = () => { if (!locked && (!edited || window.confirm('还有没保存的内容，确定关闭吗？'))) onClose() }
  const add = async (event: FormEvent) => {
    event.preventDefault()
    if (!added.trim()) return setInvalid('请填写分组名称。')
    if (await run<object>(key => placesApi.createGroup(client, org, base.station_id, added.trim(), key))) { setAdded(''); onChanged() }
  }
  const rename = async (event: FormEvent) => {
    event.preventDefault()
    if (!renamed) return
    const wanted = name.trim()
    if (!wanted) return setInvalid('请填写分组名称。')
    if (!uncertain && wanted === renamed.name) return setRenaming('')
    const result = await run<object>(key => placesApi.renameGroup(client, org, renamed.group_id, renamed.version, wanted, key),
      async () => (await reread()).groups.find(group => group.group_id === renamed.group_id && group.name === wanted))
    if (result) { setRenaming(''); onChanged() }
  }
  return <Drawer open size="sm" title="分组" description={base.name} onClose={close} closeDisabled={locked} closeOnScrim={false} panelClassName="places-drawer">
    <div className="places-form">
      {groups.length > 1 && <ul className="places-rows places-groups">{groups.map(group => <li key={group.group_id}>{group === renamed
        ? <form noValidate onSubmit={event => { void rename(event) }}>
          <TextField label="分组名称" required maxLength={200} disabled={locked} value={name} onChange={event => { setInvalid(''); setName(event.target.value) }} />
          <div><Button size="sm" disabled={locked} onClick={() => setRenaming('')}>取消</Button><Button size="sm" variant="primary" type="submit" loading={busy}>保存</Button></div>
        </form>
        : <><span>{group.name}</span><span className="places-muted ds-num">{`${base.units.filter(unit => unit.group_id === group.group_id).length} 个`}</span>
          {canRename && <Button variant="text" size="sm" aria-label={`改名：${group.name}`} disabled={locked} onClick={() => { setInvalid(''); setRenaming(group.group_id); setName(group.name) }}>改名</Button>}</>}
      </li>)}</ul>}
      {canCreate && !renamed && <form className="places-add-group" noValidate onSubmit={event => { void add(event) }}>
        <TextField label="新分组" maxLength={200} disabled={locked} placeholder="例如：东区" value={added} onChange={event => { setInvalid(''); setAdded(event.target.value) }} />
        <Button variant="primary" type="submit" loading={busy}>加上</Button>
      </form>}
      {(invalid || error) && <p role="alert" className="places-error">{invalid || error}</p>}
    </div>
  </Drawer>
}

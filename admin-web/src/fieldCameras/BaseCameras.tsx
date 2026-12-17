// 基地页最后一段“摄像头”：选地块，显示那块地的相机和照片。单独打包，只有塘的基地不下载。
import { useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Select } from '../design'
import type { Unit } from '../places/places.api'
import { FieldCameras } from './FieldCameras'

/** units：可选的地块，按名称排好，至少一块。 */
export default function BaseCameras({ client, company, units, canEdit, focus }: { client: FarmClient; company: string; units: Unit[]; canEdit: boolean; focus: number }) {
  // 打开时定下来，之后基地重读不换掉正在看的地块；这块地没了才重新选
  const [picked, setPicked] = useState(() => firstField(units))
  const unitId = units.some(unit => unit.unit_id === picked) ? picked : firstField(units)
  return <FieldCameras client={client} company={company} unitId={unitId} canEdit={canEdit} focus={focus}
    picker={units.length > 1 && <Select label="地块" fieldClassName="field-cameras-picker" value={unitId} options={units.map(unit => ({ value: unit.unit_id, label: unit.name + (unit.status === 'ACTIVE' ? '' : '（已停用）') }))} onChange={event => setPicked(event.target.value)} />} />
}
const firstField = (units: Unit[]) => (units.find(unit => unit.has_cameras) ?? units.find(unit => unit.status === 'ACTIVE') ?? units[0]).unit_id

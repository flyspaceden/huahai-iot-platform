// 加气象站：先问接在哪台盒子上，再去加探头选气象类型号。后面两项是新装一台：单独装在基地上，或放在哪口塘、哪块地。
import { useEffect, useState } from 'react'
import { Button, ErrorState, Loading } from '../../design'
import { useFarmCompany } from '../../pondBoard/useFarmCompany'
import type { AuthenticatedUser } from '../../types'
import { placesApi, type BaseDetail } from '../../places/places.api'
import { uiError } from '../../uiError'
import { canDo, devicesApi, isBox, openDevice, openInstall, useDeviceAccess, type BoxRow } from '../devices.api'
import { PickList } from '../PickList'
import { InstallShell } from './InstallShell'
import { PickPlace } from './PickPlace'

/** 加探头页认这个值：先列气象类型号。 */
export const WEATHER = 'WEATHER'
const usable = (box: BoxRow) => box.installed && !['INSTALLING', 'ACCESS_STOPPED', 'SCRAPPED'].includes(box.state)

/** 哪个基地从地址栏读 station_id；没带就列全部。 */
export function AddWeather(_: { user: AuthenticatedUser }) {
  const [attempt, setAttempt] = useState(0)
  return <ChooseBox key={attempt} onRetry={() => setAttempt(value => value + 1)} />
}

function ChooseBox({ onRetry }: { onRetry: () => void }) {
  const { client, org, error, permissions } = useFarmCompany(), access = useDeviceAccess(permissions)
  const [station] = useState(() => new URLSearchParams(window.location.search).get('station_id'))
  const [boxes, setBoxes] = useState<BoxRow[] | null>(null), [problem, setProblem] = useState(''), [fresh, setFresh] = useState<'' | 'UNIT' | 'STATION'>('')
  const [bases, setBases] = useState<BaseDetail[]>([]), [query, setQuery] = useState('')
  const allowed = !!org && canDo(access, org, 'ADD_PROBE')
  useEffect(() => {
    if (!allowed) return
    let live = true
    // 能把盒子装在基地上的：在用、自己管整个基地；读不到就不给这一项，不挡着接已有的盒子
    const own = async () => {
      if (!canDo(access, org, 'ADD_BOX')) return []
      const ids = station ? [station] : (await placesApi.bases(client, org)).items.filter(base => base.status === 'ACTIVE').map(base => base.station_id)
      return (await Promise.all(ids.map(id => placesApi.base(client, org, id)))).filter(base => base.status === 'ACTIVE' && base.whole_station)
    }
    Promise.all([devicesApi.board(client, org), own().catch(() => [])]).then(
      ([board, found]) => { if (live) { setBases(found); setBoxes(board.items.filter(isBox).filter(box => usable(box) && (!station || box.station_id === station))) } },
      reason => { if (live) setProblem(uiError(reason, '盒子没有读出来，请重试。')) },
    )
    return () => { live = false }
  }, [allowed, access, client, org, station])

  const back = () => fresh ? (setQuery(''), setFresh('')) : window.history.length > 1 ? window.history.back() : openDevice(null)
  const name = station && (boxes?.find(box => box.station_id === station)?.station_name ?? bases.find(base => base.station_id === station)?.name)
  const alone = (stationId: string) => openInstall('add-box', { station_id: stationId, place: 'STATION', template: WEATHER })
  return <InstallShell title="加气象站" place={name || null} steps={[]} current={0} onBack={back}>
    {error || problem ? <ErrorState message={error || problem} onRetry={onRetry} compact />
      : org && !allowed ? <p role="alert">当前账号不能加气象站，请联系公司负责人。</p>
        : !boxes ? <Loading compact />
          : fresh === 'STATION' ? <><h2 className="add-probe-title">装在哪个基地上</h2>
            <PickList items={bases} label="基地" query={query} onQuery={setQuery} text={base => [base.name]}>{shown => <ul className="add-box-units">{shown.map(base => <li key={base.station_id}><button type="button" className="add-box-unit" onClick={() => alone(base.station_id)}><b>{base.name}</b></button></li>)}</ul>}</PickList></>
          : fresh ? <><h2 className="add-probe-title">盒子放在哪</h2><PickPlace client={client} org={org} stationId={station} within={!!station} onPick={({ station: base, unit }) => openInstall('add-box', { station_id: base.id, unit_id: unit.unit_id, template: WEATHER })} /></>
            : <>{boxes.length > 0 && <><h2 className="add-probe-title">接在已有的盒子上</h2>
              <PickList items={boxes} label="盒子、塘、地块" query={query} onQuery={setQuery} text={box => [box.name, box.station_name, box.unit_name, box.serial_no]}>{shown => <ul className="add-box-units">
                {shown.map(box => <li key={box.gateway_id}><button type="button" className="add-box-unit" onClick={() => openInstall('add-probe', { device_id: box.gateway_id, template: WEATHER })}>
                  <b>{box.name}</b><span>{[!station && box.station_name, box.unit_name].filter(Boolean).join(' / ')}</span>
                </button></li>)}
              </ul>}</PickList></>}
              {canDo(access, org, 'ADD_BOX') && <><h2 className="add-probe-title">新装一台盒子</h2>
                <ul className="add-box-units">
                  {bases.length > 0 && <li><button type="button" className="add-box-unit" onClick={() => bases.length === 1 ? alone(bases[0].station_id) : (setQuery(''), setFresh('STATION'))}><b>单独一台盒子，装在基地上</b></button></li>}
                  <li><button type="button" className="add-box-unit" onClick={() => setFresh('UNIT')}><b>放在塘或地块</b></button></li>
                </ul></>}
              {!boxes.length && !canDo(access, org, 'ADD_BOX') && <><p>还没有能接的盒子</p><div className="add-box-actions"><Button onClick={() => openDevice(null)}>去看设备</Button></div></>}
            </>}
  </InstallShell>
}

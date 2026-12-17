// 加气象站：先问接在哪台盒子上，再去加探头选气象类型号。最后一项是新装一台盒子，先选放在哪口塘或地块。
import { useEffect, useState } from 'react'
import { Button, ErrorState, Loading } from '../../design'
import { useFarmCompany } from '../../pondBoard/useFarmCompany'
import type { AuthenticatedUser } from '../../types'
import { uiError } from '../../uiError'
import { canDo, devicesApi, isBox, openDevice, openInstall, useDeviceAccess, type BoxRow } from '../devices.api'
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
  const [boxes, setBoxes] = useState<BoxRow[] | null>(null), [problem, setProblem] = useState(''), [fresh, setFresh] = useState(false)
  const allowed = !!org && canDo(access, org, 'ADD_PROBE')
  useEffect(() => {
    if (!allowed) return
    let live = true
    devicesApi.board(client, org).then(
      board => { if (live) setBoxes(board.items.filter(isBox).filter(box => usable(box) && (!station || box.station_id === station))) },
      reason => { if (live) setProblem(uiError(reason, '盒子没有读出来，请重试。')) },
    )
    return () => { live = false }
  }, [allowed, client, org, station])

  const back = () => fresh ? setFresh(false) : window.history.length > 1 ? window.history.back() : openDevice(null)
  const name = station && boxes?.find(box => box.station_id === station)?.station_name
  return <InstallShell title="加气象站" place={name || null} steps={[]} current={0} onBack={back}>
    {error || problem ? <ErrorState message={error || problem} onRetry={onRetry} compact />
      : org && !allowed ? <p role="alert">当前账号不能加气象站，请联系公司负责人。</p>
        : !boxes ? <Loading compact />
          : fresh ? <><h2 className="add-probe-title">盒子放在哪</h2><PickPlace client={client} org={org} stationId={station} within={!!station} onPick={({ station: base, unit }) => openInstall('add-box', { station_id: base.id, unit_id: unit.unit_id, template: WEATHER })} /></>
            : <><h2 className="add-probe-title">接在哪台盒子上</h2>
              <ul className="add-box-units">
                {boxes.map(box => <li key={box.gateway_id}><button type="button" className="add-box-unit" onClick={() => openInstall('add-probe', { device_id: box.gateway_id, template: WEATHER })}>
                  <b>{box.name}</b><span>{[!station && box.station_name, box.unit_name].filter(Boolean).join(' / ')}</span>
                </button></li>)}
                {canDo(access, org, 'ADD_BOX') && <li><button type="button" className="add-box-unit" onClick={() => setFresh(true)}><b>新装一台盒子</b></button></li>}
              </ul>
              {!boxes.length && !canDo(access, org, 'ADD_BOX') && <><p>还没有能接的盒子</p><div className="add-box-actions"><Button onClick={() => openDevice(null)}>去看设备</Button></div></>}
            </>}
  </InstallShell>
}

// 出库标签；零售客户也从这里打开。
import { useState } from 'react'
import { Button } from '../design'
import { Customers } from './Customers'
import { SlipList, type SlipListProps } from './SlipList'
import { stockApi, type ShipmentRow } from './stock.api'

const row = (slip: ShipmentRow) => ({ id: slip.shipment_id, no: slip.shipment_no, who: slip.holder.name, on: slip.shipped_on, method: slip.method })
export function Shipments(props: SlipListProps) {
  const [open, setOpen] = useState(false), [changed, setChanged] = useState(0)
  return <>
    <SlipList {...props} revision={props.revision + changed} purpose="SHIPMENT" load={stockApi.allShipments} row={row} emptyText="还没有出过库" actions={<Button onClick={() => setOpen(true)}>零售客户</Button>} />
    {open && <Customers onClose={() => setOpen(false)} onChanged={() => setChanged(value => value + 1)} />}
  </>
}

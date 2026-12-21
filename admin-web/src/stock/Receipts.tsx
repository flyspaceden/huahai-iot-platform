// 进货标签。
import { SlipList, type SlipListProps } from './SlipList'
import { stockApi, type ReceiptRow } from './stock.api'

const row = (slip: ReceiptRow) => ({ id: slip.receipt_id, no: slip.receipt_no, who: slip.supplier ?? '–' })
export const Receipts = (props: SlipListProps) => <SlipList {...props} purpose="RECEIPT" load={stockApi.receipts} row={row} emptyText="还没有进过货" />

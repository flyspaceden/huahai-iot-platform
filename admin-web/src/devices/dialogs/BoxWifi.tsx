import OldBoxWifiDialog from '../../deviceBoard/BoxWifiDialog'
import type { BoxDialogProps } from './dialogProps'

// 装在基地上的盒子，清单里没有单元编号；不给的话就核对不了插着的是不是这台
export const BoxWifiDialog = ({ detail, onClose, onDone }: BoxDialogProps) =>
  <OldBoxWifiDialog device={{ ...detail.box, unit_id: detail.unit?.unit_id ?? null }} onClose={onClose} onDone={onDone} />

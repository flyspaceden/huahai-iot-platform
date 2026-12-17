import OldBoxWifiDialog from '../../deviceBoard/BoxWifiDialog'
import type { BoxDialogProps } from './dialogProps'

export const BoxWifiDialog = ({ detail, onClose, onDone }: BoxDialogProps) => <OldBoxWifiDialog device={detail.box} onClose={onClose} onDone={onDone} />

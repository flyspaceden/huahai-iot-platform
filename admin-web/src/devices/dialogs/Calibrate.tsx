import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function CalibrateDialog({ onClose }: BoxDialogProps) { return <Drawer open title="校准" onClose={onClose} /> }

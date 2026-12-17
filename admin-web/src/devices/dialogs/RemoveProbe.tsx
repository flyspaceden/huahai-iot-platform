import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function RemoveProbeDialog({ onClose }: BoxDialogProps) { return <Drawer open title="取下探头" onClose={onClose} /> }

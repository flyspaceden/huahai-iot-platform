import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function MoveProbeDialog({ onClose }: BoxDialogProps) { return <Drawer open title="换到别的盒子" onClose={onClose} /> }

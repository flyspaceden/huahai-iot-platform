import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function MoveBoxDialog({ onClose }: BoxDialogProps) { return <Drawer open title="换地方" onClose={onClose} /> }

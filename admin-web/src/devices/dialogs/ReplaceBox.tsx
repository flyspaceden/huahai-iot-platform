import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function ReplaceBoxDialog({ onClose }: BoxDialogProps) { return <Drawer open title="换一台新盒子" onClose={onClose} /> }

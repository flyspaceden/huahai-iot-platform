import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function RetireBoxDialog({ onClose }: BoxDialogProps) { return <Drawer open title="拆回或报废" onClose={onClose} /> }

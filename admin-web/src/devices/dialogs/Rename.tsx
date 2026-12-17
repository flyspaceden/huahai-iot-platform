import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function RenameDialog({ onClose }: BoxDialogProps) { return <Drawer open title="改名称" onClose={onClose} /> }

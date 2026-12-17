import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function ReportDialog({ onClose }: BoxDialogProps) { return <Drawer open title="报修" onClose={onClose} /> }

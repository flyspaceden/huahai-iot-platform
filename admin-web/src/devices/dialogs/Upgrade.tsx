import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function UpgradeDialog({ onClose }: BoxDialogProps) { return <Drawer open title="升级程序" onClose={onClose} /> }
